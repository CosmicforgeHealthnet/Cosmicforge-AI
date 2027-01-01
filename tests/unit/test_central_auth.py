"""Central authentication: which product is calling (service assertions), which user
(the product says), and the assistant token that joins them."""

import time
from datetime import UTC, datetime

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from tests.fixtures.auth import FakeStore, assertion

from cosmicforge_ai.products.registry import ProductState, ProductStatus
from cosmicforge_ai.products.registry.config import ProductConfig
from cosmicforge_ai.security.authentication import (
    AuthenticationError,
    AuthFailure,
    ProductPrincipal,
)
from cosmicforge_ai.security.authentication.assistant_tokens import AssistantTokens
from cosmicforge_ai.security.authentication.central import CentralAuth
from cosmicforge_ai.security.authentication.service_tokens import ServiceAssertions
from cosmicforge_ai.security.kill_switches import ProductSwitch
from cosmicforge_ai.shared.errors import PlatformError

GOOD = "good-user-token"  # noqa: S105 - test value


class FakeAuthenticator:
    def __init__(self, product: str = "karryam", role: str = "customer") -> None:
        self.product = product
        self.role = role
        self.failure: AuthFailure | None = None
        self.calls = 0

    async def authenticate(self, token: str) -> ProductPrincipal:
        self.calls += 1
        if self.failure:
            raise AuthenticationError(self.failure)
        if not (token.startswith(GOOD) or token.count(".") == 2):  # or a JWT login
            raise AuthenticationError(AuthFailure.INVALID_TOKEN)
        return ProductPrincipal(
            product=self.product, account_id="c-42", role=self.role, access_token=token
        )


class World:
    """One test's products, keys, statuses and stores."""

    def __init__(self, *, legacy: bool = False) -> None:
        self.karryam_key = Ed25519PrivateKey.generate()
        self.cfmeet_key = Ed25519PrivateKey.generate()
        self.keys: dict[tuple[str, str], Ed25519PublicKey] = {
            ("karryam", "k1"): self.karryam_key.public_key(),
            ("cfmeet", "m1"): self.cfmeet_key.public_key(),
        }
        self.status = {"karryam": ProductStatus.ACTIVE, "cfmeet": ProductStatus.ACTIVE}
        self.keys_down = False
        self.status_down = False
        self.store = FakeStore()
        self.karryam = FakeAuthenticator()
        self.cfmeet = FakeAuthenticator(product="cfmeet", role="member")
        self.now = time.time()
        self.signing_key = Ed25519PrivateKey.generate()
        products = {
            "karryam": ProductConfig(
                id="karryam", name="Karryam", roles=frozenset({"customer"}), tenant="t-k"
            ),
            "cfmeet": ProductConfig(id="cfmeet", name="CF Meet", roles=frozenset({"member"})),
        }

        async def key(product: str, kid: str) -> Ed25519PublicKey | None:
            if self.keys_down:
                raise ConnectionError("database down")
            return self.keys.get((product, kid))

        async def state(product: str) -> ProductState | None:
            if self.status_down:
                raise ConnectionError("database down")
            status = self.status.get(product)
            if status is None:
                return None
            return ProductState(product, status, None, None, datetime.now(UTC))

        self.tokens = AssistantTokens(self.signing_key, self.store, clock=lambda: self.now)
        self.auth = CentralAuth(
            products=products,
            authenticators={"karryam": self.karryam, "cfmeet": self.cfmeet},
            assertions=ServiceAssertions(key, self.store),
            tokens=self.tokens,
            switch=ProductSwitch(state, products, cache_seconds=0),
            legacy_header=legacy,
        )

    def assertion(self, **kwargs: object) -> str:
        return assertion(self.karryam_key, **kwargs)  # type: ignore[arg-type]

    async def token(self, user_token: str = GOOD) -> str:
        return (await self.auth.exchange(self.assertion(), user_token)).access_token


async def refused(coro: object) -> str:
    with pytest.raises((AuthenticationError, PlatformError)) as caught:
        await coro  # type: ignore[misc]
    exc = caught.value
    return exc.reason.value if isinstance(exc, AuthenticationError) else exc.code


# ─── exchange: which product, which user ──────────────────────────────────────


async def test_exchange_binds_the_token_to_the_product_and_user() -> None:
    world = World()

    issued = await world.auth.exchange(world.assertion(), GOOD)
    principal = await world.auth.principal(issued.access_token, None)

    assert issued.product == "karryam"
    assert issued.expires_in == 300
    assert principal.product == "karryam"
    assert principal.account_id == "c-42"
    assert principal.role == "customer"
    assert principal.tenant == "t-k"  # from configs/products, not from the caller
    assert principal.access_token == GOOD  # kept server-side to act as the user


async def test_the_user_token_is_not_inside_the_assistant_token() -> None:
    world = World()

    token = await world.token()

    claims = jwt.decode(token, options={"verify_signature": False})
    assert GOOD not in token
    assert set(claims) == {"iss", "aud", "sub", "product", "role", "tenant", "iat", "exp", "jti"}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"aud": "someone-else"},
        {"lifetime": -30},  # expired
        {"lifetime": 600},  # longer than 60 seconds
        {"drop": ("jti",)},
        {"drop": ("exp",)},
        {"jti": "short"},
        {"kid": "unknown"},  # not registered, or revoked
        {"product": "cfmeet"},  # Karryam's key claiming to be CF Meet
        {"iat": int(time.time()) + 120, "exp": int(time.time()) + 150},  # from the future
    ],
)
async def test_bad_assertions_are_refused(kwargs: dict[str, object]) -> None:
    world = World()

    reason = await refused(world.auth.exchange(world.assertion(**kwargs), GOOD))

    assert reason == "invalid_product_credential"
    assert world.karryam.calls == 0  # the user's token is never sent anywhere


async def test_an_assertion_signed_with_another_key_is_refused() -> None:
    world = World()
    forged = assertion(Ed25519PrivateKey.generate())

    assert await refused(world.auth.exchange(forged, GOOD)) == "invalid_product_credential"


async def test_a_shared_secret_assertion_is_refused() -> None:
    world = World()
    hs256 = assertion("not-a-key-pair-secret-of-32-bytes!", algorithm="HS256")

    assert await refused(world.auth.exchange(hs256, GOOD)) == "invalid_product_credential"


async def test_garbage_is_refused() -> None:
    assert await refused(World().auth.exchange("not.a.jwt", GOOD)) == "invalid_product_credential"


async def test_an_assertion_works_only_once() -> None:
    world = World()
    once = world.assertion()
    await world.auth.exchange(once, GOOD)

    assert await refused(world.auth.exchange(once, GOOD)) == "invalid_product_credential"


async def test_each_product_is_checked_with_its_own_key() -> None:
    world = World()
    meet = assertion(world.cfmeet_key, product="cfmeet", kid="m1")

    token = (await world.auth.exchange(meet, GOOD)).access_token

    assert (await world.auth.principal(token, None)).product == "cfmeet"


async def test_replay_store_down_fails_closed() -> None:
    world = World()
    world.store.down = True

    assert await refused(world.auth.exchange(world.assertion(), GOOD)) == "auth_unavailable"


async def test_key_lookup_down_fails_closed() -> None:
    world = World()
    world.keys_down = True

    assert await refused(world.auth.exchange(world.assertion(), GOOD)) == "auth_unavailable"


async def test_a_paused_product_gets_no_tokens() -> None:
    world = World()
    world.status["karryam"] = ProductStatus.PAUSED

    assert await refused(world.auth.exchange(world.assertion(), GOOD)) == "PRODUCT_PAUSED"
    assert world.karryam.calls == 0


async def test_a_product_with_a_key_but_no_config_is_not_served() -> None:
    world = World()
    stray = Ed25519PrivateKey.generate()
    world.keys[("stray", "s1")] = stray.public_key()
    world.status["stray"] = ProductStatus.ACTIVE

    reason = await refused(world.auth.exchange(assertion(stray, product="stray", kid="s1"), GOOD))

    assert reason == "UNKNOWN_PRODUCT"


async def test_the_product_decides_whether_the_user_is_valid() -> None:
    world = World()

    assert await refused(world.auth.exchange(world.assertion(), "expired")) == "invalid_token"


async def test_a_role_the_product_has_not_enabled_is_refused() -> None:
    world = World()
    world.karryam.role = "driver"

    assert await refused(world.auth.exchange(world.assertion(), GOOD)) == "role_not_allowed"


async def test_product_outage_during_exchange() -> None:
    world = World()
    world.karryam.failure = AuthFailure.PRODUCT_UNAVAILABLE

    assert await refused(world.auth.exchange(world.assertion(), GOOD)) == "product_unavailable"


# ─── the assistant token on every request ─────────────────────────────────────


async def test_a_tampered_token_is_refused() -> None:
    world = World()
    header, payload, signature = (await world.token()).split(".")
    other = jwt.encode(
        {"product": "cfmeet"}, Ed25519PrivateKey.generate(), algorithm="EdDSA"
    ).split(".")[1]

    reason = await refused(world.auth.principal(f"{header}.{other}.{signature}", None))

    assert reason == "invalid_token"


async def test_a_token_from_another_signing_key_is_refused() -> None:
    world, other = World(), World()

    assert await refused(world.auth.principal(await other.token(), None)) == "invalid_token"


async def test_a_service_assertion_is_not_an_assistant_token() -> None:
    world = World()

    assert await refused(world.auth.principal(world.assertion(), None)) == "invalid_token"


async def test_an_expired_token_is_refused() -> None:
    world = World()
    token = await world.token()
    world.now += 301

    assert await refused(world.auth.principal(token, None)) == "invalid_token"


async def test_signing_out_ends_the_token_at_once() -> None:
    world = World()
    token = await world.token()

    await world.auth.sign_out(token)

    assert await refused(world.auth.principal(token, None)) == "invalid_token"


async def test_an_identity_revocation_ends_every_token_of_that_user() -> None:
    world = World()
    world.now -= 5  # tokens must not be issued in the future (real time checks iat)
    first = await world.token()
    second = await world.token()

    await world.auth.revoke_user("karryam", "c-42")

    assert await refused(world.auth.principal(first, None)) == "invalid_token"
    assert await refused(world.auth.principal(second, None)) == "invalid_token"
    # The product still decides: a fresh exchange a second later works again.
    world.now += 1
    fresh = await world.token()
    assert (await world.auth.principal(fresh, None)).account_id == "c-42"


async def test_revoking_one_user_leaves_others_signed_in() -> None:
    world = World()
    token = await world.token()

    await world.auth.revoke_user("karryam", "someone-else")
    await world.auth.revoke_user("cfmeet", "c-42")  # same id, another product

    assert (await world.auth.principal(token, None)).account_id == "c-42"


async def test_pausing_a_product_stops_tokens_already_issued() -> None:
    world = World()
    token = await world.token()
    world.status["karryam"] = ProductStatus.PAUSED

    assert await refused(world.auth.principal(token, None)) == "PRODUCT_PAUSED"


async def test_store_down_fails_closed() -> None:
    world = World()
    token = await world.token()
    world.store.down = True

    assert await refused(world.auth.principal(token, None)) == "auth_unavailable"


async def test_the_lifetime_never_outlasts_the_users_own_login() -> None:
    world = World()
    # The product's own login (a JWT) expires in 90 seconds.
    product_login = jwt.encode(
        {"exp": int(world.now) + 90}, "the-products-own-secret-32-bytes", algorithm="HS256"
    )

    issued = await world.auth.exchange(world.assertion(), product_login)

    assert issued.expires_in == 90


async def test_a_forged_product_header_is_ignored() -> None:
    world = World()
    token = await world.token()

    principal = await world.auth.principal(token, "cfmeet")

    assert principal.product == "karryam"


async def test_missing_token() -> None:
    assert await refused(World().auth.principal(None, None)) == "missing_token"


# ─── legacy: the user's product token plus X-CF-Product ──────────────────────


async def test_legacy_header_works_only_when_enabled() -> None:
    on, off = World(legacy=True), World(legacy=False)

    principal = await on.auth.principal(GOOD, "karryam")

    assert principal.product == "karryam"
    assert principal.tenant == "t-k"
    assert await refused(off.auth.principal(GOOD, "karryam")) == "invalid_token"


async def test_legacy_header_respects_the_kill_switch() -> None:
    world = World(legacy=True)
    world.status["karryam"] = ProductStatus.PAUSED

    assert await refused(world.auth.principal(GOOD, "karryam")) == "PRODUCT_PAUSED"
    assert world.karryam.calls == 0


async def test_legacy_header_for_an_unknown_product() -> None:
    world = World(legacy=True)

    assert await refused(world.auth.principal(GOOD, "healthnet")) == "UNKNOWN_PRODUCT"
