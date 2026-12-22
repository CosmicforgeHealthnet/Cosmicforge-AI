"""The Kaggle CLI, for jobs that run on Kaggle's free GPUs: model training
(``learning/training``) and the model benchmark (``models/benchmark``).

Uses the CLI with the token in ``~/.kaggle``. Everything we upload is private.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def kaggle_binary() -> str | None:
    return shutil.which("kaggle") or next(
        (str(p) for p in (Path.home() / ".local" / "bin").glob("kaggle*") if p.is_file()), None
    )


# Run logs contain emoji (Unsloth prints a sloth); Windows consoles default to cp1252
# and the Kaggle CLI crashes printing them unless Python writes UTF-8.
UTF8 = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def kaggle(*args: str, quiet: bool = False) -> int:
    binary = kaggle_binary()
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


def save_log(kernel_id: str, target: Path) -> int:
    """The run's log, readable: Kaggle returns it as JSON chunks of stdout/stderr."""
    binary = kaggle_binary()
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


def owner_from_cli() -> str | None:
    binary = kaggle_binary()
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
