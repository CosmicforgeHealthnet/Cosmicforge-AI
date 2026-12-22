"""Runs the model benchmark on a Kaggle GPU. Copied into a private Kaggle notebook by
``python -m cosmicforge_ai.models.benchmark.kaggle_job prepare``; standard library only.

1. Find ``job.json`` and ``bundle.tar.gz`` in ``/kaggle/input`` (the private dataset) and
   unpack the code, suites and configs into ``/kaggle/working/cf``.
2. Install uv and the locked dependencies (Python 3.12, as the project requires).
3. Build llama.cpp at the same release as the laptop's server, with CUDA.
4. Download the model file from Hugging Face and check its SHA-256: it must be the very
   file the laptop runs, or the run stops.
5. Start ``llama-server`` with the laptop's settings (``--jinja``, 8192 tokens per request).
6. Run ``python -m cosmicforge_ai.models.benchmark run --routes cpu --no-store``.
7. Write ``environment.json`` (GPU, versions, model hash, timings) next to the results.

Outputs are in ``/kaggle/working/results``; the model and the build stay in ``/tmp`` so
they aren't part of the download. Quality scores are comparable with the laptop (same
file, same settings); latency is this GPU's, not the laptop's or a production server's.
"""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

INPUT_ROOT = Path(os.environ.get("CF_INPUT_ROOT", "/kaggle/input"))
WORK_ROOT = Path(os.environ.get("CF_WORK_ROOT", "/kaggle/working"))
SCRATCH = Path(os.environ.get("CF_SCRATCH", "/tmp/cf"))  # noqa: S108 - Kaggle's local disk
STARTED = time.monotonic()
PORT = 8080
BUILD_NOTES: list[str] = []  # how llama.cpp had to be built, for environment.json


def log(message: str) -> None:
    elapsed = int(time.monotonic() - STARTED)
    print(f"[{elapsed // 60:02d}:{elapsed % 60:02d}] {message}", flush=True)


def run(command: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    log("$ " + " ".join(command))
    subprocess.run(command, cwd=cwd, env=env, check=True)  # noqa: S603 - fixed commands


def find_job(root: Path = INPUT_ROOT) -> Path:
    found = sorted(root.rglob("job.json"))
    if not found:
        raise SystemExit(f"No job.json under {root}: is the dataset attached?")
    return found[0].parent


def unpack(job_dir: Path, target: Path) -> None:
    """Kaggle unpacks ``.tar.gz`` files in datasets by itself, so the bundle arrives
    either as the archive or as its unpacked folder (the one holding pyproject.toml)."""
    target.mkdir(parents=True, exist_ok=True)
    archive_path = job_dir / "bundle.tar.gz"
    if archive_path.is_file():
        with tarfile.open(archive_path) as archive:
            archive.extractall(target, filter="data")
        return
    found = sorted(job_dir.rglob("pyproject.toml"), key=lambda p: len(p.parts))
    if not found:
        listing = [str(p.relative_to(job_dir)) for p in sorted(job_dir.rglob("*"))][:40]
        raise SystemExit(f"No bundle in {job_dir}; found: {listing}")
    shutil.copytree(found[0].parent, target, dirs_exist_ok=True)


def install(project: Path) -> Path:
    run([sys.executable, "-m", "pip", "install", "--quiet", "uv"])
    run(
        ["uv", "sync", "--frozen", "--no-dev", "--no-install-project", "--python", "3.12"],
        cwd=project,
    )
    return project / ".venv" / "bin" / "python"


def build_llama(ref: str, into: Path) -> Path:
    source = into / "llama.cpp"
    run(
        [
            "git",
            "clone",
            "--quiet",
            "--depth",
            "1",
            "--branch",
            ref,
            "https://github.com/ggml-org/llama.cpp",
            str(source),
        ]
    )
    configure = [
        "cmake",
        "-S",
        str(source),
        "-B",
        str(source / "build"),
        "-DGGML_CUDA=ON",
        "-DCMAKE_CUDA_ARCHITECTURES=75",
        "-DLLAMA_CURL=OFF",
        "-DLLAMA_BUILD_TESTS=OFF",
        "-DLLAMA_BUILD_EXAMPLES=OFF",
        "-DCMAKE_BUILD_TYPE=Release",
    ]
    # Kaggle's image has only the CUDA driver *stub* for linking (the real driver comes
    # with the GPU at run time): point CMake at it.
    stubs = Path("/usr/local/cuda/lib64/stubs")
    if stubs.is_dir():
        configure.append(f"-DCMAKE_LIBRARY_PATH={stubs}")
    try:
        run(configure)
    except subprocess.CalledProcessError:
        # Still no driver library: build without CUDA virtual memory management, the
        # only part that needs it. A memory-pool detail; the answers are unchanged.
        log("CMake could not link the CUDA driver; retrying with GGML_CUDA_NO_VMM=ON")
        BUILD_NOTES.append("GGML_CUDA_NO_VMM=ON")
        shutil.rmtree(source / "build", ignore_errors=True)
        run([*configure, "-DGGML_CUDA_NO_VMM=ON"])
    run(
        [
            "cmake",
            "--build",
            str(source / "build"),
            "--target",
            "llama-server",
            "-j",
            str(os.cpu_count() or 4),
        ]
    )
    return source / "build" / "bin" / "llama-server"


def download_model(repo: str, filename: str, expected_sha256: str, into: Path) -> Path:
    into.mkdir(parents=True, exist_ok=True)
    target = into / filename
    url = f"https://huggingface.co/{repo}/resolve/main/{filename}"
    log(f"downloading {url}")
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=60) as response, target.open("wb") as out:  # noqa: S310
        while chunk := response.read(8 << 20):
            digest.update(chunk)
            out.write(chunk)
    actual = digest.hexdigest()
    if actual != expected_sha256:
        raise SystemExit(f"Model file differs from the laptop's: {actual} != {expected_sha256}")
    log(f"model verified: sha256 {actual[:16]}…, {target.stat().st_size:,} bytes")
    return target


def start_server(binary: Path, model: Path, job: dict) -> subprocess.Popen[bytes]:
    slots = int(job["concurrency"])
    command = [
        str(binary),
        "-m",
        str(model),
        "--host",
        "127.0.0.1",
        "--port",
        str(PORT),
        "--jinja",
        # The laptop gives each request 8192 tokens; keep that per slot.
        "-c",
        str(int(job["context"]) * slots),
        "-np",
        str(slots),
        "-ngl",
        "99",
        "--alias",
        job["model_alias"],
    ]
    log("$ " + " ".join(command))
    server_log = (SCRATCH / "llama-server.log").open("wb")
    server = subprocess.Popen(command, stdout=server_log, stderr=subprocess.STDOUT)  # noqa: S603
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise SystemExit("llama-server stopped; see llama-server.log")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=5) as r:  # noqa: S310
                if r.status == 200:
                    log("llama-server ready")
                    return server
        except OSError:
            pass
        time.sleep(3)
    raise SystemExit("llama-server did not become ready in 10 minutes")


def gpu_name() -> str:
    try:
        out = subprocess.run(  # noqa: S603 - fixed command
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def main() -> int:
    job_dir = find_job()
    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    log(f"job {job['run']}: routes cpu, tasks {job['tasks']}, model {job['model_file']}")
    project = WORK_ROOT / "cf"
    results = WORK_ROOT / "results"
    results.mkdir(parents=True, exist_ok=True)
    SCRATCH.mkdir(parents=True, exist_ok=True)
    unpack(job_dir, project)

    timings: dict[str, float] = {}
    model_box: dict[str, Path] = {}
    failure: list[BaseException] = []

    def fetch() -> None:  # the download runs while llama.cpp compiles
        try:
            model_box["path"] = download_model(
                job["model_repo"], job["model_file"], job["model_sha256"], SCRATCH / "model"
            )
        except BaseException as exc:  # reported after the build
            failure.append(exc)

    t = time.monotonic()
    downloader = threading.Thread(target=fetch)
    downloader.start()
    python = install(project)
    timings["install_s"] = round(time.monotonic() - t, 1)
    t = time.monotonic()
    server_binary = build_llama(job["llama_cpp_ref"], SCRATCH)
    timings["build_s"] = round(time.monotonic() - t, 1)
    downloader.join()
    if failure:
        raise failure[0]

    server = start_server(server_binary, model_box["path"], job)
    env = {
        **os.environ,
        "PYTHONPATH": str(project / "src"),
        "PYTHONIOENCODING": "utf-8",
        "APP_ENV": "development",
        "DATABASE_URL": "postgresql+asyncpg://unused@127.0.0.1:1/unused",  # --no-store
        "CPU_MODEL_BASE_URL": f"http://127.0.0.1:{PORT}/v1",
        "CPU_MODEL_NAME": job["model_alias"],
        "CPU_MODEL_TIMEOUT_SECONDS": str(job["timeout_seconds"]),
    }
    t = time.monotonic()
    code = subprocess.run(  # noqa: S603 - fixed command
        [
            str(python),
            "-m",
            "cosmicforge_ai.models.benchmark",
            "run",
            "--routes",
            "cpu",
            "--tasks",
            job["tasks"],
            "--concurrency",
            str(job["concurrency"]),
            "--no-store",
            "--out",
            str(results),
        ],
        cwd=project,
        env=env,
        check=False,
    ).returncode
    timings["benchmark_s"] = round(time.monotonic() - t, 1)
    server.terminate()
    log(f"benchmark finished with exit code {code} (0: every task has a qualifying model)")

    (results / "environment.json").write_text(
        json.dumps(
            {
                "job": job,
                "gpu": gpu_name(),
                "python_runner": platform.python_version(),
                "llama_cpp_ref": job["llama_cpp_ref"],
                "llama_cpp_build_notes": BUILD_NOTES,
                "model_sha256_verified": job["model_sha256"],
                "timings": timings,
                "benchmark_exit_code": code,
                "note": "Latency is this Kaggle GPU's, not the laptop's or a production server's.",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    server_log = SCRATCH / "llama-server.log"
    if server_log.exists():
        (results / "llama-server.log").write_bytes(server_log.read_bytes()[-2_000_000:])
    log(f"results in {results}")
    return 0  # the scores are the result; a failing model is not a failed job


if __name__ == "__main__":
    sys.exit(main())
