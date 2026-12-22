"""Central Admin end to end: staff sign-in with mandatory MFA, kill switches (R2 on,
R3 off with a second person), approvals, staff management and the audit log."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial

import pyotp
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from fastapi.testclient import TestClient
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fixtures import sandbox
from tests.fixtures.models import ScriptedModel
from tests.integration.conftest import TEST_DATABASE_URL, needs_database

from cosmicforge_ai.identity import staff
from cosmicforge_ai.identity.staff.models import StaffMfaRow, StaffRow, StaffSessionRow
from cosmicforge_ai.identity.staff.secrets import StaffKeys
from cosmicforge_ai.main import create_app
from cosmicforge_ai.products import registry as products
from cosmicforge_ai.security import auditing
from cosmicforge_ai.security.authentication.assistant_tokens import load_signing_key
from cosmicforge_ai.shared.config.settings import Settings

pytestmark = needs_database

Db = async_sessionmaker[AsyncSession]
PASSWORD = "correct horse battery staple"  # noqa: S105 - test value
PEM = (
    Ed25519PrivateKey.generate()
    .private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    .decode()
)
KEYS = StaffKeys(load_signing_key(PEM))


class Person:
    def __init__(self, staff_id: str, email: str, secret: str) -> None:
        self.id, self.email, self.secret = staff_id, email, secret
        self.token = ""

    def code(self) -> str:
        return pyotp.TOTP(self.secret).now()

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


async def make_staff(db: Db, email: str, role: str = "owner") -> Person:
    view, enrolment = await staff.create_owner(
        db, KEYS, email=email, name=email.split("@")[0], password=PASSWORD, by="test"
    )
    await staff.activate_mfa(db, KEYS, view.id, pyotp.TOTP(enrolment.secret).now())
    async with db.begin() as session:
        await session.execute(update(StaffRow).where(StaffRow.id == view.id).values(role=role))
    return Person(view.id, view.email, enrolment.secret)


async def fresh_code_window(db: Db, person: Person) -> None:
    """Each code works once; tests sign in and step up within seconds, so forget the
    last used step (test only)."""
    async with db.begin() as session:
        await session.execute(
            update(StaffMfaRow).where(StaffMfaRow.staff_id == person.id).values(last_used_step=0)
        )


async def sign_in(api: TestClient, db: Db, person: Person) -> Person:
    await fresh_code_window(db, person)
    challenge = api.post("/v1/admin/auth/login", json={"email": person.email, "password": PASSWORD})
    assert challenge.status_code == 200, challenge.text
    opened = api.post(
        "/v1/admin/auth/login/mfa",
        json={"challenge_token": challenge.json()["challenge_token"], "code": person.code()},
    )
    assert opened.status_code == 200, opened.text
    person.token = opened.json()["session_token"]
    return person


async def make_mfa_stale(db: Db, person: Person) -> None:
    async with db.begin() as session:
        await session.execute(
            update(StaffSessionRow)
            .where(StaffSessionRow.staff_id == person.id)
            .values(mfa_verified_at=datetime.now(UTC) - timedelta(minutes=10))
        )


@pytest.fixture
def api(sessions: Db) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=TEST_DATABASE_URL or "",
        assistant_token_signing_key=PEM,
        orchestrator="inline",
        kill_switch_cache_seconds=0,
        staff_login_per_minute=1000,
    )
    with TestClient(create_app(settings, http=sandbox.http(), model=ScriptedModel())) as client:
        yield client


def code_of(response: object) -> str:
    return response.json()["detail"]["code"]  # type: ignore[attr-defined]


# ─── sign-in ──────────────────────────────────────────────────────────────────


async def test_sign_in_is_password_then_code_then_session(api: TestClient, sessions: Db) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))

    me = api.get("/v1/admin/auth/session", headers=ada.auth)
    assert me.status_code == 200 and me.json()["role"] == "owner"
    assert api.post("/v1/admin/auth/logout", headers=ada.auth).status_code == 204
    assert code_of(api.get("/v1/admin/auth/session", headers=ada.auth)) == "SESSION_INVALID"


async def test_failures_lock_the_account_and_never_say_why(api: TestClient, sessions: Db) -> None:
    await make_staff(sessions, "ada@hq.test")
    unknown = api.post("/v1/admin/auth/login", json={"email": "who@hq.test", "password": "x" * 12})
    for _ in range(5):
        api.post("/v1/admin/auth/login", json={"email": "ada@hq.test", "password": "x" * 12})

    locked = api.post("/v1/admin/auth/login", json={"email": "ada@hq.test", "password": PASSWORD})

    assert code_of(unknown) == code_of(locked) == "LOGIN_FAILED"  # same answer for both


async def test_an_authenticator_code_works_once(api: TestClient, sessions: Db) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))

    reused = api.post("/v1/admin/auth/step-up", headers=ada.auth, json={"code": ada.code()})

    assert code_of(reused) == "MFA_CODE_INVALID"


async def test_a_recovery_code_works_once(api: TestClient, sessions: Db) -> None:
    view, enrolment = await staff.create_owner(
        sessions, KEYS, email="ada@hq.test", name="Ada", password=PASSWORD, by="test"
    )
    codes = await staff.activate_mfa(sessions, KEYS, view.id, pyotp.TOTP(enrolment.secret).now())
    first = api.post("/v1/admin/auth/login", json={"email": "ada@hq.test", "password": PASSWORD})
    second = api.post("/v1/admin/auth/login", json={"email": "ada@hq.test", "password": PASSWORD})

    used = api.post(
        "/v1/admin/auth/login/mfa",
        json={"challenge_token": first.json()["challenge_token"], "recovery_code": codes[0]},
    )
    again = api.post(
        "/v1/admin/auth/login/mfa",
        json={"challenge_token": second.json()["challenge_token"], "recovery_code": codes[0]},
    )

    assert used.status_code == 200 and code_of(again) == "LOGIN_FAILED"


async def test_staff_and_product_tokens_are_not_interchangeable(
    api: TestClient, sessions: Db
) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))

    assert api.post("/v1/sessions", headers=ada.auth).status_code == 401
    product = {"Authorization": f"Bearer {sandbox.ADA_LOGIN}", "X-CF-Product": "sandbox"}
    assert code_of(api.get("/v1/admin/kill-switches", headers=product)) == "SESSION_INVALID"


# ─── kill switches ────────────────────────────────────────────────────────────


async def test_stopping_is_immediate_and_resuming_needs_a_second_person(
    api: TestClient, sessions: Db
) -> None:
    await products.add_product(sessions, "sandbox", by="test")
    await products.set_status(sessions, "sandbox", products.ProductStatus.ACTIVE, by="test")
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))
    bayo = await sign_in(api, sessions, await make_staff(sessions, "bayo@hq.test"))

    on = api.post(
        "/v1/admin/kill-switches",
        headers=ada.auth,
        json={"scope": "writes", "reason": "wrong prices on orders"},
    )
    assert on.status_code == 201
    assert api.get("/v1/status?product=sandbox").json()["assistant"] == "read_only"

    request = api.post(
        f"/v1/admin/kill-switches/{on.json()['id']}/off",
        headers=ada.auth,
        json={"reason": "prices fixed and checked"},
    )
    assert request.status_code == 202
    approval = request.json()["id"]
    own = api.post(
        f"/v1/admin/approvals/{approval}/approve",
        headers=ada.auth,
        json={"note": "approving my own"},
    )
    assert code_of(own) == "SELF_APPROVAL"
    assert api.get("/v1/status?product=sandbox").json()["assistant"] == "read_only"

    done = api.post(
        f"/v1/admin/approvals/{approval}/approve",
        headers=bayo.auth,
        json={"note": "checked the fix"},
    )
    assert done.status_code == 200 and done.json()["approval"]["status"] == "approved"
    assert api.get("/v1/status?product=sandbox").json()["assistant"] == "available"
    history = api.get("/v1/admin/kill-switches/history", headers=bayo.auth).json()
    assert [e["action"] for e in history] == ["kill_switch.off", "kill_switch.on"]


async def test_the_whole_platform_switch(api: TestClient, sessions: Db) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))
    api.post(
        "/v1/admin/kill-switches",
        headers=ada.auth,
        json={"scope": "platform", "reason": "major incident"},
    )

    brain = api.post("/v1/brain/messages", json={"message": "hello"})

    assert brain.status_code == 503 and code_of(brain) == "PLATFORM_PAUSED"


async def test_stale_mfa_needs_a_step_up_first(api: TestClient, sessions: Db) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))
    await make_mfa_stale(sessions, ada)
    body = {"scope": "provider", "target": "groq", "reason": "provider outage"}

    refused = api.post("/v1/admin/kill-switches", headers=ada.auth, json=body)
    await fresh_code_window(sessions, ada)
    stepped = api.post("/v1/admin/auth/step-up", headers=ada.auth, json={"code": ada.code()})
    allowed = api.post("/v1/admin/kill-switches", headers=ada.auth, json=body)

    assert code_of(refused) == "MFA_STEP_UP_REQUIRED"
    assert stepped.status_code == 200 and allowed.status_code == 201


async def test_a_viewer_can_look_but_not_switch(api: TestClient, sessions: Db) -> None:
    vic = await sign_in(api, sessions, await make_staff(sessions, "vic@hq.test", "viewer"))

    assert api.get("/v1/admin/kill-switches", headers=vic.auth).status_code == 200
    refused = api.post(
        "/v1/admin/kill-switches",
        headers=vic.auth,
        json={"scope": "writes", "reason": "just trying"},
    )
    assert code_of(refused) == "FORBIDDEN"


# ─── staff ────────────────────────────────────────────────────────────────────


async def test_inviting_someone_needs_approval_then_they_set_up_mfa(
    api: TestClient, sessions: Db
) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))
    bayo = await sign_in(api, sessions, await make_staff(sessions, "bayo@hq.test"))
    request = api.post(
        "/v1/admin/staff",
        headers=ada.auth,
        json={
            "email": "ope@hq.test",
            "name": "Ope",
            "role": "operator",
            "reason": "new on-call",
        },
    )
    decision = api.post(
        f"/v1/admin/approvals/{request.json()['id']}/approve",
        headers=bayo.auth,
        json={"note": "agreed in standup"},
    )
    token = decision.json()["shown_once"]["setup_token"]
    assert "setup_token" not in str(decision.json()["approval"])  # never stored readable

    enrol = api.post("/v1/admin/auth/setup", json={"setup_token": token, "password": PASSWORD})
    secret = enrol.json()["authenticator_secret"]
    confirm = api.post(
        "/v1/admin/auth/setup/confirm",
        json={"setup_token": token, "code": pyotp.TOTP(secret).now()},
    )
    assert len(confirm.json()["recovery_codes"]) == 10
    reused = api.post("/v1/admin/auth/setup", json={"setup_token": token, "password": PASSWORD})
    assert code_of(reused) == "SETUP_INVALID"

    ope = await sign_in(
        api,
        sessions,
        Person(decision.json()["approval"]["result"]["staff_id"], "ope@hq.test", secret),
    )
    assert api.get("/v1/admin/auth/session", headers=ope.auth).json()["role"] == "operator"


async def test_disabling_someone_ends_their_session_at_once(api: TestClient, sessions: Db) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))
    ope = await sign_in(api, sessions, await make_staff(sessions, "ope@hq.test", "operator"))

    disabled = api.post(
        f"/v1/admin/staff/{ope.id}/disable", headers=ada.auth, json={"reason": "laptop stolen"}
    )

    assert disabled.json()["status"] == "disabled"
    assert code_of(api.get("/v1/admin/auth/session", headers=ope.auth)) == "SESSION_INVALID"


async def test_the_last_owner_cannot_be_removed(api: TestClient, sessions: Db) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))

    refused = api.post(
        f"/v1/admin/staff/{ada.id}/disable", headers=ada.auth, json={"reason": "testing the guard"}
    )

    assert code_of(refused) == "LAST_OWNER"


async def test_only_an_owner_approves_owner_access(api: TestClient, sessions: Db) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))
    sam = await sign_in(api, sessions, await make_staff(sessions, "sam@hq.test", "security_admin"))
    request = api.post(
        "/v1/admin/staff",
        headers=ada.auth,
        json={
            "email": "new@hq.test",
            "name": "New",
            "role": "owner",
            "reason": "second owner",
        },
    )

    refused = api.post(
        f"/v1/admin/approvals/{request.json()['id']}/approve",
        headers=sam.auth,
        json={"note": "looks fine"},
    )

    assert code_of(refused) == "OWNER_REQUIRED"
    pending = api.get("/v1/admin/approvals", headers=ada.auth).json()
    assert [a["id"] for a in pending] == [request.json()["id"]]  # still waiting for an owner


# ─── audit ────────────────────────────────────────────────────────────────────


async def test_audit_reads_need_a_reason_and_are_themselves_recorded(
    api: TestClient, sessions: Db
) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))

    no_reason = api.get("/v1/admin/audit", headers=ada.auth)
    events = api.get("/v1/admin/audit?justification=incident 42 review", headers=ada.auth)

    assert no_reason.status_code == 422
    assert events.json()[0]["action"] == "audit.read"


async def test_the_audit_log_cannot_be_edited_and_tampering_is_detected(
    api: TestClient, sessions: Db
) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))
    api.post(
        "/v1/admin/kill-switches",
        headers=ada.auth,
        json={"scope": "tool", "target": "sandbox.orders.create", "reason": "bug in tool"},
    )
    assert api.get("/v1/admin/audit/verify", headers=ada.auth).json()["ok"] is True

    with pytest.raises(Exception, match="append-only"):
        async with sessions.begin() as session:
            await session.execute(text("UPDATE admin_audit_events SET reason = 'nothing'"))

    # Someone with database superpowers changes history: the chain shows it.
    async with sessions.begin() as session:
        await session.execute(text("ALTER TABLE admin_audit_events DISABLE TRIGGER USER"))
        await session.execute(
            text("UPDATE admin_audit_events SET reason = 'nothing' WHERE action = 'kill_switch.on'")
        )
        await session.execute(text("ALTER TABLE admin_audit_events ENABLE TRIGGER USER"))
    check = await auditing.verify(sessions)
    assert check.ok is False and check.first_broken_id is not None


# ─── writes switched off reach the worker too ─────────────────────────────────


async def test_a_writes_switch_stops_new_cards_and_queued_writes(sessions: Db) -> None:
    from tests.fixtures.auth import FakeStore
    from tests.integration.test_durable_writes import NO_WAIT, HandOverOnly, card_for

    from cosmicforge_ai.core.orchestration.inline import _Wakeable
    from cosmicforge_ai.core.orchestration.write_flow import write_flow
    from cosmicforge_ai.core.orchestration.write_steps import CardWriteSteps
    from cosmicforge_ai.products.sandbox import mock_backend
    from cosmicforge_ai.products.sandbox.tools import sandbox_tools
    from cosmicforge_ai.security import kill_switches
    from cosmicforge_ai.security.authentication.delegation import DelegationVault, vault_key
    from cosmicforge_ai.security.kill_switches import Scope, Switchboard
    from cosmicforge_ai.security.kill_switches import store as switch_store
    from cosmicforge_ai.shared.errors import PlatformError
    from cosmicforge_ai.tools import confirmations
    from cosmicforge_ai.tools.registry import ToolRegistry

    previous = kill_switches.board()
    kill_switches.install(Switchboard(partial(switch_store.active, sessions), cache_seconds=0))
    mock_backend.world.reset()
    try:
        async with sandbox.http() as http:
            registry = ToolRegistry()
            registry.register(sandbox_tools(sandbox.client(http)))
            vault = DelegationVault(FakeStore(), vault_key(load_signing_key(PEM)))
            hand = HandOverOnly(vault)
            card = await card_for(sessions, registry, hand)
            await confirmations.confirm(
                sessions,
                registry,
                sandbox.ADA,
                card.card_id,
                NO_WAIT,
                orchestrator=hand,  # type: ignore[arg-type]
            )
            switch = await switch_store.turn_on(
                sessions,
                Scope.WRITES,
                "",
                reason="stop everything",
                actor=auditing.Actor("cli", "t"),
            )

            with pytest.raises(PlatformError) as caught:
                await card_for(sessions, registry, hand)
            steps = CardWriteSteps(db=sessions, registry=registry, vault=vault)
            outcome = await write_flow(_Wakeable(), steps, card.card_id)

            assert caught.value.code == "WRITES_PAUSED"
            assert outcome == "failed"
            after = await confirmations.get(sessions, registry, sandbox.ADA, card.card_id)
            assert after.execution and after.execution.error_code == "WRITES_PAUSED"
            assert mock_backend.world.write_requests == 0  # nothing left for the product
            assert switch.scope is Scope.WRITES
    finally:
        kill_switches.install(previous)


async def test_a_change_reaches_running_processes_through_valkey() -> None:
    """Every API server and worker listens; a change drops their cached snapshot at once."""
    import asyncio
    import os

    from redis.asyncio import Redis

    from cosmicforge_ai.security.kill_switches import Scope, Switch, Switchboard, signals

    url = os.environ.get("TEST_VALKEY_URL")
    if not url:
        pytest.skip("needs TEST_VALKEY_URL")
    on: list[Switch] = []

    async def load() -> list[Switch]:
        return list(on)

    board = Switchboard(load, cache_seconds=3600)  # without a signal it would wait an hour
    await board.refresh()
    valkey = Redis.from_url(url, decode_responses=True)
    listener = asyncio.create_task(signals.listen(valkey, board))
    try:
        await asyncio.sleep(0.5)  # subscribed
        on.append(Switch("s1", Scope.WRITES, "", "test", "cli:t", datetime.now(UTC)))
        await signals.publish(valkey)
        for _ in range(50):
            await board.refresh()
            if board.is_on(Scope.WRITES):
                break
            await asyncio.sleep(0.05)
        assert board.is_on(Scope.WRITES)
    finally:
        listener.cancel()
        await valkey.aclose()


async def test_role_change_mfa_reset_re_enable_and_password_change(
    api: TestClient, sessions: Db
) -> None:
    ada = await sign_in(api, sessions, await make_staff(sessions, "ada@hq.test"))
    bayo = await sign_in(api, sessions, await make_staff(sessions, "bayo@hq.test"))
    ope = await sign_in(api, sessions, await make_staff(sessions, "ope@hq.test", "operator"))

    def approved(path: str, body: dict) -> dict:
        request = api.post(path, headers=ada.auth, json=body)
        assert request.status_code == 202, request.text
        decision = api.post(
            f"/v1/admin/approvals/{request.json()['id']}/approve",
            headers=bayo.auth,
            json={"note": "agreed"},
        )
        assert decision.status_code == 200, decision.text
        return decision.json()

    # A role change takes effect at the next sign-in: current sessions end.
    approved(f"/v1/admin/staff/{ope.id}/role", {"role": "viewer", "reason": "moved team"})
    assert code_of(api.get("/v1/admin/auth/session", headers=ope.auth)) == "SESSION_INVALID"
    ope = await sign_in(api, sessions, ope)
    assert api.get("/v1/admin/auth/session", headers=ope.auth).json()["role"] == "viewer"

    # An MFA reset ends sessions and needs a fresh setup; the old authenticator stops working.
    token = approved(f"/v1/admin/staff/{ope.id}/reset-mfa", {"reason": "lost phone"})["shown_once"][
        "setup_token"
    ]
    assert code_of(api.get("/v1/admin/auth/session", headers=ope.auth)) == "SESSION_INVALID"
    new_secret = api.post(
        "/v1/admin/auth/setup", json={"setup_token": token, "password": PASSWORD}
    ).json()["authenticator_secret"]
    api.post(
        "/v1/admin/auth/setup/confirm",
        json={"setup_token": token, "code": pyotp.TOTP(new_secret).now()},
    )
    ope = await sign_in(api, sessions, Person(ope.id, ope.email, new_secret))

    # Disable is immediate (R2); re-enabling needs a second person (R3).
    api.post(f"/v1/admin/staff/{ope.id}/disable", headers=ada.auth, json={"reason": "leaving"})
    approved(f"/v1/admin/staff/{ope.id}/enable", {"reason": "came back"})
    ope = await sign_in(api, sessions, ope)

    # A password change keeps this session and ends the others.
    other = await sign_in(api, sessions, Person(ope.id, ope.email, ope.secret))
    changed = api.post(
        "/v1/admin/auth/password",
        headers=ope.auth,
        json={
            "current_password": PASSWORD,
            "new_password": "another long passphrase",
        },
    )
    assert changed.status_code == 204
    assert api.get("/v1/admin/auth/session", headers=ope.auth).status_code == 200
    assert code_of(api.get("/v1/admin/auth/session", headers=other.auth)) == "SESSION_INVALID"
    events = api.get(
        "/v1/admin/audit?justification=review staff changes&action=staff.", headers=ada.auth
    ).json()
    assert {
        "staff.role_changed",
        "staff.mfa_reset",
        "staff.disabled",
        "staff.enabled",
        "staff.password_changed",
    } <= {e["action"] for e in events}
