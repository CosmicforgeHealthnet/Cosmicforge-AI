# Training on Kaggle

Our model is fine-tuned on a free Kaggle T4 GPU and run on the laptop with
llama.cpp. The laptop prepares and sends the job; Kaggle trains; the laptop
downloads the result and evaluates it. Code: `src/cosmicforge_ai/learning/training/`.

## One-time setup

1. Kaggle account with a **verified phone number** (needed for GPU and internet).
2. Kaggle CLI on the laptop: `uv tool install kaggle --with six`, token in
   `~/.kaggle/access_token` (Settings → API on Kaggle). Never paste the token in chats
   or notebooks.
3. Datasets built with `make dataset` (see `dataset-generation.md`).

## A run

```bash
make train ARGS="prepare --run cf-sft-v1 --dataset karryam-v1 --dataset general-v1"
make train ARGS="upload --run cf-sft-v1"     # private Kaggle dataset
make train ARGS="push --run cf-sft-v1"       # private notebook; Kaggle starts training
make train ARGS="status --run cf-sft-v1"     # queued, running, complete or error
make train ARGS="download --run cf-sft-v1"   # -> var/models/cf-sft-v1/
```

`prepare` refuses data that may not be trained on: a dataset whose teacher is not
eligible, whose data class is not `synthetic`, whose files changed after they were
built, or with a malformed example. It records lineage (source manifests, git
commit, file hashes) in `lineage.json`, which travels with the data and into the
final `report.json`.

Options for `prepare`: `--base-model`, `--epochs`, `--max-seq-length`,
`--max-hours`, `--resume-from`. Defaults are in `TrainingConfig` in
`kaggle/train_sft.py`.

## What the Kaggle job does

1. Installs Unsloth and loads the base model in 4-bit (default
   `unsloth/Qwen3-4B-Instruct-2507`, Apache-2.0; confirm the id on Hugging Face).
2. Validates every example, renders it with the model's own chat template including
   the tool definitions, and drops examples longer than `max_seq_length`.
3. Trains a LoRA adapter on the assistant turns only. Saves a checkpoint every 50
   steps and stops itself after `max_hours` (default 8), saving first.
4. Tries the adapter on a few validation conversations.
5. Saves the adapter, exports one 4-bit GGUF (`<run>.Q4_K_M.gguf`, about 2.5 GB for a
   4B model) and deletes the large intermediate files.
6. Writes `report.json`: config, lineage, token lengths, losses, samples, versions,
   GPU, and the hash of every output.

**Read `report.json` before using a model.** Check `gguf_error`, the
`training.final_eval` loss, `data.*.too_long` and the samples.

## Continuing a stopped run

Kaggle keeps a run's outputs. Add the previous notebook's output as an input in the
Kaggle UI, then prepare with `--resume-from /kaggle/input/<that-output>/checkpoints/<checkpoint-N>`.

## After download

Run the GGUF with llama.cpp's `llama-server --jinja -m var/models/<run>/<run>.Q4_K_M.gguf`,
set `CPU_MODEL_BASE_URL=http://localhost:8080/v1` and `CPU_MODEL_NAME=<run>` in
`.env`, and evaluate:

```bash
make eval ARGS="run --suite all --route cpu --concurrency 1"
```

A model is used only after it passes the evaluation suites (AGENTS.md code rule 5).

## Known limits

- First runs may need small fixes on Kaggle: Unsloth, TRL and Transformers rename
  arguments between versions. The script passes only arguments the installed versions
  accept, but the training itself cannot be tested without a GPU.
- `machine_shape: NvidiaTeslaT4` is requested in `kernel-metadata.json`. If Kaggle
  assigns a P100 (compute capability 6.0, which Unsloth does not support), choose
  "GPU T4 x2" in the notebook's settings and run it again.
- Free quota is about 30 GPU hours a week, and sessions end after about 12 hours.
