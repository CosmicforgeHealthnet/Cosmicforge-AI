"""The model benchmark on a free Kaggle GPU, for our own model (the ``cpu`` route).

    python -m cosmicforge_ai.models.benchmark.kaggle_job prepare --run qwen-baseline
    python -m cosmicforge_ai.models.benchmark.kaggle_job upload --run qwen-baseline
    python -m cosmicforge_ai.models.benchmark.kaggle_job push --run qwen-baseline
    python -m cosmicforge_ai.models.benchmark.kaggle_job status --run qwen-baseline
    python -m cosmicforge_ai.models.benchmark.kaggle_job logs --run qwen-baseline
    python -m cosmicforge_ai.models.benchmark.kaggle_job download --run qwen-baseline

``prepare`` works offline and writes ``var/benchmarks/kaggle/<run>/``:

- ``data/``: the **private** Kaggle dataset: ``bundle.tar.gz`` (the code, the suites and
  the configs the benchmark reads; nothing else) and ``job.json`` (which model file, its
  SHA-256, the llama.cpp release and the settings, so Kaggle runs what the laptop runs).
- ``kernel/``: the **private** notebook (``run_benchmark.py``), GPU and internet on.

The model isn't uploaded: Kaggle downloads the public file named in ``job.json`` and
refuses to run if its SHA-256 differs from the laptop's. ``.env``, keys, the database,
``var/``, ``models/``, documents and tests are never in the bundle (``EXCLUDED``,
``EXCLUDED_ROOTS``).
"""

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import sys
import tarfile
from pathlib import Path

from cosmicforge_ai.infrastructure.kaggle import kaggle, owner_from_cli, save_log
from cosmicforge_ai.learning.evaluation.cases import REPO_ROOT
from cosmicforge_ai.models.benchmark.kaggle import run_benchmark

JOBS_ROOT = REPO_ROOT / "var" / "benchmarks" / "kaggle"
SCRIPT = Path(run_benchmark.__file__)

# What the benchmark needs, relative to the repository root.
INCLUDED = ("src/cosmicforge_ai", "benchmarks", "configs", "pyproject.toml", "uv.lock")
# Never shipped, at any depth (file or folder names).
EXCLUDED = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.pdf",
    "*.gguf",
    "*.sqlite",
    "*.db",
    "__pycache__",
    "*.pyc",
    ".venv",
    "secrets*",
    "*credentials*",
)
# Never shipped, at the top of the repository only: data, results and model files.
# (Not "models" anywhere: src/cosmicforge_ai/models is the code being run.)
EXCLUDED_ROOTS = ("var", "models", ".venv", ".git")


# The model the laptop runs (models/model.gguf), identified by its SHA-256: the same
# bytes as this public file (checked against Hugging Face on 2026-12-21).
DEFAULT_MODEL = {
    "model_repo": "unsloth/Qwen3-4B-Instruct-2507-GGUF",
    "model_file": "Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
    "model_sha256": "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597",
    "model_alias": "qwen3-4b",  # the registry id (configs/models/registry.yaml)
}
# The laptop's llama.cpp server (docker image ggml-org/llama.cpp:server, b13368).
LLAMA_CPP_REF = "b13368"


class JobError(ValueError):
    pass


def kaggle_ids(owner: str, run: str) -> tuple[str, str]:
    """(dataset id, notebook id) for a benchmark run."""
    return f"{owner}/cosmicforge-{run}-bench-data", f"{owner}/cosmicforge-{run}-bench"


def excluded(relative: Path) -> bool:
    if relative.parts and relative.parts[0] in EXCLUDED_ROOTS:
        return True
    return any(fnmatch.fnmatch(part, pattern) for part in relative.parts for pattern in EXCLUDED)


def bundle_files(root: Path = REPO_ROOT) -> list[Path]:
    """Every file that goes to Kaggle, relative to ``root``."""
    files: list[Path] = []
    for entry in INCLUDED:
        path = root / entry
        if not path.exists():
            raise JobError(f"missing {entry}")
        candidates = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
        files += [p.relative_to(root) for p in candidates if not excluded(p.relative_to(root))]
    return files


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def prepare(
    run: str,
    owner: str,
    *,
    tasks: str = "all",
    concurrency: int = 2,
    timeout_seconds: float = 90.0,
    root: Path = REPO_ROOT,
    jobs_root: Path = JOBS_ROOT,
    model: dict[str, str] | None = None,
) -> Path:
    if not run.replace("-", "").isalnum() or run != run.lower() or not 3 <= len(run) <= 30:
        raise JobError("Run names are 3-30 lowercase letters, digits and hyphens.")
    files = bundle_files(root)
    out = jobs_root / run
    if out.exists():
        shutil.rmtree(out)
    data_dir, kernel_dir = out / "data", out / "kernel"
    data_dir.mkdir(parents=True)
    kernel_dir.mkdir()
    with tarfile.open(data_dir / "bundle.tar.gz", "w:gz") as archive:
        for relative in files:
            archive.add(root / relative, arcname=relative.as_posix(), recursive=False)
    dataset_id, kernel_id = kaggle_ids(owner, run)
    job = {
        "run": run,
        "tasks": tasks,
        "concurrency": concurrency,
        "context": 8192,  # tokens per request, as the laptop's server
        "timeout_seconds": timeout_seconds,
        "llama_cpp_ref": LLAMA_CPP_REF,
        **(model or DEFAULT_MODEL),
        "bundle_files": len(files),
        "bundle_sha256": file_sha256(data_dir / "bundle.tar.gz"),
    }
    _write_json(data_dir / "job.json", job)
    _write_json(
        data_dir / "dataset-metadata.json",
        {
            "title": f"cosmicforge {run} bench data",
            "id": dataset_id,
            "licenses": [{"name": "other"}],
        },
    )
    shutil.copyfile(SCRIPT, kernel_dir / SCRIPT.name)
    _write_json(
        kernel_dir / "kernel-metadata.json",
        {
            "id": kernel_id,
            "title": f"cosmicforge {run} bench",
            "code_file": SCRIPT.name,
            "language": "python",
            "kernel_type": "script",
            "is_private": True,
            "enable_gpu": True,
            "enable_internet": True,  # uv, llama.cpp source and the model file
            "machine_shape": "NvidiaTeslaT4",
            "dataset_sources": [dataset_id],
            "competition_sources": [],
            "kernel_sources": [],
            "model_sources": [],
        },
    )
    return out


def _write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.models.benchmark.kaggle_job")
    parser.add_argument("--owner", default=None, help="Kaggle username (default: from the CLI)")
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare", help="package the job (offline)")
    prep.add_argument("--run", required=True)
    prep.add_argument("--tasks", default="all", help="comma-separated tasks, or all")
    prep.add_argument("--concurrency", type=int, default=2)
    prep.add_argument("--timeout-seconds", type=float, default=90.0)
    for name, text in (
        ("upload", "create or update the private Kaggle dataset"),
        ("push", "push the private notebook; Kaggle starts the run"),
        ("status", "show the notebook's run status"),
        ("logs", "save the run log to var/benchmarks/kaggle/<run>/run.log"),
        ("download", "download the results to var/benchmarks/kaggle/<run>/results"),
    ):
        commands.add_parser(name, help=text).add_argument("--run", required=True)
    args = parser.parse_args(argv)

    owner = args.owner or os.environ.get("KAGGLE_USERNAME") or owner_from_cli()
    if not owner:
        print("Could not tell the Kaggle username; pass --owner.", file=sys.stderr)
        return 2
    if args.command == "prepare":
        try:
            out = prepare(
                args.run,
                owner,
                tasks=args.tasks,
                concurrency=args.concurrency,
                timeout_seconds=args.timeout_seconds,
            )
        except JobError as exc:
            print(f"Not prepared: {exc}", file=sys.stderr)
            return 2
        job = json.loads((out / "data" / "job.json").read_text(encoding="utf-8"))
        size = (out / "data" / "bundle.tar.gz").stat().st_size
        print(
            f"Prepared {out}: {job['bundle_files']} files ({size / 1e6:.1f} MB), "
            f"model {job['model_file']}, llama.cpp {job['llama_cpp_ref']}"
        )
        return 0

    run_dir = JOBS_ROOT / args.run
    if not run_dir.exists():
        print(f"No prepared run {args.run!r}; run prepare first.", file=sys.stderr)
        return 2
    dataset_id, kernel_id = kaggle_ids(owner, args.run)
    if args.command == "upload":
        if kaggle("datasets", "status", dataset_id, quiet=True) == 0:
            return kaggle(
                "datasets", "version", "-p", str(run_dir / "data"), "-m", f"update {args.run}"
            )
        return kaggle("datasets", "create", "-p", str(run_dir / "data"))
    if args.command == "push":
        return kaggle("kernels", "push", "-p", str(run_dir / "kernel"))
    if args.command == "status":
        return kaggle("kernels", "status", kernel_id)
    if args.command == "logs":
        return save_log(kernel_id, run_dir / "run.log")
    target = run_dir / "results"
    target.mkdir(parents=True, exist_ok=True)
    code = kaggle("kernels", "output", kernel_id, "-p", str(target))
    if code == 0:
        print(f"Results in {target}: open the benchmark.md inside.")
    return code


if __name__ == "__main__":
    sys.exit(main())
