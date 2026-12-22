"""HQ risk classes: roles, fresh MFA, justification, and who needs a second person."""

from datetime import UTC, datetime, timedelta

import pytest

from cosmicforge_ai.identity.staff import secrets as crypto
from cosmicforge_ai.security.authentication.staff import StaffPrincipal
from cosmicforge_ai.security.authorization import hq
from cosmicforge_ai.shared.errors import PlatformError


def staff(role: str, mfa_age: timedelta = timedelta(seconds=10)) -> StaffPrincipal:
    return StaffPrincipal("s1", "a@x.test", "A", role, "sess", datetime.now(UTC) - mfa_age)


def refused(principal: StaffPrincipal, action: str, **kwargs: str) -> str | None:
    try:
        hq.check(principal, action, **kwargs)
    except PlatformError as exc:
        return exc.code
    return None


def test_roles() -> None:
    assert refused(staff("viewer"), "kill_switch.view") is None
    assert refused(staff("viewer"), "kill_switch.on") == "FORBIDDEN"
    assert refused(staff("operator"), "kill_switch.on") is None
    assert refused(staff("operator"), "staff.invite") == "FORBIDDEN"
    assert refused(staff("security_admin"), "staff.invite") is None
    assert refused(staff("owner"), "staff.reset_mfa") is None


def test_r2_and_above_need_mfa_within_300_seconds() -> None:
    stale = timedelta(seconds=301)

    assert refused(staff("operator", stale), "kill_switch.on") == "MFA_STEP_UP_REQUIRED"
    assert refused(staff("operator", stale), "kill_switch.off") == "MFA_STEP_UP_REQUIRED"
    assert refused(staff("operator", stale), "kill_switch.view") is None  # R0 doesn't


def test_r1_needs_a_justification() -> None:
    assert refused(staff("viewer"), "audit.read") == "JUSTIFICATION_REQUIRED"
    assert refused(staff("viewer"), "audit.read", justification="short") == (
        "JUSTIFICATION_REQUIRED"
    )
    assert refused(staff("viewer"), "audit.read", justification="incident 42 review") is None


def test_stopping_is_one_person_resuming_and_granting_need_two() -> None:
    assert not hq.needs_second_person("kill_switch.on")
    assert not hq.needs_second_person("staff.disable")
    for action in (
        "kill_switch.off",
        "staff.invite",
        "staff.role",
        "staff.enable",
        "staff.reset_mfa",
    ):
        assert hq.needs_second_person(action)


# ─── staff secrets ────────────────────────────────────────────────────────────


def test_password_rules_and_hashing() -> None:
    assert crypto.check_password_strength("short", "ada@x.test")
    assert crypto.check_password_strength("adaeze-is-the-best", "adaeze@x.test")  # has name
    assert crypto.check_password_strength("bob-is-the-best-1", "b@x.test") is None  # 1 letter
    assert crypto.check_password_strength("aaaaaaaaaaaaaaaa", "b@x.test")  # repetitive
    assert crypto.check_password_strength("correct horse battery", "b@x.test") is None
    stored = crypto.hash_password("correct horse battery")
    assert stored.startswith("$argon2id$")
    assert crypto.verify_password(stored, "correct horse battery")
    assert not crypto.verify_password(stored, "wrong")
    assert not crypto.verify_password(None, "anything")


def test_authenticator_codes_match_only_their_window() -> None:
    import pyotp

    secret = crypto.new_totp_secret()
    now = 1_800_000_000.0
    code = pyotp.TOTP(secret).at(now)

    assert crypto.matching_step(secret, code, now) == int(now // 30)
    assert crypto.matching_step(secret, code, now + 30) == int(now // 30)  # one step late: ok
    assert crypto.matching_step(secret, code, now + 120) is None  # too late
    assert crypto.matching_step(secret, "12345", now) is None
    assert crypto.matching_step(secret, "abcdef", now) is None


def test_the_secret_is_bound_to_its_owner() -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    keys = crypto.StaffKeys(Ed25519PrivateKey.generate())
    sealed = keys.seal_secret("staff-1", "SECRET")

    assert keys.open_secret("staff-1", sealed) == "SECRET"
    with pytest.raises(Exception):  # noqa: B017 - any decryption failure
        keys.open_secret("staff-2", sealed)
    assert "SECRET" not in sealed
