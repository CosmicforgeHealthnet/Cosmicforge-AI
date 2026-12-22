# Running the model benchmark on Kaggle

Our own model (the `cpu` route, Qwen3-4B on llama.cpp) is slow on the laptop: a full
benchmark takes 1–3 hours and slows everything else. On a free Kaggle T4 GPU it takes
well under an hour, and the laptop stays free. Code: `src/cosmicforge_ai/models/benchmark/`
(`kaggle_job.py` on the laptop, `kaggle/run_benchmark.py` on Kaggle).

One-time setup is the same as for training (`training-on-kaggle.md`): a Kaggle account
with a verified phone number, and the Kaggle CLI with its token in `~/.kaggle`.

## A run

```bash
make benchmark-kaggle ARGS="prepare --run qwen-baseline"    # offline: bundle + job
make benchmark-kaggle ARGS="upload --run qwen-baseline"     # private Kaggle dataset
make benchmark-kaggle ARGS="push --run qwen-baseline"       # private notebook; Kaggle starts
make benchmark-kaggle ARGS="status --run qwen-baseline"     # queued, running, complete or error
make benchmark-kaggle ARGS="logs --run qwen-baseline"       # progress so far
make benchmark-kaggle ARGS="download --run qwen-baseline"   # -> var/benchmarks/kaggle/<run>/results
```

`prepare` options: `--tasks` (default `all`: assistant and brain), `--concurrency`
(default 2), `--timeout-seconds` (default 90, as `CPU_MODEL_TIMEOUT_SECONDS`).

## What is sent to Kaggle, and what isn't

- **Sent** (private dataset, about 0.3 MB): `src/cosmicforge_ai`, `benchmarks/`, `configs/`,
  `pyproject.toml`, `uv.lock`, and `job.json`.
- **Never sent:** `.env` and keys, `var/`, `models/`, documents and PDFs, tests, `.git`,
  caches. Enforced by `EXCLUDED` / `EXCLUDED_ROOTS` and tested.
- **The model isn't uploaded.** Kaggle downloads the public file
  `unsloth/Qwen3-4B-Instruct-2507-GGUF` / `Qwen3-4B-Instruct-2507-Q4_K_M.gguf`, which has the
  **same SHA-256** as the laptop's `models/model.gguf`
  (`3605803b…c67e597`). The notebook stops if the hash differs.
- No API keys are needed or sent: only the `cpu` route runs there.

## What the notebook does

1. Unpacks the bundle into `/kaggle/working/cf`.
2. Installs uv and the locked dependencies on Python 3.12.
3. Builds llama.cpp **b13368** (the laptop's server release) with CUDA, while the model
   downloads and is checked.
4. Starts `llama-server` with the laptop's settings: `--jinja`, 8192 tokens per request.
5. Runs `python -m cosmicforge_ai.models.benchmark run --routes cpu --no-store`.
6. Writes the results, `environment.json` (GPU, versions, model hash, timings) and the
   server log to `/kaggle/working/results`.

## Reading the results

`results/<benchmark id>/benchmark.md` has the decision per task and every suite's scores;
`reports/` has each case. **Pass rates are comparable with the laptop** (same model file,
same server release and settings). **Latency is the Kaggle GPU's**, not the laptop's or a
production server's: say so wherever it is quoted. A failing model is a result, not a
failed job.
