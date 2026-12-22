"""Chat history like a chat app: list, rename, delete, and recall of earlier chats.

The recall tests are the guarantee behind "each user, in each app": what one user
said is never recalled for another user, or in another app, or after it is deleted.
"""

from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fixtures.karrygo import FakeKarryGo, customer, ok
from tests.fixtures.models import ScriptedModel, say
from tests.integration.conftest import TEST_DATABASE_URL, needs_database

from cosmicforge_ai.core.intelligence import Assistant
from cosmicforge_ai.gateway import sessions
from cosmicforge_ai.main import create_app
from cosmicforge_ai.models.gateway import Message
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.security.authorization import SpendingLimits
from cosmicforge_ai.shared.config.settings import Settings
from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.tools.confirmations import ConfirmationPolicy
from cosmicforge_ai.tools.registry import ToolRegistry

pytestmark = needs_database

Db = async_sessionmaker[AsyncSession]


def principal(product: str = "karryam", account: str = "c-42") -> ProductPrincipal:
    return ProductPrincipal(product=product, account_id=account, role="customer", access_token="t")  # noqa: S106


ADA = principal()
BAYO = principal(account="c-77")
ADA_IN_MEET = principal("cf_meet")
ADA_IN_HEALTH = principal("healthnet")


async def chat(db: Db, who: ProductPrincipal, *turns: tuple[str, str]) -> str:
    """A finished chat: each (user said, assistant replied) pair is stored as in production."""
    model = ScriptedModel(*(say(reply) for _, reply in turns))
    assistant = Assistant(
        model=model,
        registry=ToolRegistry(),
        confirmation_policy=ConfirmationPolicy(
            ttl=timedelta(minutes=5), limits=SpendingLimits(per_action_minor=1, daily_minor=1)
        ),
    )
    info = await sessions.create(db, who)
    for said, _ in turns:
        await sessions.send_message(db, assistant, who, info.session_id, said)
    return info.session_id


async def recall(db: Db, who: ProductPrincipal, text: str, exclude: str | None = None) -> list[str]:
    return [p.said for p in await sessions.search_history(db, who, text, exclude, 6)]


# ─── recall ──────────────────────────────────────────────────────────────────


async def test_earlier_chats_are_recalled_with_the_assistants_answer(sessions_db: Db) -> None:
    await chat(sessions_db, ADA, ("My shop is at 5 Broad Street, Marina", "Noted. Where to?"))

    [past] = await sessions.search_history(sessions_db, ADA, "send a truck to my shop", None, 6)

    assert past.said == "My shop is at 5 Broad Street, Marina"
    assert past.replied == "Noted. Where to?"
    assert past.title == "My shop is at 5 Broad Street, Marina"


async def test_recall_never_crosses_users_or_apps(sessions_db: Db) -> None:
    await chat(sessions_db, ADA, ("My shop is at 5 Broad Street", "Noted."))

    assert await recall(sessions_db, ADA, "my shop") == ["My shop is at 5 Broad Street"]
    assert await recall(sessions_db, BAYO, "my shop") == []  # another user
    assert await recall(sessions_db, ADA_IN_MEET, "my shop") == []  # same user, another app


async def test_the_current_chat_is_left_out(sessions_db: Db) -> None:
    current = await chat(sessions_db, ADA, ("My shop is at 5 Broad Street", "Noted."))
    assert await recall(sessions_db, ADA, "my shop", exclude=current) == []


async def test_deleted_chats_are_no_longer_recalled(sessions_db: Db) -> None:
    first = await chat(sessions_db, ADA, ("My shop is at 5 Broad Street", "Noted."))
    await chat(sessions_db, ADA, ("My shop moved to 9 Awolowo Road", "Updated."))

    await sessions.delete_chat(sessions_db, ADA, first)
    assert await recall(sessions_db, ADA, "my shop") == ["My shop moved to 9 Awolowo Road"]

    assert await sessions.delete_all_chats(sessions_db, ADA) == 1
    assert await recall(sessions_db, ADA, "my shop") == []


async def test_health_chats_are_kept_but_never_recalled(sessions_db: Db) -> None:
    # HealthNet has no assistant yet, so the chat is stored the way a turn stores it.
    info = await sessions.create(sessions_db, ADA_IN_HEALTH)
    await sessions._save(  # noqa: SLF001
        sessions_db,
        info.session_id,
        [
            Message(role="user", content="My blood pressure medicine is X"),
            Message(role="assistant", content="Noted."),
        ],
    )
    assert await recall(sessions_db, ADA_IN_HEALTH, "blood pressure medicine") == []
    assert len(await sessions.chats(sessions_db, ADA_IN_HEALTH)) == 1


async def test_only_what_the_user_said_is_searched(sessions_db: Db) -> None:
    await chat(sessions_db, ADA, ("hello", "The wallet balance is shown in the app."))
    assert await recall(sessions_db, ADA, "wallet balance") == []


# ─── chat list ───────────────────────────────────────────────────────────────


async def test_chats_are_listed_newest_first_with_titles(sessions_db: Db) -> None:
    await chat(sessions_db, ADA, ("Any trucks available?", "Yes."))
    newest = await chat(sessions_db, ADA, ("Book a truck\nfrom Ikeja", "Card ready."))
    empty = (await sessions.create(sessions_db, ADA)).session_id
    await chat(sessions_db, BAYO, ("Bayo's chat", "Hi."))

    listed = await sessions.chats(sessions_db, ADA)

    assert [c.title for c in listed] == ["New chat", "Book a truck", "Any trucks available?"]
    assert listed[0].session_id == empty and listed[1].session_id == newest


async def test_rename_and_delete_only_your_own_chats(sessions_db: Db) -> None:
    mine = await chat(sessions_db, ADA, ("Any trucks?", "Yes."))

    renamed = await sessions.rename(sessions_db, ADA, mine, "  Trucks   today ")
    assert renamed.title == "Trucks today"
    for attempt in (
        sessions.rename(sessions_db, BAYO, mine, "hijacked"),
        sessions.delete_chat(sessions_db, BAYO, mine),
    ):
        with pytest.raises(PlatformError, match="SESSION_NOT_FOUND"):
            await attempt
    assert await sessions.delete_all_chats(sessions_db, BAYO) == 0
    assert [c.title for c in await sessions.chats(sessions_db, ADA)] == ["Trucks today"]


# ─── API ─────────────────────────────────────────────────────────────────────

ADA_HEADERS = {"Authorization": "Bearer customer-token", "X-CF-Product": "karryam"}
BAYO_HEADERS = {"Authorization": "Bearer bayo-token", "X-CF-Product": "karryam"}


@pytest.fixture
def sessions_db(sessions: Db) -> Db:
    return sessions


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
    with TestClient(create_app(settings, http=karrygo.http(), model=model)) as client:
        yield client


def send(api: TestClient, session_id: str, text: str, headers: dict[str, str] = ADA_HEADERS):  # noqa: ANN201
    return api.post(
        f"/v1/sessions/{session_id}/messages",
        json={"message": text},
        headers={**headers, "Accept": "application/json"},
    )


def test_a_new_chat_recalls_what_was_said_in_an_old_one(
    api: TestClient, model: ScriptedModel
) -> None:
    model.steps += [say("Noted. Where to?"), say("Sending it to 5 Broad Street [c1].")]
    old = api.post("/v1/sessions", headers=ADA_HEADERS).json()["session_id"]
    send(api, old, "My shop is at 5 Broad Street, Marina")

    new = api.post("/v1/sessions", headers=ADA_HEADERS).json()["session_id"]
    response = send(api, new, "Send a truck to my shop")

    assert response.status_code == 200, response.text
    [source] = response.json()["sources"]
    assert source["id"] == "c1" and source["kind"] == "chat" and source["session_id"] == old
    assert "They said: My shop is at 5 Broad Street, Marina" in (model.seen[1][0].content or "")


def test_chat_list_rename_and_delete_over_the_api(api: TestClient, model: ScriptedModel) -> None:
    model.steps += [say("Yes, 2 trucks."), say("Hi Bayo.")]
    ada_chat = api.post("/v1/sessions", headers=ADA_HEADERS).json()["session_id"]
    send(api, ada_chat, "Any trucks available?")
    bayo_chat = api.post("/v1/sessions", headers=BAYO_HEADERS).json()["session_id"]
    send(api, bayo_chat, "Hello", BAYO_HEADERS)

    listed = api.get("/v1/sessions", headers=ADA_HEADERS).json()
    assert [(c["session_id"], c["title"]) for c in listed] == [(ada_chat, "Any trucks available?")]

    renamed = api.patch(f"/v1/sessions/{ada_chat}", json={"title": "Trucks"}, headers=ADA_HEADERS)
    assert renamed.json()["title"] == "Trucks"
    assert api.delete(f"/v1/sessions/{ada_chat}", headers=BAYO_HEADERS).status_code == 404
    assert api.delete(f"/v1/sessions/{ada_chat}", headers=ADA_HEADERS).status_code == 204
    assert api.get(f"/v1/sessions/{ada_chat}/messages", headers=ADA_HEADERS).status_code == 404

    assert api.delete("/v1/sessions", headers=BAYO_HEADERS).json() == {"deleted": 1}
    assert api.get("/v1/sessions", headers=BAYO_HEADERS).json() == []
    assert api.get("/v1/sessions").status_code == 401  # sign-in required
