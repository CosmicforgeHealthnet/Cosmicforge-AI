from collections.abc import Callable
from typing import Any

import httpx
import pytest

from cosmicforge_ai.observability.logging import request_id_var
from cosmicforge_ai.products.framework.client import READ_RETRIES, ProductClient
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.products.karryam.product import KarryGoFormat

TOKEN = "user-token"  # noqa: S105 - test value


def make_client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[ProductClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    async def no_sleep(_: float) -> None:
        return None

    client = ProductClient(
        product="karryam",
        base_url="http://karrygo.test/api/v1/hauling/",
        http=httpx.AsyncClient(transport=httpx.MockTransport(record)),
        response_format=KarryGoFormat(),
        sleep=no_sleep,
    )
    return client, seen


def karrygo_error(status: int, code: str, message: str = "Nope.") -> httpx.Response:
    body: dict[str, Any] = {
        "success": False,
        "error": {"code": code, "message": message, "request_id": "kg-1"},
    }
    return httpx.Response(status, json=body)


async def test_returns_data_and_sends_user_token_and_request_id() -> None:
    client, seen = make_client(
        lambda _: httpx.Response(200, json={"success": True, "data": {"id": "b1"}})
    )
    request_id_var.set("req-123")

    assert await client.get("/customer/bookings/b1", token=TOKEN) == {"id": "b1"}

    sent = seen[0]
    assert str(sent.url) == "http://karrygo.test/api/v1/hauling/customer/bookings/b1"
    assert sent.headers["Authorization"] == f"Bearer {TOKEN}"
    assert sent.headers["X-Request-ID"] == "req-123"


async def test_maps_karrygo_error_envelope() -> None:
    client, _ = make_client(
        lambda _: karrygo_error(401, "unauthorized", "Your session has expired.")
    )

    with pytest.raises(ProductError) as caught:
        await client.get("/me", token=TOKEN)

    error = caught.value
    assert error.code is ErrorCode.UNAUTHORIZED
    assert error.message == "Your session has expired."
    assert error.request_id == "kg-1"
    assert not error.retryable


async def test_read_is_retried_until_it_succeeds() -> None:
    responses = iter(
        [
            karrygo_error(503, "service_unavailable"),
            httpx.Response(200, json={"success": True, "data": 1}),
        ]
    )
    client, seen = make_client(lambda _: next(responses))

    assert await client.get("/customer/availability", token=TOKEN) == 1
    assert len(seen) == 2


async def test_read_gives_up_after_three_retries() -> None:
    client, seen = make_client(lambda _: karrygo_error(503, "service_unavailable"))

    with pytest.raises(ProductError) as caught:
        await client.get("/customer/availability", token=TOKEN)

    assert caught.value.code is ErrorCode.UNAVAILABLE
    assert len(seen) == 1 + READ_RETRIES


async def test_write_is_never_retried_and_sends_idempotency_key() -> None:
    client, seen = make_client(
        lambda _: karrygo_error(503, "service_unavailable", "No truck providers.")
    )

    with pytest.raises(ProductError) as caught:
        await client.post("/customer/bookings", token=TOKEN, json={}, idempotency_key="exec-1")

    assert len(seen) == 1
    assert seen[0].headers["Idempotency-Key"] == "exec-1"
    # A 503 is an explicit refusal: nothing was booked.
    assert not caught.value.outcome_unknown


async def test_write_timeout_has_unknown_outcome() -> None:
    def time_out(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client, seen = make_client(time_out)

    with pytest.raises(ProductError) as caught:
        await client.post("/customer/bookings", token=TOKEN, json={})

    assert caught.value.code is ErrorCode.TIMEOUT
    assert caught.value.outcome_unknown
    assert len(seen) == 1


async def test_write_that_never_connected_has_known_outcome() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client, _ = make_client(refuse)

    with pytest.raises(ProductError) as caught:
        await client.post("/customer/bookings", token=TOKEN, json={})

    assert caught.value.code is ErrorCode.UNAVAILABLE
    assert not caught.value.outcome_unknown


async def test_write_server_error_has_unknown_outcome() -> None:
    client, _ = make_client(lambda _: karrygo_error(500, "internal_error"))

    with pytest.raises(ProductError) as caught:
        await client.put("/customer/bookings/b1/cancel", token=TOKEN, json={})

    assert caught.value.outcome_unknown


async def test_non_json_gateway_error_uses_http_status() -> None:
    client, _ = make_client(lambda _: httpx.Response(502, text="<html>Bad Gateway</html>"))

    with pytest.raises(ProductError) as caught:
        await client.get("/me", token=TOKEN)

    assert caught.value.code is ErrorCode.UNAVAILABLE
