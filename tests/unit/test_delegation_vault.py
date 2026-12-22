"""The delegation vault: the user's login, encrypted, short-lived, bound to one card."""

import time

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tests.fixtures.auth import FakeStore

from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authentication.delegation import (
    MAX_SECONDS,
    DelegationVault,
    vault_key,
)

LOGIN = "user-login-token"  # noqa: S105 - test value
ADA = ProductPrincipal(
    product="sandbox", account_id="ada", role="user", access_token=LOGIN, tenant="t1"
)


def vault(store: FakeStore | None = None, key: Ed25519PrivateKey | None = None) -> DelegationVault:
    return DelegationVault(store or FakeStore(), vault_key(key or Ed25519PrivateKey.generate()))


async def test_the_worker_reads_back_exactly_what_the_api_stored() -> None:
    store, key = FakeStore(), Ed25519PrivateKey.generate()
    await vault(store, key).put("card-1", ADA)

    assert await vault(store, key).get("card-1") == ADA


async def test_the_login_is_never_stored_readable() -> None:
    store = FakeStore()
    await vault(store).put("card-1", ADA)

    (stored,) = store.data.values()
    assert LOGIN not in stored and LOGIN.encode().hex() not in stored


async def test_another_key_cannot_read_it() -> None:
    store = FakeStore()
    await vault(store).put("card-1", ADA)

    assert await vault(store).get("card-1") is None


async def test_an_entry_moved_to_another_card_cannot_be_read() -> None:
    store, key = FakeStore(), Ed25519PrivateKey.generate()
    await vault(store, key).put("card-1", ADA)
    store.data["auth:delegation:card-2"] = store.data["auth:delegation:card-1"]

    assert await vault(store, key).get("card-2") is None


async def test_it_lasts_no_longer_than_the_login_and_at_most_an_hour() -> None:
    store = FakeStore()
    short = jwt.encode({"exp": int(time.time()) + 120}, "secret-of-the-product-32-bytes!!")
    await vault(store).put("short", ProductPrincipal("sandbox", "ada", "user", short))
    await vault(store).put("plain", ADA)

    assert 110 <= (store.ttl["auth:delegation:short"] or 0) <= 120
    assert store.ttl["auth:delegation:plain"] == MAX_SECONDS


async def test_an_unreachable_store_means_no_login() -> None:
    store = FakeStore()
    await vault(store).put("card-1", ADA)
    store.down = True

    assert await vault(store).get("card-1") is None
