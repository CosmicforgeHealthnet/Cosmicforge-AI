"""Package datasets and the training script for a Kaggle run.

``prepare`` reads one or more built datasets (``var/datasets/<name>/``), checks
they may be trained on, merges and shuffles them, and writes
``var/training/<run>/``:

- ``data/``: what becomes a **private** Kaggle dataset: ``train.jsonl``,
  ``validation.jsonl``, ``training_config.json``, ``lineage.json`` (which datasets,
  their manifests and hashes) and Kaggle's ``dataset-metadata.json``.
- ``kernel/``: the private Kaggle notebook: ``train_sft.py`` and
  ``kernel-metadata.json`` (GPU and internet on, the dataset attached).

Nothing is uploaded here; ``__main__`` does that only when asked.
"""

import json
import random
import shutil
from dataclasses import asdict
from pathlib import Path
from typing import Any

from cosmicforge_ai.learning import teacher_student
from cosmicforge_ai.learning.evaluation.cases import REPO_ROOT
from cosmicforge_ai.learning.training.kaggle import train_sft

DATASETS_ROOT = REPO_ROOT / "var" / "datasets"
TRAINING_ROOT = REPO_ROOT / "var" / "training"
SCRIPT = Path(train_sft.__file__)
TRAINABLE_CLASSES = frozenset({"synthetic"})  # real data needs de-identification and policy first


class BundleError(ValueError):
    pass


def kaggle_ids(owner: str, run: str) -> tuple[str, str]:
    """(dataset id, notebook id) for a run."""
    return f"{owner}/cosmicforge-{run}-data", f"{owner}/cosmicforge-{run}-train"


def prepare(
    run: str,
    datasets: list[str],
    owner: str,
    overrides: dict[str, Any] | None = None,
    *,
    datasets_root: Path = DATASETS_ROOT,
    training_root: Path = TRAINING_ROOT,
) -> Path:
    if not run.replace("-", "").isalnum() or run != run.lower() or not 3 <= len(run) <= 30:
        raise BundleError("Run names are 3-30 lowercase letters, digits and hyphens.")
    config = train_sft.TrainingConfig.from_dict({"run_name": run, **(overrides or {})})

    train: list[dict[str, Any]] = []
    validation: list[dict[str, Any]] = []
    sources = []
    for name in datasets:
        folder = datasets_root / name
        manifest = _manifest(folder)
        sources.append({"dataset": name, "manifest": manifest})
        # Ids are unique within a dataset only: two Karryam datasets both have
        # gen-karryam-000000. Prefix them so merging keeps both.
        train += [
            {**r, "id": f"{name}:{r['id']}"} for r in train_sft.read_jsonl(folder / "train.jsonl")
        ]
        validation += [
            {**r, "id": f"{name}:{r['id']}"}
            for r in train_sft.read_jsonl(folder / "validation.jsonl")
        ]

    train, validation = _dedupe(train), _dedupe(validation)
    overlap = {r["id"] for r in train} & {r["id"] for r in validation}
    if overlap:
        raise BundleError(f"{len(overlap)} examples are in both train and validation.")
    problems = [
        f"{r.get('id')}: {p}" for r in train + validation for p in train_sft.row_problems(r)
    ]
    if problems:
        raise BundleError("Invalid examples:\n" + "\n".join(problems[:20]))
    if not train:
        raise BundleError("No training examples.")
    random.Random(config.seed).shuffle(train)  # noqa: S311 - ordering, not security

    out = training_root / run
    if out.exists():
        shutil.rmtree(out)
    data_dir, kernel_dir = out / "data", out / "kernel"
    data_dir.mkdir(parents=True)
    kernel_dir.mkdir()
    dataset_id, kernel_id = kaggle_ids(owner, run)

    _write_jsonl(data_dir / "train.jsonl", train)
    _write_jsonl(data_dir / "validation.jsonl", validation)
    _write_json(data_dir / train_sft.CONFIG_FILE, asdict(config))
    _write_json(
        data_dir / "lineage.json",
        {
            "run": run,
            "datasets": sources,
            "train_rows": len(train),
            "validation_rows": len(validation),
            "train_sha256": train_sft.sha256(data_dir / "train.jsonl"),
            "validation_sha256": train_sft.sha256(data_dir / "validation.jsonl"),
        },
    )
    _write_json(
        data_dir / "dataset-metadata.json",
        {
            "title": f"cosmicforge {run} data",
            "id": dataset_id,
            "licenses": [{"name": "other"}],
        },
    )
    shutil.copyfile(SCRIPT, kernel_dir / SCRIPT.name)
    _write_json(
        kernel_dir / "kernel-metadata.json",
        {
            "id": kernel_id,
            "title": f"cosmicforge {run} train",
            "code_file": SCRIPT.name,
            "language": "python",
            "kernel_type": "script",
            "is_private": True,
            "enable_gpu": True,
            "enable_internet": True,  # pip install unsloth, download the base model
            "machine_shape": "NvidiaTeslaT4",  # Unsloth needs compute capability 7.0+ (not P100)
            "dataset_sources": [dataset_id],
            "competition_sources": [],
            "kernel_sources": [],
            "model_sources": [],
        },
    )
    return out


def _manifest(folder: Path) -> dict[str, Any]:
    path = folder / "manifest.json"
    if not path.exists():
        raise BundleError(f"{folder.name}: no manifest.json; build it with `make dataset` first.")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("data_class") not in TRAINABLE_CLASSES:
        raise BundleError(
            f"{folder.name}: data class {manifest.get('data_class')!r} may not be trained on yet."
        )
    teachers = manifest.get("teachers") or []
    if not teachers or not all(teacher_student.eligible(t) for t in teachers):
        raise BundleError(f"{folder.name}: teacher not training-eligible: {teachers}")
    for entry in manifest.get("files", []):
        actual = train_sft.sha256(folder / entry["file"])
        if actual != entry["sha256"]:
            raise BundleError(f"{folder.name}/{entry['file']} changed since it was built.")
    return {
        "name": manifest.get("name"),
        "created_at": manifest.get("created_at"),
        "git": manifest.get("git"),
        "teachers": teachers,
        "options": manifest.get("options"),
        "files": manifest.get("files"),
    }


def _dedupe(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        seen.setdefault(row["id"], row)
    return list(seen.values())


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
