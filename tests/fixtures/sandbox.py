"""The sandbox test product, in-process: its mock backend over an ASGI transport."""

from collections.abc import Iterator

import httpx

from cosmicforge_ai.products.framework.client import ProductClient
from cosmicforge_ai.products.sandbox import mock_backend
from cosmicforge_ai.products.sandbox.tools import create_client
from cosmicforge_ai.security.authentication import ProductPrincipal

BASE_URL = "http://sandbox.test"
ADA_LOGIN = "sandbox:ada"  # noqa: S105 - test value
BAYO_LOGIN = "sandbox:bayo"  # noqa: S105 - test value
ADA = ProductPrincipal(product="sandbox", account_id="ada", role="user", access_token=ADA_LOGIN)
BAYO = ProductPrincipal(product="sandbox", account_id="bayo", role="user", access_token=BAYO_LOGIN)


def http() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=mock_backend.app))


def client(transport_client: httpx.AsyncClient) -> ProductClient:
    return create_client(BASE_URL, transport_client)


def fresh_world() -> Iterator[mock_backend.World]:
    mock_backend.world.reset()
    yield mock_backend.world
    mock_backend.world.released.set()
    mock_backend.world.reset()
