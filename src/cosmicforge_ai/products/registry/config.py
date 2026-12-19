"""Reviewed, non-secret product settings: ``configs/products/<product>.yaml``.

What may change at runtime (on/off, public keys) lives in the database instead, so a
product can be paused or a key revoked without a deploy.
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from cosmicforge_ai.policy.classes import DataClass

CONFIG_DIR = Path("configs/products")


class ProductConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    name: str
    tenant: str = "cosmicforge"
    # The class of this product's conversations (a health product is ``health``).
    data_class: DataClass = DataClass.PERSONAL_OPERATIONAL
    # Roles the product's users may have; a verified user with another role is refused.
    roles: frozenset[str] = Field(min_length=1)
    # Only for testing the platform without a real product backend. Never served in
    # staging or production.
    development_only: bool = False


class ConfigError(ValueError):
    pass


def load_configs(directory: Path = CONFIG_DIR) -> dict[str, ProductConfig]:
    """Every product config in ``directory``. A bad file stops startup rather than
    failing later on a user's request."""
    configs: dict[str, ProductConfig] = {}
    for path in sorted(directory.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        try:
            config = ProductConfig.model_validate(raw)
        except ValueError as exc:
            raise ConfigError(f"{path}: {exc}") from exc
        if config.id != path.stem:
            raise ConfigError(f"{path}: id {config.id!r} does not match the file name")
        configs[config.id] = config
    return configs
