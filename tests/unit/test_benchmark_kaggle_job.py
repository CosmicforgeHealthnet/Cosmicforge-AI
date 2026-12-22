"""The Kaggle benchmark job: only what the benchmark needs is bundled (never secrets,
documents, data or models), the job pins the laptop's exact model file and llama.cpp
release, and the notebook is private with a GPU."""

import json
import tarfile
from pathlib import Path

import pytest

from cosmicforge_ai.models.benchmark import kaggle_job
from cosmicforge_ai.models.benchmark.kaggle import run_benchmark
from cosmicforge_ai.models.benchmark.kaggle_job import JobError, bundle_files, prepare


def fake_repo(root: Path) -> Path:
    files = {
        "src/cosmicforge_ai/__init__.py": "",
        "src/cosmicforge_ai/models/x.py": "X = 1\n",
        "src/cosmicforge_ai/.env": "GROQ_API_KEY=secret\n",
        "src/cosmicforge_ai/keys/staff.pem": "-----BEGIN PRIVATE KEY-----\n",
        "src/cosmicforge_ai/__pycache__/x.cpython-312.pyc": "",
        "benchmarks/sandbox/suite.yaml": "name: sandbox\n",
        "benchmarks/sandbox/spec.pdf": "%PDF",
        "configs/models/registry.yaml": "models: []\n",
        "configs/models/weights.gguf": "GGUF",
        "configs/credentials.json": "{}",
        "pyproject.toml": "[project]\n",
        "uv.lock": "version = 1\n",
        ".env": "DATABASE_URL=postgresql://secret\n",
        "var/benchmarks/old.json": "{}",
        "models/model.gguf": "GGUF",
        "docs/requirements/plan.pdf": "%PDF",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_only_what_the_benchmark_needs_is_bundled_and_never_secrets(tmp_path: Path) -> None:
    names = {p.as_posix() for p in bundle_files(fake_repo(tmp_path))}
    assert names == {
        "src/cosmicforge_ai/__init__.py",
        "src/cosmicforge_ai/models/x.py",
        "benchmarks/sandbox/suite.yaml",
        "configs/models/registry.yaml",
        "pyproject.toml",
        "uv.lock",
    }


def test_the_real_bundle_has_the_benchmark_and_no_secrets() -> None:
    names = [p.as_posix() for p in bundle_files()]
    for needed in (
        "src/cosmicforge_ai/models/benchmark/__main__.py",
        "benchmarks/sandbox/suite.yaml",
        "configs/models/benchmark.yaml",
        "configs/evaluations/sandbox.yaml",
        "src/cosmicforge_ai/prompts/sandbox/agent@v0.md",
        "uv.lock",
    ):
        assert needed in names
    forbidden = (".env", ".pem", ".pdf", ".gguf", "__pycache__", "var/", "models/model")
    assert not [n for n in names if any(bad in n for bad in forbidden)]


def test_prepare_writes_a_private_gpu_job_pinned_to_the_laptops_model(tmp_path: Path) -> None:
    out = prepare(
        "qwen-test",
        "someone",
        root=fake_repo(tmp_path / "repo"),
        jobs_root=tmp_path / "jobs",
        tasks="assistant",
    )

    job = json.loads((out / "data" / "job.json").read_text(encoding="utf-8"))
    assert job["model_sha256"] == (
        "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597"
    )
    assert job["model_file"] == "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
    assert job["llama_cpp_ref"] == "b13368" and job["context"] == 8192
    assert (job["tasks"], job["bundle_files"]) == ("assistant", 6)

    kernel = json.loads((out / "kernel" / "kernel-metadata.json").read_text(encoding="utf-8"))
    assert kernel["is_private"] and kernel["enable_gpu"] and kernel["enable_internet"]
    assert kernel["id"] == "someone/cosmicforge-qwen-test-bench"
    assert kernel["dataset_sources"] == ["someone/cosmicforge-qwen-test-bench-data"]
    assert (out / "kernel" / "run_benchmark.py").read_text(encoding="utf-8") == Path(
        run_benchmark.__file__
    ).read_text(encoding="utf-8")

    with tarfile.open(out / "data" / "bundle.tar.gz") as archive:
        members = archive.getnames()
    assert ".env" not in " ".join(members) and len(members) == 6
    assert job["bundle_sha256"] == kaggle_job.file_sha256(out / "data" / "bundle.tar.gz")


@pytest.mark.parametrize("bad", ["Qwen", "a", "has space", "x" * 31, "under_score"])
def test_run_names_are_checked(tmp_path: Path, bad: str) -> None:
    with pytest.raises(JobError):
        prepare(bad, "someone", root=fake_repo(tmp_path), jobs_root=tmp_path / "jobs")


def test_the_notebook_finds_and_unpacks_the_job(tmp_path: Path) -> None:
    out = prepare(
        "qwen-test", "someone", root=fake_repo(tmp_path / "repo"), jobs_root=tmp_path / "jobs"
    )
    mounted = tmp_path / "input" / "datasets" / "someone" / "bench-data"
    mounted.mkdir(parents=True)
    for name in ("job.json", "bundle.tar.gz"):
        (mounted / name).write_bytes((out / "data" / name).read_bytes())

    found = run_benchmark.find_job(tmp_path / "input")
    run_benchmark.unpack(found, tmp_path / "work")

    assert found == mounted
    assert (tmp_path / "work" / "benchmarks" / "sandbox" / "suite.yaml").exists()
    assert not (tmp_path / "work" / ".env").exists()


def test_the_bundle_also_works_when_kaggle_has_unpacked_it(tmp_path: Path) -> None:
    out = prepare(
        "qwen-test", "someone", root=fake_repo(tmp_path / "repo"), jobs_root=tmp_path / "jobs"
    )
    mounted = tmp_path / "input" / "datasets" / "someone" / "bench-data"
    (mounted / "bundle.tar.gz").mkdir(parents=True)  # Kaggle's own unpacking
    (mounted / "job.json").write_bytes((out / "data" / "job.json").read_bytes())
    with tarfile.open(out / "data" / "bundle.tar.gz") as archive:
        archive.extractall(mounted / "bundle.tar.gz", filter="data")

    run_benchmark.unpack(run_benchmark.find_job(tmp_path / "input"), tmp_path / "work")

    assert (tmp_path / "work" / "benchmarks" / "sandbox" / "suite.yaml").exists()
    assert (tmp_path / "work" / "pyproject.toml").exists()


def test_a_missing_dataset_stops_the_notebook(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="dataset attached"):
        run_benchmark.find_job(tmp_path)
