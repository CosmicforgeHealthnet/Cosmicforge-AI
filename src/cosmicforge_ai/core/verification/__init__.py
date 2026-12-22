"""(C03) Single owner of verifying results: nothing is reported as done until the
product confirms it (principle 3).

A write tool with ``verify`` is read back from the product after it is sent:

- ``verified``: the product shows exactly what was asked for → succeeded;
- ``mismatch``: it happened but differs (for example another fare) → succeeded, with the
  difference recorded as a warning, because the product owns the truth;
- ``unverified``: not found yet, or the product didn't answer → reconcile, never resend.

A tool without ``verify`` confirms the result inside ``execute`` itself.
"""

import logging
from typing import Any

from cosmicforge_ai.products.framework.errors import ProductError
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.tools.registry import Verification, VerifyStatus, WriteTool

logger = logging.getLogger(__name__)


async def verify(
    tool: WriteTool, principal: ProductPrincipal, payload: dict[str, Any], reference: str
) -> Verification:
    if tool.verify is None:
        return Verification(VerifyStatus.VERIFIED)
    try:
        return await tool.verify(principal, payload, reference)
    except ProductError as exc:
        logger.warning(
            "verification unanswered: tool=%s reference=%s code=%s",
            tool.definition.name,
            reference,
            exc.code.value,
        )
        return Verification(VerifyStatus.UNVERIFIED)
