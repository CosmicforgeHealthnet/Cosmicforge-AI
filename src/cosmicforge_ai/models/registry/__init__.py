"""(C05/C22) The model registry: every model the platform may use, with its licence, what
data it may receive, whether its outputs may train our models, its price, and the tasks it
is certified for (AGENTS.md rule 5; spec 14.5).

Reviewed facts live in ``configs/models/registry.yaml``. Certification comes from a
benchmark run (``models/benchmark``) recorded in an ADR, and is added to the file by a
reviewed change: nothing certifies itself.
"""

from datetime import date
from functools import cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from cosmicforge_ai.policy.classes import DataClass

REGISTRY_PATH = Path("configs/models/registry.yaml")

# Tasks a model can be certified for, and the usage purpose that needs each.
TASKS = ("assistant", "brain")
TASK_FOR_PURPOSE = {"chat": "assistant", "brain": "brain"}


class Certification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run: str  # the benchmark run id
    on: date
    adr: str  # e.g. "docs/adr/0004-first-model-benchmark.md"


class ModelEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str  # the model id a route is configured with, e.g. "openai/gpt-oss-120b"
    name: str
    routes: list[str] = Field(min_length=1)
    license: str
    license_reviewed: date
    license_note: str = ""
    external: bool
    data_classes: frozenset[DataClass]
    training_use: bool = False
    price_input_per_million_usd: float = Field(ge=0)
    price_output_per_million_usd: float = Field(ge=0)
    certified: dict[str, Certification] = Field(default_factory=dict)

    def cost_micro_usd(self, input_tokens: int, output_tokens: int) -> int:
        """Estimated cost in millionths of a US dollar."""
        return round(
            input_tokens * self.price_input_per_million_usd
            + output_tokens * self.price_output_per_million_usd
        )


class Registry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    models: list[ModelEntry]

    def get(self, model_id: str | None) -> ModelEntry | None:
        if not model_id:
            return None
        model_id = model_id.split(":", 1)[-1]  # "route:model" as traces report it
        return next((m for m in self.models if m.id == model_id), None)


class RegistryError(ValueError):
    pass


def load(path: Path = REGISTRY_PATH) -> Registry:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        registry = Registry.model_validate(raw)
    except ValueError as exc:
        raise RegistryError(f"{path}: {exc}") from exc
    ids = [m.id for m in registry.models]
    if len(ids) != len(set(ids)):
        raise RegistryError(f"{path}: a model id is listed twice")
    for entry in registry.models:
        unknown = set(entry.certified) - set(TASKS)
        if unknown:
            raise RegistryError(f"{path}: {entry.id} certified for unknown tasks {unknown}")
    return registry


@cache
def registry() -> Registry:
    """The registry from the default path, read once per process."""
    if not REGISTRY_PATH.exists():
        return Registry(models=[])
    return load()
