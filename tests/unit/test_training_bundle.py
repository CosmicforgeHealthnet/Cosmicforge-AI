"""Kaggle training: the script's pure parts and the bundle's safety checks (no GPU needed)."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from cosmicforge_ai.learning.training.bundle import BundleError, kaggle_ids, prepare
from cosmicforge_ai.learning.training.kaggle import train_sft

TOOLS = [
    {"type": "function", "function": {"name": "karryam__wallet__get_balance", "parameters": {}}}
]


def row(example_id: str = "gen-karryam-000001", **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": example_id,
        "messages": [
            {"role": "system", "content": "You are the Karryam assistant."},
            {"role": "user", "content": "How much dey my wallet?"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "karryam__wallet__get_balance", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": '{"available": "₦12,300"}'},
            {"role": "assistant", "content": "Your wallet get ₦12,300."},
        ],
        "tools": TOOLS,
        "meta": {"data_class": "synthetic"},
    }
    return base | changes


def build_dataset(root: Path, name: str, rows: list[dict[str, Any]], **manifest: Any) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    files = []
    for file, part in (("train.jsonl", rows[:-1]), ("validation.jsonl", rows[-1:])):
        text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in part)
        (folder / file).write_text(text, encoding="utf-8", newline="\n")
        files.append(
            {"file": file, "rows": len(part), "sha256": hashlib.sha256(text.encode()).hexdigest()}
        )
    data = {
        "name": name,
        "data_class": "synthetic",
        "teachers": ["groq:openai/gpt-oss-120b"],
        "files": files,
    }
    (folder / "manifest.json").write_text(json.dumps(data | manifest), encoding="utf-8")


# ─── train_sft (runs on Kaggle; pure parts tested here) ──────────────────────


def test_valid_example_has_no_problems() -> None:
    assert train_sft.row_problems(row()) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (
            lambda r: r["messages"][2]["tool_calls"][0]["function"].update(name="teleport"),
            "not in tools",
        ),
        (
            lambda r: r["messages"][2]["tool_calls"][0]["function"].update(arguments="{oops"),
            "not JSON",
        ),
        (lambda r: r["messages"][3].update(tool_call_id="c9"), "answers no earlier call"),
        (lambda r: r["messages"].pop(), "must end with an assistant reply"),
        (lambda r: r["messages"][1].update(role="robot"), "unknown role"),
    ],
)
def test_broken_examples_are_caught(change: Any, problem: str) -> None:
    broken = json.loads(json.dumps(row()))
    change(broken)
    assert any(problem in p for p in train_sft.row_problems(broken))


def test_config_rejects_unknown_keys_and_keeps_defaults() -> None:
    config = train_sft.TrainingConfig.from_dict({"run_name": "x", "epochs": 1})
    assert (config.epochs, config.max_seq_length) == (1, 4096)
    with pytest.raises(ValueError, match="learnig_rate"):
        train_sft.TrainingConfig.from_dict({"run_name": "x", "learnig_rate": 1})


def test_sample_prompt_stops_before_the_first_assistant_move() -> None:
    assert [m["role"] for m in train_sft.prompt_for_sample(row())] == ["system", "user"]


def test_find_input_wherever_kaggle_mounts_it(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        train_sft.find_input(tmp_path)
    mounted = tmp_path / "datasets" / "owner" / "cosmicforge-run-data"
    mounted.mkdir(parents=True)
    (mounted / train_sft.CONFIG_FILE).write_text("{}", encoding="utf-8")
    assert train_sft.find_input(tmp_path) == mounted


def test_pick_gguf_prefers_the_quantised_file(tmp_path: Path) -> None:
    f16 = tmp_path / "unsloth.F16.gguf"
    q4 = tmp_path / "unsloth.Q4_K_M.gguf"
    f16.write_bytes(b"x" * 100)
    q4.write_bytes(b"x" * 10)
    assert train_sft.pick_gguf([f16, q4], "q4_k_m") == q4
    assert train_sft.pick_gguf([], "q4_k_m") is None


def test_accepted_kwargs_drops_renamed_arguments() -> None:
    def new_api(max_length: int, eval_strategy: str) -> None: ...

    kept = train_sft.accepted_kwargs(new_api, max_length=1, max_seq_length=1, eval_strategy="steps")
    assert kept == {"max_length": 1, "eval_strategy": "steps"}


def test_length_stats() -> None:
    assert train_sft.length_stats([10, 20, 30, 40]) == {"count": 4, "p50": 25, "p95": 30, "max": 40}
    assert train_sft.length_stats([]) == {"count": 0}


# ─── bundle (laptop side) ────────────────────────────────────────────────────


def test_prepare_merges_datasets_with_lineage(tmp_path: Path) -> None:
    build_dataset(
        tmp_path / "datasets", "karryam-a", [row("gen-karryam-000001"), row("gen-karryam-000002")]
    )
    build_dataset(
        tmp_path / "datasets", "karryam-b", [row("gen-karryam-000001"), row("gen-karryam-000003")]
    )

    out = prepare(
        "cf-test",
        ["karryam-a", "karryam-b"],
        "someone",
        {"epochs": 1},
        datasets_root=tmp_path / "datasets",
        training_root=tmp_path / "training",
    )

    train = train_sft.read_jsonl(out / "data" / "train.jsonl")
    ids = sorted(r["id"] for r in train)
    assert ids == ["karryam-a:gen-karryam-000001", "karryam-b:gen-karryam-000001"]  # both kept
    config = json.loads((out / "data" / train_sft.CONFIG_FILE).read_text(encoding="utf-8"))
    assert (config["run_name"], config["epochs"]) == ("cf-test", 1)
    lineage = json.loads((out / "data" / "lineage.json").read_text(encoding="utf-8"))
    assert [d["dataset"] for d in lineage["datasets"]] == ["karryam-a", "karryam-b"]
    kernel = json.loads((out / "kernel" / "kernel-metadata.json").read_text(encoding="utf-8"))
    dataset_id, kernel_id = kaggle_ids("someone", "cf-test")
    assert kernel["id"] == kernel_id and kernel["dataset_sources"] == [dataset_id]
    assert kernel["is_private"] and kernel["enable_gpu"]
    assert (out / "kernel" / "train_sft.py").read_text(encoding="utf-8").startswith('"""Fine-tune')


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ({"teachers": ["some/closed-model"]}, "not training-eligible"),
        ({"data_class": "personal_operational"}, "may not be trained on"),
    ],
)
def test_prepare_refuses_ineligible_data(
    tmp_path: Path, manifest: dict[str, Any], message: str
) -> None:
    build_dataset(tmp_path, "d", [row("a1"), row("a2")], **manifest)
    with pytest.raises(BundleError, match=message):
        prepare("cf-test", ["d"], "someone", datasets_root=tmp_path, training_root=tmp_path / "t")


def test_prepare_refuses_edited_or_invalid_data(tmp_path: Path) -> None:
    build_dataset(tmp_path, "edited", [row("a1"), row("a2")])
    with (tmp_path / "edited" / "train.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row("sneaky")) + "\n")
    with pytest.raises(BundleError, match="changed since it was built"):
        prepare(
            "cf-test", ["edited"], "someone", datasets_root=tmp_path, training_root=tmp_path / "t"
        )

    broken = row("b1")
    broken["messages"].pop()
    build_dataset(tmp_path, "broken", [broken, row("b2")])
    with pytest.raises(BundleError, match="Invalid examples"):
        prepare(
            "cf-test", ["broken"], "someone", datasets_root=tmp_path, training_root=tmp_path / "t"
        )


@pytest.mark.parametrize("name", ["CF-Test", "a", "bad_name", "x" * 31])
def test_run_names_are_kaggle_safe(tmp_path: Path, name: str) -> None:
    with pytest.raises(BundleError, match="Run names"):
        prepare(name, [], "someone", datasets_root=tmp_path, training_root=tmp_path / "t")


def test_trainable_dtypes_counts_each_kind() -> None:
    counts = train_sft.trainable_dtypes(["torch.float32", "torch.bfloat16", "torch.float32"])
    assert counts == {"torch.float32": 2, "torch.bfloat16": 1}
