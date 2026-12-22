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
import sys

from cosmicforge_ai.infrastructure.kaggle import kaggle as _kaggle
from cosmicforge_ai.infrastructure.kaggle import owner_from_cli as _owner_from_cli
from cosmicforge_ai.infrastructure.kaggle import save_log as _save_log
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


if __name__ == "__main__":
    sys.exit(main())
