"""Fine-tune a base model on a CosmicForge dataset, on a free Kaggle GPU (T4).

This file runs ON KAGGLE, not in the platform: it is self-contained (standard
library at import time; Unsloth, TRL and PyTorch only inside ``main``), so the
pure parts can be unit-tested on a laptop without a GPU.

Steps:

1. Find ``training_config.json`` and the data in ``/kaggle/input`` (the private
   dataset the bundle uploaded).
2. Install Unsloth if needed and load the base model in 4-bit.
3. Validate every example and render it with the model's own chat template,
   including the tool definitions; drop examples longer than the context limit.
4. Train a LoRA adapter on the assistant turns only (system, user and tool
   messages are context, not targets). Checkpoints are saved regularly and the
   run stops itself before the Kaggle session limit, saving first.
5. Try the adapter on a few validation conversations.
6. Save the adapter, export a 4-bit GGUF for llama.cpp, and write ``report.json``
   with the config, data lineage, losses, versions and file hashes.

Outputs land in ``/kaggle/working`` and are downloaded with
``python -m cosmicforge_ai.learning.training download``.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

CONFIG_FILE = "training_config.json"
INPUT_ROOT = Path(os.environ.get("CF_INPUT_ROOT", "/kaggle/input"))
WORK_ROOT = Path(os.environ.get("CF_WORK_ROOT", "/kaggle/working"))
ROLES = frozenset({"system", "user", "assistant", "tool"})


@dataclass
class TrainingConfig:
    run_name: str
    # Non-thinking instruct model, Apache-2.0. Confirm the id on Hugging Face before a run.
    base_model: str = "unsloth/Qwen3-4B-Instruct-2507"
    max_seq_length: int = 4096
    load_in_4bit: bool = True
    lora_r: int = 16
    lora_alpha: int = 32
    lora_dropout: float = 0.0
    target_modules: list[str] = field(
        default_factory=lambda: [
            "q_proj",
            "k_proj",
            "v_proj",
            "o_proj",
            "gate_proj",
            "up_proj",
            "down_proj",
        ]
    )
    epochs: float = 2.0
    learning_rate: float = 2e-4
    batch_size: int = 2
    gradient_accumulation: int = 4
    warmup_ratio: float = 0.05
    weight_decay: float = 0.01
    seed: int = 3407
    logging_steps: int = 5
    eval_steps: int = 50
    save_steps: int = 50
    max_hours: float = 8.0  # stop and save before Kaggle ends the session
    # Train on assistant turns only. ChatML markers (Qwen); tool results are rendered
    # inside user turns by Qwen's template, so they are masked too.
    instruction_marker: str = "<|im_start|>user\n"
    response_marker: str = "<|im_start|>assistant\n"
    gguf_quantization: str = "q4_k_m"
    sample_conversations: int = 3
    resume_from: str | None = None  # a checkpoint folder from an earlier run's output

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrainingConfig:
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"Unknown training config keys: {', '.join(unknown)}")
        return cls(**data)


# ─── pure helpers (tested locally) ───────────────────────────────────────────


def find_input(root: Path = INPUT_ROOT) -> Path:
    """The folder holding training_config.json, wherever Kaggle mounted the dataset."""
    matches = sorted(root.rglob(CONFIG_FILE))
    if not matches:
        raise FileNotFoundError(f"No {CONFIG_FILE} under {root}. Attach the training dataset.")
    if len(matches) > 1:
        raise RuntimeError(f"Several {CONFIG_FILE} under {root}: {matches}. Attach one dataset.")
    return matches[0].parent


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def row_problems(row: dict[str, Any]) -> list[str]:
    """Why an example can't be trained on (empty when it can)."""
    problems: list[str] = []
    messages = row.get("messages")
    if not isinstance(messages, list) or len(messages) < 2:
        return ["needs a messages list with at least two messages"]
    tool_names = {
        t.get("function", {}).get("name") for t in row.get("tools") or [] if isinstance(t, dict)
    }
    open_calls: set[str] = set()
    for i, message in enumerate(messages):
        role = message.get("role")
        if role not in ROLES:
            problems.append(f"message {i}: unknown role {role!r}")
            continue
        if role == "system" and i != 0:
            problems.append(f"message {i}: system message not first")
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            if function.get("name") not in tool_names:
                problems.append(f"message {i}: calls {function.get('name')!r}, not in tools")
            try:
                json.loads(function.get("arguments") or "{}")
            except (TypeError, json.JSONDecodeError):
                problems.append(f"message {i}: arguments are not JSON")
            open_calls.add(call.get("id", ""))
        if role == "tool":
            if message.get("tool_call_id") not in open_calls:
                problems.append(f"message {i}: tool result answers no earlier call")
            open_calls.discard(message.get("tool_call_id", ""))
    last = messages[-1]
    if (
        last.get("role") != "assistant"
        or last.get("tool_calls")
        or not (last.get("content") or "").strip()
    ):
        problems.append("must end with an assistant reply")
    return problems


def prompt_for_sample(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The conversation up to the assistant's first move: what the model must continue."""
    messages = row["messages"]
    first_assistant = next(i for i, m in enumerate(messages) if m["role"] == "assistant")
    return messages[:first_assistant]


def length_stats(lengths: list[int]) -> dict[str, int]:
    if not lengths:
        return {"count": 0}
    ordered = sorted(lengths)
    return {
        "count": len(ordered),
        "p50": int(statistics.median(ordered)),
        "p95": ordered[max(int(0.95 * len(ordered)) - 1, 0)],
        "max": ordered[-1],
    }


def accepted_kwargs(target: Any, **kwargs: Any) -> dict[str, Any]:
    """Keep only arguments ``target`` accepts: TRL and Transformers rename them between versions."""
    names = set(inspect.signature(target).parameters)
    return {k: v for k, v in kwargs.items() if k in names}


def trainable_dtypes(dtypes: Any) -> dict[str, int]:
    """How many trainable tensors use each dtype, e.g. {"torch.float32": 252}."""
    counts: dict[str, int] = {}
    for dtype in dtypes:
        counts[dtype] = counts.get(dtype, 0) + 1
    return counts


def pick_gguf(paths: list[Path], quantization: str) -> Path | None:
    """The quantised file among what the export wrote (it may also write an F16 one)."""
    wanted = quantization.upper().replace("_", "")
    matching = [p for p in paths if wanted in p.name.upper().replace("_", "")]
    if matching:
        return max(matching, key=lambda p: p.stat().st_size)
    return min(paths, key=lambda p: p.stat().st_size) if paths else None


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


# ─── the run (Kaggle only) ───────────────────────────────────────────────────


def ensure_unsloth() -> None:
    try:
        import unsloth  # noqa: F401  # pyright: ignore[reportMissingImports]
    except ImportError:
        log("Installing Unsloth (needs the notebook's Internet setting on)")
        subprocess.run(  # noqa: S603 - fixed arguments
            [sys.executable, "-m", "pip", "install", "-q", "unsloth"], check=True
        )


def main() -> None:  # noqa: PLR0915 - one linear script, easier to follow on Kaggle
    started = time.monotonic()
    data_dir = find_input()
    config = TrainingConfig.from_dict(
        json.loads((data_dir / CONFIG_FILE).read_text(encoding="utf-8"))
    )
    out = WORK_ROOT
    out.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "config": asdict(config),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    lineage = data_dir / "lineage.json"
    if lineage.exists():
        report["lineage"] = json.loads(lineage.read_text(encoding="utf-8"))
    log(f"Run {config.run_name}: base {config.base_model}, data {data_dir}")

    ensure_unsloth()
    import torch  # pyright: ignore[reportMissingImports]
    from datasets import Dataset  # pyright: ignore[reportMissingImports]
    from transformers import TrainerCallback  # pyright: ignore[reportMissingImports]
    from trl import SFTConfig, SFTTrainer  # pyright: ignore[reportMissingImports]
    from unsloth import FastLanguageModel, is_bfloat16_supported  # pyright: ignore[reportMissingImports]
    from unsloth.chat_templates import train_on_responses_only  # pyright: ignore[reportMissingImports]

    report["environment"] = {
        "python": platform.python_version(),
        "torch": torch.__version__,
        "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "none",
        "packages": _versions("unsloth", "transformers", "trl", "datasets", "peft"),
    }
    log(f"GPU: {report['environment']['gpu']}")

    # A T4 has no bfloat16. Left to choose (dtype=None), Unsloth may keep bfloat16
    # layers, and float16 mixed-precision training then fails on the first step
    # ("_amp_foreach_non_finite_check_and_unscale_cuda" not implemented for 'BFloat16').
    bf16 = is_bfloat16_supported()
    dtype = torch.bfloat16 if bf16 else torch.float16
    report["environment"]["dtype"] = str(dtype)
    log(f"Precision: {dtype}")
    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=config.base_model,
        max_seq_length=config.max_seq_length,
        load_in_4bit=config.load_in_4bit,
        dtype=dtype,
    )

    def render(rows: list[dict[str, Any]], split: str) -> Any:
        texts, lengths, dropped, invalid = [], [], 0, 0
        for row in rows:
            if row_problems(row):
                invalid += 1
                continue
            text = tokenizer.apply_chat_template(
                row["messages"], tools=row.get("tools") or None, tokenize=False
            )
            length = len(tokenizer(text, add_special_tokens=False)["input_ids"])
            lengths.append(length)
            if length > config.max_seq_length:
                dropped += 1
                continue
            texts.append(text)
        report.setdefault("data", {})[split] = {
            "rows": len(rows),
            "invalid": invalid,
            "too_long": dropped,
            "used": len(texts),
            "tokens": length_stats(lengths),
        }
        log(
            f"{split}: {len(texts)} used of {len(rows)} "
            f"({invalid} invalid, {dropped} too long) {length_stats(lengths)}"
        )
        return Dataset.from_dict({"text": texts})

    train_rows = read_jsonl(data_dir / "train.jsonl")
    validation_rows = read_jsonl(data_dir / "validation.jsonl")
    train_data = render(train_rows, "train")
    eval_data = render(validation_rows, "validation") if validation_rows else None
    if len(train_data) == 0:
        raise RuntimeError("No usable training examples.")

    model = FastLanguageModel.get_peft_model(
        model,
        r=config.lora_r,
        lora_alpha=config.lora_alpha,
        lora_dropout=config.lora_dropout,
        target_modules=config.target_modules,
        bias="none",
        use_gradient_checkpointing="unsloth",
        random_state=config.seed,
    )
    deadline = started + config.max_hours * 3600

    class StopBeforeSessionEnds(TrainerCallback):
        def on_step_end(self, args: Any, state: Any, control: Any, **_: Any) -> Any:
            if time.monotonic() > deadline:
                log("Time limit reached: saving and stopping")
                control.should_save = True
                control.should_training_stop = True
                report["stopped_early"] = True
            return control

    has_eval = eval_data is not None and len(eval_data) > 0
    sft_args = SFTConfig(
        **accepted_kwargs(
            SFTConfig,
            output_dir=str(out / "checkpoints"),
            dataset_text_field="text",
            max_seq_length=config.max_seq_length,  # older TRL
            max_length=config.max_seq_length,  # newer TRL
            per_device_train_batch_size=config.batch_size,
            per_device_eval_batch_size=config.batch_size,
            gradient_accumulation_steps=config.gradient_accumulation,
            num_train_epochs=config.epochs,
            learning_rate=config.learning_rate,
            warmup_ratio=config.warmup_ratio,
            weight_decay=config.weight_decay,
            lr_scheduler_type="cosine",
            optim="adamw_8bit",
            fp16=not bf16,
            bf16=bf16,
            logging_steps=config.logging_steps,
            eval_strategy="steps" if has_eval else "no",  # newer Transformers
            evaluation_strategy="steps" if has_eval else "no",  # older Transformers
            eval_steps=config.eval_steps,
            save_strategy="steps",
            save_steps=config.save_steps,
            save_total_limit=2,
            seed=config.seed,
            report_to="none",
            packing=False,
        )
    )
    trainer = SFTTrainer(
        **accepted_kwargs(
            SFTTrainer,
            model=model,
            tokenizer=tokenizer,  # older TRL
            processing_class=tokenizer,  # newer TRL
            train_dataset=train_data,
            eval_dataset=eval_data if has_eval else None,
            args=sft_args,
            callbacks=[StopBeforeSessionEnds()],
        )
    )
    trainer = train_on_responses_only(
        trainer, instruction_part=config.instruction_marker, response_part=config.response_marker
    )

    # Must run AFTER the trainer is built: TRL's SFTTrainer.__init__ casts a quantized
    # model's trainable weights to bfloat16 whatever the precision setting
    # (huggingface/trl#7851). Float16 mixed precision can't scale bfloat16 gradients
    # ('_amp_foreach_non_finite_check_and_unscale_cuda' not implemented for 'BFloat16'),
    # so on GPUs without bfloat16 (T4) the trained weights go back to float32. The
    # frozen 4-bit base is untouched; under 1% of the parameters train, so it's cheap.
    # The optimizer is created inside train(), so it sees the float32 weights.
    if not bf16:
        upcast = 0
        for parameter in trainer.model.parameters():
            if parameter.requires_grad and parameter.dtype != torch.float32:
                parameter.data = parameter.data.float()
                upcast += 1
        log(f"Trainable weights kept in float32 ({upcast} tensors converted after trainer setup)")
    trainable = trainable_dtypes(
        str(p.dtype) for p in trainer.model.parameters() if p.requires_grad
    )
    report["environment"]["trainable_dtypes"] = trainable
    log(f"Trainable weight types: {trainable}")
    if not bf16 and "torch.bfloat16" in trainable:
        # Fail in seconds rather than after the first training step.
        raise RuntimeError(f"bfloat16 trainable weights on a GPU without bfloat16: {trainable}")

    log("Training")
    result = trainer.train(resume_from_checkpoint=config.resume_from or None)
    report["training"] = {
        "metrics": result.metrics,
        "log_history": trainer.state.log_history,
        "global_step": trainer.state.global_step,
    }
    if has_eval:
        report["training"]["final_eval"] = trainer.evaluate()

    adapter_dir = out / "adapter"
    model.save_pretrained(str(adapter_dir))
    tokenizer.save_pretrained(str(adapter_dir))
    log(f"Adapter saved to {adapter_dir}")

    report["samples"] = _samples(
        FastLanguageModel, model, tokenizer, validation_rows or train_rows, config
    )

    gguf_dir = out / "gguf"
    try:
        log(
            f"Exporting GGUF ({config.gguf_quantization}); "
            "this builds llama.cpp and can take a while"
        )
        model.save_pretrained_gguf(
            str(gguf_dir), tokenizer, quantization_method=config.gguf_quantization
        )
        target = out / f"{config.run_name}.{config.gguf_quantization.upper()}.gguf"
        chosen = pick_gguf(list(out.rglob("*.gguf")), config.gguf_quantization)
        if chosen is None:
            raise FileNotFoundError("export finished but produced no .gguf file")
        chosen.replace(target)
        # Unsloth leaves a merged 16-bit copy and an F16 GGUF behind (~8 GB each):
        # keep the download small.
        for leftover in out.rglob("*.gguf"):
            if leftover != target:
                leftover.unlink()
        shutil.rmtree(gguf_dir, ignore_errors=True)
    except Exception as exc:  # the adapter is still usable; record why the export failed
        report["gguf_error"] = f"{type(exc).__name__}: {exc}"[:500]
        log(f"GGUF export failed: {report['gguf_error']}")

    report["outputs"] = [
        {"file": str(p.relative_to(out)), "bytes": p.stat().st_size, "sha256": sha256(p)}
        for p in sorted(out.glob("*.gguf")) + sorted(adapter_dir.glob("*"))
        if p.is_file()
    ]
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    report["hours"] = round((time.monotonic() - started) / 3600, 2)
    (out / "report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    log(f"Done in {report['hours']} h. See report.json")


def _samples(
    fast: Any, model: Any, tokenizer: Any, rows: list[dict[str, Any]], config: TrainingConfig
) -> list[dict[str, Any]]:
    fast.for_inference(model)
    samples = []
    for row in rows[: config.sample_conversations]:
        prompt = tokenizer.apply_chat_template(
            prompt_for_sample(row),
            tools=row.get("tools") or None,
            add_generation_prompt=True,
            tokenize=False,
        )
        inputs = tokenizer(prompt, return_tensors="pt", add_special_tokens=False).to(model.device)
        output = model.generate(**inputs, max_new_tokens=256, do_sample=False)
        reply = tokenizer.decode(
            output[0][inputs["input_ids"].shape[1] :], skip_special_tokens=False
        )
        samples.append({"id": row.get("id"), "reply": reply})
        log(f"Sample {row.get('id')}: {reply[:200]!r}")
    return samples


def _versions(*names: str) -> dict[str, str]:
    from importlib.metadata import PackageNotFoundError, version

    found = {}
    for name in names:
        try:
            found[name] = version(name)
        except PackageNotFoundError:
            found[name] = "missing"
    return found


if __name__ == "__main__":
    main()
