"""(C19) Which models may teach: their outputs may become training data.

A model's outputs enter a training dataset only when its licence allows it and the
CosmicForge owner has reviewed its terms (PDR C05 and C19). That decision is the
``training_use`` flag in the model registry (``configs/models/registry.yaml``, default
off). Every other model's outputs are inference-only and are rejected by dataset building.

Turning the flag on is a reviewed change: record the licence, and check the serving
provider's terms as well as the model licence.
"""

from cosmicforge_ai.models.registry import registry


def eligible(model: str) -> bool:
    """``model`` as a provider reports it, optionally prefixed with ``route:``."""
    entry = registry().get(model)
    return entry is not None and entry.training_use
