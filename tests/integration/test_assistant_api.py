"""/v1/sessions: one plain-language message, from prompt to a confirmed booking."""

from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from tests.fixtures.karrygo import TRIP, FakeKarryGo, customer, fail, ok
from tests.fixtures.models import ScriptedModel, call, say, tool_results
from tests.integration.conftest import TEST_DATABASE_URL, needs_database

from cosmicforge_ai.main import create_app
from cosmicforge_ai.models.failover import FailoverModel
from cosmicforge_ai.models.gateway import ChatModel, ModelError
from cosmicforge_ai.shared.config.settings import Settings

pytestmark = needs_database

ADA = {"Authorization": "Bearer customer-token", "X-CF-Product": "karryam"}
BAYO = {"Authorization": "Bearer bayo-token", "X-CF-Product": "karryam"}


@pytest.fixture
def karrygo() -> FakeKarryGo:
    fake = FakeKarryGo()

    def me(request: httpx.Request) -> httpx.Response:
        if request.headers["Authorization"] == "Bearer bayo-token":
            return ok(customer(id="c-77", first_name="Bayo"))
        return ok(customer())

    fake.on("GET /api/v1/customer/me", me)
    return fake


def client(karrygo: FakeKarryGo, model: ChatModel | None) -> TestClient:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=TEST_DATABASE_URL or "",
        karryam_customer_url="http://karrygo.test/api/v1/customer",
        karryam_hauling_url="http://karrygo.test/api/v1/hauling",
        karryam_wallet_url="http://karrygo.test/api/v1/payment-wallet",
        karryam_support_url="http://karrygo.test/api/v1/support-disputes",
        orchestrator="inline",  # the worker's workflow, in-process
        confirm_wait_seconds=10,
    )
    return TestClient(create_app(settings, http=karrygo.http(), model=model))


@pytest.fixture
def model() -> ScriptedModel:
    return ScriptedModel()


@pytest.fixture
def api(karrygo: FakeKarryGo, model: ScriptedModel, sessions: object) -> Iterator[TestClient]:
    with client(karrygo, model) as test_client:
        yield test_client


def start(api: TestClient, headers: dict[str, str] = ADA) -> str:
    response = api.post("/v1/sessions", headers=headers)
    assert response.status_code == 201
    return response.json()["session_id"]


def send(
    api: TestClient, session_id: str, text: str, headers: dict[str, str] = ADA
) -> httpx.Response:
    return api.post(
        f"/v1/sessions/{session_id}/messages",
        json={"message": text},
        headers={**headers, "Accept": "application/json"},
    )


def test_a_question_is_answered_with_live_data(api: TestClient, model: ScriptedModel) -> None:
    model.steps += [call("karryam.hauling.check_availability"), say("Yes, 2 trucks are online.")]
    session_id = start(api)

    response = send(api, session_id, "Any trucks available?")

    assert response.status_code == 200
    body = response.json()
    assert body["reply"] == "Yes, 2 trucks are online."
    assert body["tool_calls"] == [
        {"tool": "karryam.hauling.check_availability", "status": "ok", "error_code": None}
    ]
    assert body["cards"] == []


def test_a_booking_needs_the_users_confirmation(
    api: TestClient, model: ScriptedModel, karrygo: FakeKarryGo
) -> None:
    model.steps += [call("karryam.hauling.book_truck", TRIP), say("Confirm the card to book.")]
    session_id = start(api)

    response = send(api, session_id, "Book a truck from Ikeja City Mall to Lekki Phase 1")

    assert response.status_code == 200
    [card] = response.json()["cards"]
    assert card["status"] == "pending"
    assert card["amount"]["display"] == "₦9,500"
    assert karrygo.count("POST /api/v1/hauling/customer/bookings") == 0  # not booked yet

    confirmed = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=ADA)

    assert confirmed.status_code == 200
    assert confirmed.json()["execution"]["status"] == "succeeded"
    assert karrygo.count("POST /api/v1/hauling/customer/bookings") == 1


def test_follow_ups_see_the_earlier_conversation(api: TestClient, model: ScriptedModel) -> None:
    model.steps += [
        call("karryam.wallet.get_balance"),
        say("You have ₦100,000."),
        say("You asked about your balance."),
    ]
    session_id = start(api)
    send(api, session_id, "What's my balance?")

    response = send(api, session_id, "What did I just ask?")

    assert response.json()["reply"] == "You asked about your balance."
    roles = [m.role for m in model.seen[2]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]
    history = api.get(f"/v1/sessions/{session_id}/messages", headers=ADA).json()
    assert [(m["role"], m["content"]) for m in history] == [
        ("user", "What's my balance?"),
        ("assistant", "You have ₦100,000."),
        ("user", "What did I just ask?"),
        ("assistant", "You asked about your balance."),
    ]


def test_one_user_cannot_use_or_read_anothers_conversation(
    api: TestClient, model: ScriptedModel
) -> None:
    model.steps += [say("Hello Ada")]
    session_id = start(api, ADA)
    send(api, session_id, "Hi")

    assert send(api, session_id, "Hi", BAYO).status_code == 404
    read = api.get(f"/v1/sessions/{session_id}/messages", headers=BAYO)
    assert read.status_code == 404
    assert read.json()["detail"]["code"] == "SESSION_NOT_FOUND"
    assert model.calls == 1


def test_requires_login(api: TestClient) -> None:
    assert api.post("/v1/sessions").status_code == 401


def test_without_any_model_route_the_assistant_is_unavailable(
    karrygo: FakeKarryGo, sessions: object
) -> None:
    with client(karrygo, None) as no_model:
        session_id = start(no_model)
        response = send(no_model, session_id, "Hi")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "ASSISTANT_NOT_CONFIGURED"


def test_when_every_route_fails_nothing_is_saved_and_the_session_is_freed(
    karrygo: FakeKarryGo, sessions: object
) -> None:
    down = FailoverModel(
        [
            ScriptedModel(ModelError("groq", "HTTP 503"), name="groq", repeat_last=True),
            ScriptedModel(ModelError("cpu", "timeout"), name="cpu", repeat_last=True),
        ]
    )
    with client(karrygo, down) as api:
        session_id = start(api)
        response = send(api, session_id, "Hi")
        history = api.get(f"/v1/sessions/{session_id}/messages", headers=ADA).json()
        retry = send(api, session_id, "Hi again")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "ASSISTANT_UNAVAILABLE"
    assert history == []
    assert retry.json()["detail"]["code"] == "ASSISTANT_UNAVAILABLE"  # not SESSION_BUSY


# ─── from prompt to a verified result (every write works this way) ────────────


def book_by_prompt(api: TestClient, model: ScriptedModel) -> dict[str, object]:
    model.steps += [call("karryam.hauling.book_truck", TRIP), say("Please confirm.")]
    reply = send(api, start(api), "Book a truck from Ikeja City Mall to Lekki Phase 1")
    [card] = reply.json()["cards"]
    return card


def test_confirming_twice_books_once_with_the_card_as_idempotency_key(
    api: TestClient, model: ScriptedModel, karrygo: FakeKarryGo
) -> None:
    card = book_by_prompt(api, model)

    confirmed = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=ADA)
    repeated = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=ADA)
    fetched = api.get(f"/v1/confirmations/{card['card_id']}", headers=ADA)

    execution = confirmed.json()["execution"]
    assert execution["status"] == "succeeded"
    assert execution["reference"] == "b-1"
    assert execution["result"]["status_label"] == "Looking for a truck"
    assert repeated.json()["execution"]["reference"] == "b-1"
    assert fetched.json()["status"] == "confirmed"
    assert len(karrygo.bookings) == 1
    sent = next(r for r in karrygo.calls if r.method == "POST" and r.url.path.endswith("/bookings"))
    assert sent.headers["Idempotency-Key"] == card["card_id"]


def test_cancel_a_booking_by_prompt(
    api: TestClient, model: ScriptedModel, karrygo: FakeKarryGo
) -> None:
    booked = book_by_prompt(api, model)
    api.post(f"/v1/confirmations/{booked['card_id']}/confirm", headers=ADA)
    model.steps += [
        call("karryam.hauling.cancel_booking", {"booking_id": "b-1", "reason": "Plans changed"}),
        say("Confirm to cancel."),
    ]

    [card] = send(api, start(api), "Cancel my booking b-1, plans changed").json()["cards"]
    result = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=ADA).json()

    assert result["execution"]["status"] == "succeeded"
    assert karrygo.bookings["b-1"]["status"] == "cancelled"
    assert karrygo.bookings["b-1"]["cancel_reason"] == "Plans changed"


def test_a_short_wallet_gets_no_card_and_the_reason_reaches_the_model(
    api: TestClient, model: ScriptedModel, karrygo: FakeKarryGo
) -> None:
    karrygo.wallet_kobo = 100_000
    model.steps += [call("karryam.hauling.book_truck", TRIP), say("Your wallet is short.")]

    body = send(api, start(api), "Book a truck").json()

    assert body["cards"] == []
    assert body["tool_calls"][0]["error_code"] == "INSUFFICIENT_FUNDS"
    [result] = tool_results(model.seen[1])
    assert result["message"].startswith("Your wallet has ₦1,000")


def test_a_product_refusal_after_confirm_is_a_failed_execution(
    api: TestClient, model: ScriptedModel, karrygo: FakeKarryGo
) -> None:
    card = book_by_prompt(api, model)
    # The last truck goes offline between the card and the confirmation, so KarryGo refuses.
    karrygo.on(
        "POST /api/v1/hauling/customer/bookings",
        lambda _: fail(503, "service_unavailable", "No truck providers are currently available."),
    )

    result = api.post(f"/v1/confirmations/{card['card_id']}/confirm", headers=ADA).json()

    assert result["execution"]["status"] == "failed"
    assert result["execution"]["message"] == "No truck providers are currently available."


def test_an_invalid_request_uses_the_common_error_shape(api: TestClient) -> None:
    response = send(api, start(api), "")

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "VALIDATION_FAILED"
    [error] = detail["data"]["errors"]
    assert error["location"] == ["body", "message"]


def test_the_direct_tool_endpoints_are_gone(api: TestClient) -> None:
    assert api.get("/v1/tools", headers=ADA).status_code == 404
    response = api.post("/v1/tools/karryam.wallet.get_balance", headers=ADA)
    assert response.status_code == 404
