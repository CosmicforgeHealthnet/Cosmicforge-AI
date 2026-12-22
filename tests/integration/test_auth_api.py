"""Central authentication end to end: a product's backend gets an assistant token for
its user, the app uses it, the product is paused, the user signs out."""

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fixtures.auth import assertion, public_pem
from tests.fixtures.karrygo import FakeKarryGo, customer, ok
from tests.fixtures.models import ScriptedModel, say
from tests.integration.conftest import TEST_DATABASE_URL, needs_database

from cosmicforge_ai.main import create_app
from cosmicforge_ai.products import registry
from cosmicforge_ai.products.registry import __main__ as registry_cli
from cosmicforge_ai.shared.config.settings import Settings

pytestmark = needs_database

Db = async_sessionmaker[AsyncSession]
KARRYAM_KEY = Ed25519PrivateKey.generate()
ADA_LOGIN = "customer-token"  # noqa: S105 - test value


@pytest.fixture
def karrygo() -> FakeKarryGo:
    fake = FakeKarryGo()

    def me(request: httpx.Request) -> httpx.Response:
        if request.headers["Authorization"] == "Bearer bayo-token":
            return ok(customer(id="c-77", first_name="Bayo"))
        if request.headers["Authorization"] == "Bearer customer-token":
            return ok(customer())
        return httpx.Response(401, json={"success": False, "error": {"code": "unauthorized"}})

    fake.on("GET /api/v1/customer/me", me)
    return fake


@pytest.fixture
def model() -> ScriptedModel:
    return ScriptedModel()


def settings(**overrides: object) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=TEST_DATABASE_URL or "",
        karryam_customer_url="http://karrygo.test/api/v1/customer",
        karryam_hauling_url="http://karrygo.test/api/v1/hauling",
        karryam_wallet_url="http://karrygo.test/api/v1/payment-wallet",
        karryam_support_url="http://karrygo.test/api/v1/support-disputes",
        kill_switch_cache_seconds=0,
        **overrides,  # type: ignore[arg-type]
    )


@pytest.fixture
async def db(sessions: Db) -> Db:
    await registry.add_key(sessions, "karryam", "k1", public_pem(KARRYAM_KEY), by="test")
    return sessions


@pytest.fixture
def api(karrygo: FakeKarryGo, model: ScriptedModel, db: Db) -> Iterator[TestClient]:
    app = create_app(settings(), http=karrygo.http(), model=model)
    with TestClient(app) as test_client:
        yield test_client


def token_for(api: TestClient, user_token: str = ADA_LOGIN) -> httpx.Response:
    """What the product's backend does: sign an assertion, exchange it with the user's login."""
    return api.post(
        "/v1/auth/token",
        json={"product_assertion": assertion(KARRYAM_KEY), "user_token": user_token},
    )


def bearer(api: TestClient, user_token: str = ADA_LOGIN) -> dict[str, str]:
    response = token_for(api, user_token)
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_a_product_backend_gets_a_token_and_the_app_chats_with_it(
    api: TestClient, model: ScriptedModel
) -> None:
    response = token_for(api)
    assert response.status_code == 200
    body = response.json()
    assert body["product"] == "karryam"
    assert body["token_type"] == "Bearer"  # noqa: S105 - not a secret
    assert body["expires_in"] == 300

    headers = {"Authorization": f"Bearer {body['access_token']}"}
    session_id = api.post("/v1/sessions", headers=headers).json()["session_id"]
    model.steps.append(say("Hello Ada."))
    reply = api.post(
        f"/v1/sessions/{session_id}/messages",
        json={"message": "Hi"},
        headers={**headers, "Accept": "application/json"},
    )

    assert reply.status_code == 200
    assert reply.json()["reply"] == "Hello Ada."


def test_a_forged_product_header_changes_nothing(api: TestClient) -> None:
    headers = bearer(api)
    session_id = api.post("/v1/sessions", headers=headers).json()["session_id"]

    chats = api.get("/v1/sessions", headers={**headers, "X-CF-Product": "healthnet"})

    assert chats.status_code == 200
    assert [chat["session_id"] for chat in chats.json()] == [session_id]


def test_one_users_token_never_reaches_another_users_chats(api: TestClient) -> None:
    ada, bayo = bearer(api), bearer(api, "bayo-token")
    session_id = api.post("/v1/sessions", headers=ada).json()["session_id"]

    response = api.get(f"/v1/sessions/{session_id}/messages", headers=bayo)

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("product_assertion", "user_token", "status", "code"),
    [
        (
            assertion(Ed25519PrivateKey.generate()),
            "customer-token",
            401,
            "INVALID_PRODUCT_CREDENTIAL",
        ),
        (None, "expired-token", 401, "INVALID_TOKEN"),
    ],
)
def test_refused_exchanges(
    api: TestClient, product_assertion: str | None, user_token: str, status: int, code: str
) -> None:
    response = api.post(
        "/v1/auth/token",
        json={
            "product_assertion": product_assertion or assertion(KARRYAM_KEY),
            "user_token": user_token,
        },
    )

    assert response.status_code == status
    assert response.json()["detail"]["code"] == code


async def test_pausing_karryam_stops_new_and_existing_tokens(api: TestClient, db: Db) -> None:
    headers = bearer(api)

    await registry.set_status(db, "karryam", registry.ProductStatus.PAUSED, by="test")

    assert api.post("/v1/sessions", headers=headers).json()["detail"]["code"] == "PRODUCT_PAUSED"
    assert token_for(api).json()["detail"]["code"] == "PRODUCT_PAUSED"

    await registry.set_status(db, "karryam", registry.ProductStatus.ACTIVE, by="test")
    assert api.post("/v1/sessions", headers=headers).status_code == 201


async def test_a_revoked_key_can_no_longer_get_tokens(api: TestClient, db: Db) -> None:
    await registry.revoke_key(db, "karryam", "k1", by="test")

    assert token_for(api).json()["detail"]["code"] == "INVALID_PRODUCT_CREDENTIAL"


def test_signing_out_ends_the_token(api: TestClient) -> None:
    headers = bearer(api)

    assert api.delete("/v1/auth/token", headers=headers).status_code == 204
    assert api.post("/v1/sessions", headers=headers).status_code == 401


def test_the_old_header_sign_in_is_refused_when_switched_off(
    karrygo: FakeKarryGo, model: ScriptedModel, db: Db
) -> None:
    app = create_app(settings(legacy_product_header_auth=False), http=karrygo.http(), model=model)
    legacy = {"Authorization": "Bearer customer-token", "X-CF-Product": "karryam"}

    with TestClient(app) as api:
        response = api.post("/v1/sessions", headers=legacy)

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "INVALID_TOKEN"


async def test_new_products_start_paused_and_keys_are_unique(db: Db) -> None:
    state = await registry.add_product(db, "sandbox", by="test")

    assert state.status is registry.ProductStatus.PAUSED
    with pytest.raises(registry.RegistryError, match="already exists"):
        await registry.add_key(db, "karryam", "k1", public_pem(KARRYAM_KEY), by="test")


async def test_the_sandbox_product_works_end_to_end_in_development(
    karrygo: FakeKarryGo,
    model: ScriptedModel,
    db: Db,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(registry_cli, "DEV_KEYS", tmp_path)
    await registry_cli.dev_setup(db, "sandbox")
    app = create_app(settings(), http=karrygo.http(), model=model)

    with TestClient(app) as api:
        response = api.post(
            "/v1/auth/token",
            json={
                "product_assertion": registry_cli.dev_assertion("sandbox"),
                "user_token": "sandbox:ada",
            },
        )
        headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
        session = api.post("/v1/sessions", headers=headers)

    assert response.status_code == 200
    assert response.json()["product"] == "sandbox"
    assert session.status_code == 201
