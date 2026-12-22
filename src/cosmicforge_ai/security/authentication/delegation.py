"""The delegation vault: a user's product login, handed from the API to the worker.

A confirmed write runs in the worker, which must call the product **as the user**
(principle 2). The API puts the user's login here when they confirm, keyed by the card;
the worker reads it to send, verify and reconcile. It is:

- **encrypted** (AES-256-GCM, key derived from ASSISTANT_TOKEN_SIGNING_KEY, so the API
  and every worker share it without another secret),
- **short-lived** (never longer than the login itself, at most one hour),
- **never in PostgreSQL**: workflows record only card ids.

When it has expired, steps that need the product wait until the user is back (any
request about that card refreshes it) or the product reports the outcome itself.
"""

import json
import logging
import os
import time
from collections.abc import Callable
from typing import Any

import jwt
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from cosmicforge_ai.security.authentication import ProductPrincipal

logger = logging.getLogger(__name__)

PREFIX = "auth:delegation"
MAX_SECONDS = 3_600
MIN_SECONDS = 30

# Anything with async ``set(key, value, ex=)``, ``get(key)`` and ``delete(key)``.
Store = Any


def vault_key(signing_key: Ed25519PrivateKey) -> bytes:
    raw = signing_key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"cosmicforge delegation vault v1"
    ).derive(raw)


class DelegationVault:
    def __init__(self, store: Store, key: bytes, *, clock: Callable[[], float] = time.time) -> None:
        self._store = store
        self._aead = AESGCM(key)
        self._clock = clock

    async def put(self, card_id: str, principal: ProductPrincipal) -> None:
        lifetime = MAX_SECONDS
        expiry = _login_expiry(principal.access_token)
        if expiry is not None:
            lifetime = min(lifetime, expiry - int(self._clock()))
        lifetime = max(lifetime, MIN_SECONDS)
        plain = json.dumps(
            {
                "product": principal.product,
                "account_id": principal.account_id,
                "role": principal.role,
                "tenant": principal.tenant,
                "profile_complete": principal.profile_complete,
                "access_token": principal.access_token,
            }
        ).encode()
        nonce = os.urandom(12)
        sealed = nonce + self._aead.encrypt(nonce, plain, card_id.encode())
        await self._store.set(_key(card_id), sealed.hex(), ex=lifetime)

    async def get(self, card_id: str) -> ProductPrincipal | None:
        """The user's login for this card, or None when it expired or can't be read."""
        try:
            sealed = await self._store.get(_key(card_id))
        except Exception as exc:
            logger.warning("delegation vault unavailable: %s", type(exc).__name__)
            return None
        if sealed is None:
            return None
        try:
            raw = bytes.fromhex(sealed)
            data = json.loads(self._aead.decrypt(raw[:12], raw[12:], card_id.encode()))
        except Exception:
            # Wrong key (for example a worker with another signing key) or tampering.
            logger.error("delegation vault entry unreadable: card=%s", card_id)
            return None
        return ProductPrincipal(
            product=data["product"],
            account_id=data["account_id"],
            role=data["role"],
            access_token=data["access_token"],
            profile_complete=data["profile_complete"],
            tenant=data["tenant"],
        )

    async def delete(self, card_id: str) -> None:
        await self._store.delete(_key(card_id))


def _key(card_id: str) -> str:
    return f"{PREFIX}:{card_id}"


def _login_expiry(token: str) -> int | None:
    """When the product login expires, if it is a JWT that says so (read unverified:
    only used to keep our copy no longer than the login itself)."""
    try:
        exp = jwt.decode(token, options={"verify_signature": False}).get("exp")
    except jwt.PyJWTError:
        return None
    return int(exp) if isinstance(exp, int | float) else None
