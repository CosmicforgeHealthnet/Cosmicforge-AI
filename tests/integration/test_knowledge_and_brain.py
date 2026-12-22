"""Knowledge search and the public brain API against a real PostgreSQL.

The scope tests here guarantee that each audience sees only what it may: any leak
between products, tenants or data classes fails them.
"""

from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fixtures.karrygo import FakeKarryGo, customer, ok
from tests.fixtures.models import ScriptedModel, WordEmbedder, say
from tests.integration.conftest import TEST_DATABASE_URL, needs_database

from cosmicforge_ai import knowledge
from cosmicforge_ai.knowledge import Collection, KnowledgeError
from cosmicforge_ai.main import create_app
from cosmicforge_ai.policy import DataClass
from cosmicforge_ai.security.abuse import RateLimiter, Window
from cosmicforge_ai.shared.config.settings import Settings

pytestmark = needs_database

JSON = {"Accept": "application/json"}

Db = async_sessionmaker[AsyncSession]

PUBLIC = Collection("cosmicforge-public", "core", DataClass.PUBLIC)
KARRYAM_HELP = Collection("karryam-help", "karryam", DataClass.PUBLIC_PRODUCT)
MEET_HELP = Collection("meet-help", "cf_meet", DataClass.PUBLIC_PRODUCT)
INTERNAL = Collection("cosmicforge-internal", "core", DataClass.INTERNAL)

REFUNDS = "# Refunds\nRefunds for cancelled trips reach your Karryam wallet within 5 working days."
MEET = "# Recordings\nCF Meet recordings are kept for 30 days, then deleted."
MARGINS = "# Margins\nInternal: the Karryam margin target is confidential."
ABOUT = "# About\nCosmicForge builds Karryam, CF Meet and HealthNet."


async def seed(db: Db, embedder: WordEmbedder | None = None) -> None:
    for collection, uri, text in (
        (PUBLIC, "about.md", ABOUT),
        (KARRYAM_HELP, "refunds.md", REFUNDS),
        (MEET_HELP, "recordings.md", MEET),
        (INTERNAL, "margins.md", MARGINS),
    ):
        await knowledge.ingest(db, embedder, collection, title=uri, source_uri=uri, text=text)


def texts(passages: list[knowledge.Passage]) -> str:
    return " ".join(p.text for p in passages)


# ─── knowledge ───────────────────────────────────────────────────────────────


async def test_a_product_user_sees_core_and_their_own_product_only(sessions: Db) -> None:
    await seed(sessions)

    karryam = await knowledge.search(
        sessions, knowledge.product_scope("karryam"), "refunds recordings margin cosmicforge"
    )
    meet = await knowledge.search(
        sessions, knowledge.product_scope("cf_meet"), "refunds recordings margin cosmicforge"
    )

    assert "Refunds" in texts(karryam) and "CosmicForge builds" in texts(karryam)
    assert "recordings" not in texts(karryam)  # CF Meet's help is not Karryam's
    assert "recordings" in texts(meet) and "Refunds" not in texts(meet)
    assert "confidential" not in texts(karryam) + texts(meet)  # internal never shown


async def test_the_public_sees_public_material_of_every_product_but_nothing_internal(
    sessions: Db,
) -> None:
    await seed(sessions)
    found = await knowledge.search(
        sessions, knowledge.public_scope(), "refunds recordings margin target"
    )
    assert "Refunds" in texts(found) and "recordings" in texts(found)
    assert "confidential" not in texts(found)


async def test_another_tenant_sees_nothing(sessions: Db) -> None:
    await seed(sessions)
    scope = knowledge.Scope("other-tenant", knowledge.public_scope().data_classes)
    assert await knowledge.search(sessions, scope, "refunds") == []


async def test_vector_search_finds_passages_without_shared_keywords(sessions: Db) -> None:
    embedder = WordEmbedder()
    await seed(sessions, embedder)
    [vector] = await embedder.embed(["Refunds for cancelled trips"], "query")

    found = await knowledge.search(
        sessions,
        knowledge.product_scope("karryam"),
        "zzz",  # no keyword overlap: only the vector can find it
        query_vector=vector,
        embedding_model=embedder.model,
        limit=1,
    )
    assert "Refunds" in texts(found)


async def test_reingesting_skips_unchanged_and_replaces_changed(sessions: Db) -> None:
    first = await knowledge.ingest(
        sessions, None, KARRYAM_HELP, title="Refunds", source_uri="r.md", text=REFUNDS
    )
    again = await knowledge.ingest(
        sessions, None, KARRYAM_HELP, title="Refunds", source_uri="r.md", text=REFUNDS
    )
    changed = await knowledge.ingest(
        sessions,
        None,
        KARRYAM_HELP,
        title="Refunds",
        source_uri="r.md",
        text=REFUNDS.replace("5 working days", "3 working days"),
    )
    assert (first.status, again.status, changed.status) == ("added", "unchanged", "updated")

    found = texts(await knowledge.search(sessions, knowledge.product_scope("karryam"), "refunds"))
    assert "3 working days" in found and "5 working days" not in found
    [doc] = await knowledge.documents(sessions, "karryam-help")
    assert doc.source_uri == "r.md"
    assert await knowledge.remove(sessions, "karryam-help", "r.md")
    assert await knowledge.documents(sessions) == []


async def test_health_data_is_refused_by_the_knowledge_base(sessions: Db) -> None:
    clinical = Collection("clinical", "healthnet", DataClass.HEALTH)
    with pytest.raises(KnowledgeError, match="may not be stored"):
        await knowledge.ingest(sessions, None, clinical, title="x", source_uri="x", text="x")


# ─── API ─────────────────────────────────────────────────────────────────────

ADA_HEADERS = {"Authorization": "Bearer customer-token", "X-CF-Product": "karryam"}
BAYO_HEADERS = {"Authorization": "Bearer bayo-token", "X-CF-Product": "karryam"}


class FakeCounter:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def expire(self, key: str, seconds: int) -> bool:
        return True


@pytest.fixture
def model() -> ScriptedModel:
    return ScriptedModel()


@pytest.fixture
def api(model: ScriptedModel, sessions: Db) -> Iterator[TestClient]:
    karrygo = FakeKarryGo()

    def me(request: httpx.Request) -> httpx.Response:
        if request.headers["Authorization"] == "Bearer bayo-token":
            return ok(customer(id="c-77", first_name="Bayo"))
        return ok(customer())

    karrygo.on("GET /api/v1/customer/me", me)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=TEST_DATABASE_URL or "",
        karryam_customer_url="http://karrygo.test/api/v1/customer",
        karryam_hauling_url="http://karrygo.test/api/v1/hauling",
        karryam_wallet_url="http://karrygo.test/api/v1/payment-wallet",
        karryam_support_url="http://karrygo.test/api/v1/support-disputes",
    )
    app = create_app(settings, http=karrygo.http(), model=model)
    with TestClient(app) as client:
        app.state.brain_limiter = RateLimiter(FakeCounter(), [Window(60, 3)], prefix="t")
        yield client


def test_anyone_can_ask_the_brain_and_it_cites_public_knowledge(
    api: TestClient, model: ScriptedModel, sessions: Db
) -> None:
    api.portal.call(seed, sessions)  # type: ignore[union-attr]
    model.steps.append(say("Refunds reach your wallet within 5 working days [k1]."))

    response = api.post(
        "/v1/brain/messages", json={"message": "How long do refunds take?"}, headers=JSON
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"].endswith("[k1].")
    assert body["route"] == "scripted"
    assert body["sources"][0]["id"] == "k1" and body["sources"][0]["uri"] == "refunds.md"
    assert "5 working days" in (model.seen[0][0].content or "")
    assert "confidential" not in (model.seen[0][0].content or "")


def test_the_brain_is_rate_limited_per_caller(api: TestClient, model: ScriptedModel) -> None:
    model.steps.append(say("ok"))
    model.repeat_last = True
    codes = [
        api.post("/v1/brain/messages", json={"message": "hi"}, headers=JSON).status_code
        for _ in range(4)
    ]
    assert codes == [200, 200, 200, 429]
    refused = api.post("/v1/brain/messages", json={"message": "hi"}, headers=JSON).json()["detail"]
    assert refused["code"] == "RATE_LIMITED" and refused["data"]["retry_after_seconds"] > 0
