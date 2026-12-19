"""(C18) Dataset engineering: synthetic, verified training data for our own models.

    make dataset ARGS="preview --set karryam --count 20"
    make dataset ARGS="generate --set karryam --count 200 --route groq --name karryam-v1"

- ``scenarios``: recipes for requests with known right answers; products add theirs.
- ``general``: product-neutral arithmetic and reasoning scenarios.
- ``sets``: every scenario set by name.
- ``contamination``: keep evaluation cases (``benchmarks/``) out of training data.
- ``verify``: accept a teacher's answer only when code confirms it.
- ``export``: chat-format JSONL for fine-tuning.
- ``generate``: the resumable build loop, then the train/validation split and manifest.

Datasets are written to ``var/datasets/<name>/`` and never committed.
"""
