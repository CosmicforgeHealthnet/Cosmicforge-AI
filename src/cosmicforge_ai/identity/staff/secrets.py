"""Cryptography for staff sign-in: password hashes, the encrypted authenticator secret,
one-time codes and tokens. Keys are derived from ASSISTANT_TOKEN_SIGNING_KEY with
HKDF, each for one purpose, so no other secret has to be managed."""

import hashlib
import hmac
import os
import secrets
import time

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from pyotp.totp import TOTP

ISSUER = "CosmicForge AI Admin"
STEP_SECONDS = 30
MIN_PASSWORD_LENGTH = 12
RECOVERY_CODES = 10

_hasher = PasswordHasher()  # Argon2id with the library's current recommended parameters
# Verified against when an email doesn't exist, so timing doesn't reveal accounts.
_DUMMY_HASH = _hasher.hash("not-a-real-password-" + secrets.token_hex(8))


def _derive(signing_key: Ed25519PrivateKey, purpose: bytes) -> bytes:
    raw = signing_key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=purpose).derive(raw)


class StaffKeys:
    def __init__(self, signing_key: Ed25519PrivateKey) -> None:
        self._aead = AESGCM(_derive(signing_key, b"cosmicforge staff mfa v1"))
        self._mac_key = _derive(signing_key, b"cosmicforge staff tokens v1")

    # ─── the authenticator secret, encrypted and bound to its owner ──────────────

    def seal_secret(self, staff_id: str, secret: str) -> str:
        nonce = os.urandom(12)
        return (nonce + self._aead.encrypt(nonce, secret.encode(), staff_id.encode())).hex()

    def open_secret(self, staff_id: str, sealed: str) -> str:
        raw = bytes.fromhex(sealed)
        return self._aead.decrypt(raw[:12], raw[12:], staff_id.encode()).decode()

    # ─── tokens and codes: only a keyed hash is ever stored ──────────────────────

    def token_hash(self, value: str) -> str:
        return hmac.new(self._mac_key, value.encode(), hashlib.sha256).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def new_recovery_codes() -> list[str]:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return [
        "-".join("".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(2))
        for _ in range(RECOVERY_CODES)
    ]


def normalise_code(code: str) -> str:
    return code.strip().lower().replace(" ", "")


# ─── passwords ────────────────────────────────────────────────────────────────


def check_password_strength(password: str, email: str) -> str | None:
    """A reason the password is refused, or None."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Use at least {MIN_PASSWORD_LENGTH} characters."
    name = email.split("@")[0].lower()
    if len(name) >= 4 and name in password.lower():
        return "Don't include your email name in the password."
    if len(set(password)) < 6:
        return "Use a less repetitive password."
    return None


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


# ─── authenticator codes (TOTP, RFC 6238) ─────────────────────────────────────


def new_totp_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, email: str) -> str:
    return TOTP(secret).provisioning_uri(name=email, issuer_name=ISSUER)


def matching_step(secret: str, code: str, now: float | None = None) -> int | None:
    """The 30-second step this code belongs to (current, previous or next), or None."""
    code = normalise_code(code)
    if not (code.isdigit() and len(code) == 6):
        return None
    totp = TOTP(secret)
    current = int((now if now is not None else time.time()) // STEP_SECONDS)
    for step in (current, current - 1, current + 1):
        if hmac.compare_digest(totp.at(step * STEP_SECONDS), code):
            return step
    return None
