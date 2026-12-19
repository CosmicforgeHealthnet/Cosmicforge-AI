"""Command line for training runs on Kaggle.

    python -m cosmicforge_ai.learning.training prepare --run cf-sft-v1 --dataset karryam-v1
    python -m cosmicforge_ai.learning.training upload --run cf-sft-v1
    python -m cosmicforge_ai.learning.training push --run cf-sft-v1
    python -m cosmicforge_ai.learning.training status --run cf-sft-v1
    python -m cosmicforge_ai.learning.training download --run cf-sft-v1

``prepare`` works offline. ``upload``, ``push``, ``status`` and ``download`` call the
Kaggle CLI with the token in ``~/.kaggle``. Uploaded datasets and notebooks are
private. The Kaggle account owner comes from ``--owner``, ``KAGGLE_USERNAME`` or
``kaggle config view``.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from cosmicforge_ai.learning.evaluation.cases import REPO_ROOT
from cosmicforge_ai.learning.training.bundle import TRAINING_ROOT, BundleError, kaggle_ids, prepare

MODELS_ROOT = REPO_ROOT / "var" / "models"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.learning.training")
    parser.add_argument("--owner", default=None, help="Kaggle username (default: from the CLI)")
    commands = parser.add_subparsers(dest="command", required=True)

    prep = commands.add_parser("prepare", help="package datasets and the script (offline)")
    prep.add_argument("--run", required=True)
    prep.add_argument(
        "--dataset", action="append", required=True, help="var/datasets/<name>; repeatable"
    )
    prep.add_argument("--base-model", default=None)
    prep.add_argument("--epochs", type=float, default=None)
    prep.add_argument("--max-seq-length", type=int, default=None)
    prep.add_argument("--max-hours", type=float, default=None)
    prep.add_argument("--resume-from", default=None, help="checkpoint path inside /kaggle/input")

    for name, text in (
        ("upload", "create or update the private Kaggle dataset"),
        ("push", "push the private notebook; Kaggle starts the run"),
        ("status", "show the notebook's run status"),
        ("download", "download the run's outputs to var/models/<run>"),
        ("logs", "save just the run log to var/models/<run>/run.log (fast)"),
    ):
        commands.add_parser(name, help=text).add_argument("--run", required=True)

    args = parser.parse_args(argv)
    owner = args.owner or os.environ.get("KAGGLE_USERNAME") or _owner_from_cli()
    if not owner:
        print("Could not tell the Kaggle username; pass --owner.", file=sys.stderr)
        return 2

    if args.command == "prepare":
        overrides = {
            key: value
            for key, value in {
                "base_model": args.base_model,
                "epochs": args.epochs,
                "max_seq_length": args.max_seq_length,
                "max_hours": args.max_hours,
                "resume_from": args.resume_from,
            }.items()
            if value is not None
        }
        try:
            out = prepare(args.run, args.dataset, owner, overrides)
        except BundleError as exc:
            print(f"Not prepared: {exc}", file=sys.stderr)
            return 2
        lineage = json.loads((out / "data" / "lineage.json").read_text(encoding="utf-8"))
        print(
            f"Prepared {out}: {lineage['train_rows']} train, "
            f"{lineage['validation_rows']} validation "
            f"examples from {', '.join(args.dataset)}"
        )
        return 0

    run_dir = TRAINING_ROOT / args.run
    if not run_dir.exists():
        print(f"No prepared run {args.run!r}; run prepare first.", file=sys.stderr)
        return 2
    dataset_id, kernel_id = kaggle_ids(owner, args.run)

    if args.command == "upload":
        exists = _kaggle("datasets", "status", dataset_id, quiet=True) == 0
        if exists:
            return _kaggle(
                "datasets",
                "version",
                "-p",
                str(run_dir / "data"),
                "-m",
                f"update {args.run}",
                "--dir-mode",
                "zip",
            )
        return _kaggle("datasets", "create", "-p", str(run_dir / "data"), "--dir-mode", "zip")
    if args.command == "push":
        return _kaggle("kernels", "push", "-p", str(run_dir / "kernel"))
    if args.command == "status":
        return _kaggle("kernels", "status", kernel_id)
    if args.command == "logs":
        return _save_log(kernel_id, MODELS_ROOT / args.run / "run.log")
    target = MODELS_ROOT / args.run
    target.mkdir(parents=True, exist_ok=True)
    code = _kaggle("kernels", "output", kernel_id, "-p", str(target))
    if code == 0:
        print(f"Outputs in {target}. Read report.json before using the model.")
    return code


def _kaggle_binary() -> str | None:
    return shutil.which("kaggle") or next(
        (str(p) for p in (Path.home() / ".local" / "bin").glob("kaggle*") if p.is_file()), None
    )


# Run logs contain emoji (Unsloth prints a sloth); Windows consoles default to cp1252
# and the Kaggle CLI crashes printing them unless Python writes UTF-8.
UTF8 = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def _kaggle(*args: str, quiet: bool = False) -> int:
    binary = _kaggle_binary()
    if binary is None:
        print("Kaggle CLI not found: `uv tool install kaggle --with six`.", file=sys.stderr)
        return 2
    result = subprocess.run(  # noqa: S603 - fixed command, arguments from this CLI
        [binary, *args],
        capture_output=quiet,
        text=True,
        encoding="utf-8",
        env=os.environ | UTF8,
        check=False,
    )
    return result.returncode


def _save_log(kernel_id: str, target: Path) -> int:
    """The run's log, readable: Kaggle returns it as JSON chunks of stdout/stderr."""
    binary = _kaggle_binary()
    if binary is None:
        print("Kaggle CLI not found: `uv tool install kaggle --with six`.", file=sys.stderr)
        return 2
    result = subprocess.run(  # noqa: S603 - fixed command
        [binary, "kernels", "logs", kernel_id],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=os.environ | UTF8,
        check=False,
    )
    if result.returncode != 0:
        print(result.stderr or result.stdout, file=sys.stderr)
        return result.returncode
    try:
        text = "".join(chunk.get("data", "") for chunk in json.loads(result.stdout))
    except (json.JSONDecodeError, AttributeError):
        text = result.stdout
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    progress = [line for line in text.splitlines() if line.startswith("[") and "] " in line[:12]]
    for line in progress[-15:]:
        print(line)
    print(f"Full log: {target}")
    return 0


def _owner_from_cli() -> str | None:
    binary = _kaggle_binary()
    if binary is None:
        return None
    result = subprocess.run(  # noqa: S603 - fixed command
        [binary, "config", "view"], capture_output=True, text=True, check=False
    )
    for line in result.stdout.splitlines():
        if "username" in line.lower() and ":" in line:
            value = line.split(":", 1)[1].strip()
            if value and value.lower() != "none":
                return value
    return None


if __name__ == "__main__":
    sys.exit(main())
