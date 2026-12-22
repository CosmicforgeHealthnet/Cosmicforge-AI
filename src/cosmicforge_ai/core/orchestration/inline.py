"""Runs workflows inside the API process, as asyncio tasks. Tests and development only.

Same workflow code and steps as the worker, but **not crash-safe**: a workflow running
here is lost if the process stops (the database still records what happened, so
nothing runs twice). Refused in staging and production.
"""

import asyncio
import logging

from cosmicforge_ai.core.orchestration.write_flow import WriteSteps, write_flow
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authentication.delegation import DelegationVault

logger = logging.getLogger(__name__)


class _Wakeable:
    def __init__(self) -> None:
        self.event = asyncio.Event()

    async def wait(self, topic: str, timeout_seconds: float) -> object | None:
        try:
            await asyncio.wait_for(self.event.wait(), timeout_seconds)
        except TimeoutError:
            return None
        finally:
            self.event.clear()
        return topic


class InlineOrchestrator:
    def __init__(self, steps: WriteSteps, vault: DelegationVault) -> None:
        self._steps = steps
        self._vault = vault
        self._tasks: dict[str, asyncio.Task[str]] = {}
        self._wakers: dict[str, _Wakeable] = {}

    async def start_write(self, card_id: str) -> None:
        if card_id in self._tasks:
            return
        waker = _Wakeable()
        self._wakers[card_id] = waker
        task = asyncio.create_task(write_flow(waker, self._steps, card_id), name=card_id)
        task.add_done_callback(self._finished)
        self._tasks[card_id] = task

    async def wake(self, card_id: str, principal: ProductPrincipal | None = None) -> None:
        if principal is not None:
            await self._vault.put(card_id, principal)
        waker = self._wakers.get(card_id)
        if waker is not None:
            waker.event.set()

    async def close(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()
        self._wakers.clear()

    def _finished(self, task: "asyncio.Task[str]") -> None:
        if task.cancelled():
            return
        if task.exception() is not None:
            logger.error("inline workflow %s failed", task.get_name(), exc_info=task.exception())
