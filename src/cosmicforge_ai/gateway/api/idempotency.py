"""Applies ``tools/idempotency`` to an endpoint: run once per ``Idempotency-Key``."""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.tools import idempotency

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias=idempotency.HEADER,
        description="Optional. A unique value per user action (for example a UUID made when "
        "the user taps Send). If the app sends the same request again with the same key, "
        "for example after a dropped connection, it gets the first response back instead "
        "of the action happening twice. Kept for 24 hours.",
        max_length=idempotency.MAX_KEY_LENGTH,
    ),
]


async def run_once(
    request: Request,
    principal: ProductPrincipal,
    key: str | None,
    status_code: int,
    handler: Callable[[], Awaitable[BaseModel]],
) -> BaseModel | JSONResponse:
    if key is None:
        return await handler()
    db = request.app.state.session_factory
    fingerprint = idempotency.request_hash(request.method, request.url.path, await request.body())
    replay = await idempotency.begin(db, principal, key, fingerprint)
    if replay is not None:
        return JSONResponse(
            status_code=replay.status_code,
            content=replay.body,
            headers={"Idempotent-Replayed": "true"},
        )
    try:
        result = await handler()
    except BaseException:
        await idempotency.abandon(db, principal, key)
        raise
    await idempotency.finish(db, principal, key, status_code, result.model_dump(mode="json"))
    return result
