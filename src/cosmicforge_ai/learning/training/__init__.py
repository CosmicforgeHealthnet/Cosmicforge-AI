"""(C20) Fine-tuning our own models.

Today: LoRA/QLoRA supervised fine-tuning on a free Kaggle T4, driven from a laptop.

    make train ARGS="prepare --run cf-sft-v1 --dataset karryam-v1 --dataset general-v1"
    make train ARGS="upload --run cf-sft-v1"     # private Kaggle dataset
    make train ARGS="push --run cf-sft-v1"       # private notebook; starts the run
    make train ARGS="status --run cf-sft-v1"
    make train ARGS="download --run cf-sft-v1"   # GGUF, adapter, report -> var/models/

- ``bundle``: check, merge and package datasets with the script and its config.
- ``kaggle/train_sft.py``: the training script that runs on Kaggle.
"""
