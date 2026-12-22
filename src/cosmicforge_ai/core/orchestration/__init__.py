"""(C03) Single owner of workflow state, retries, reconciliation and compensation.

- ``states``: the business states of section 12.3 and the one transition function.
- ``store``: the ``workflows`` table (business state and history).
- ``write_flow``: the durable write workflow, engine-neutral.
- ``write_steps``: its steps, using confirmations, execution and verification.
- ``inline``: runs workflows in-process (tests and development only).

DBOS runs them in production through ``infrastructure/orchestration`` (the worker).
Business code depends only on the ``Orchestrator`` interface below, never on DBOS
(AGENTS.md code rule 6), so the engine can be replaced without touching it.
"""

from typing import Protocol

from cosmicforge_ai.security.authentication import ProductPrincipal


class Orchestrator(Protocol):
    async def start_write(self, card_id: str) -> None:
        """Start the write workflow for a new confirmation card. Starting the same card
        twice starts it once."""
        ...

    async def wake(self, card_id: str, principal: ProductPrincipal | None = None) -> None:
        """Tell a card's workflow to look again (it was confirmed or cancelled, or the user
        is back). With ``principal``, first hand over the user's product login so the
        workflow can act as them, kept encrypted and short-lived."""
        ...

    async def close(self) -> None: ...
