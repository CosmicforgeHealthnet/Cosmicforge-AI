"""The database design document describes every table the models define."""

import importlib
from pathlib import Path

from cosmicforge_ai.database.base import Base

MODULES = (
    "administration",
    "core.orchestration",
    "gateway.sessions",
    "gateway.streaming",
    "identity.staff",
    "knowledge",
    "learning.evaluation",
    "models.usage",
    "products.registry",
    "security.auditing",
    "security.kill_switches",
    "tools.confirmations",
    "tools.execution",
    "tools.idempotency",
)


def test_every_table_is_in_the_erd_and_the_owner_table() -> None:
    for module in MODULES:
        importlib.import_module(f"cosmicforge_ai.{module}.models")
    doc = Path("docs/architecture/database.md").read_text(encoding="utf-8")
    erd = doc.split("```mermaid", 1)[1].split("```", 1)[0]
    owners = doc.split("## Tables by owner", 1)[1]
    missing_erd = [t for t in Base.metadata.tables if f"    {t} {{" not in erd]
    missing_owner = [t for t in Base.metadata.tables if f"`{t}`" not in owners]
    assert not missing_erd, f"add to the ERD in docs/architecture/database.md: {missing_erd}"
    assert not missing_owner, f"add to 'Tables by owner': {missing_owner}"
