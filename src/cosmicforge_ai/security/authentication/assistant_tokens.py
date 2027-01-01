"""Assistant tokens: what a product's app sends to the assistant API.

A short JWT signed by CosmicForge (Ed25519), bound to one product and one user::

    {"iss": "cosmicforge-ai", "aud": "cosmicforge-assistant", "sub": "<account id>",
     "product": "karryam", "role": "customer", "tenant": "cosmicforge",
     "iat": ..., "exp": iat + 300, "jti": "<random>"}

The user's own product token is NOT in it (a JWT is readable by whoever holds it). It
is kept server-side in Valkey under the ``jti`` for the token's lifetime, so the
assistant can still call the product as that user. Deleting that entry revokes the
assistant token at once. The lifetime is cut short when the product token expires
sooner, so the assistant never holds a token the product would refuse.
"""

import hashlib
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
)

from cosmicforge_ai.security.authentication import (
    AuthenticationError,
    AuthFailure,
    ProductPrincipal,
)

logger = logging.getLogger(__name__)

ISSUER = "cosmicforge-ai"
AUDIENCE = "cosmicforge-assistant"
ALGORITHM = "EdDSA"
STORE_PREFIX = "auth:assistant"
REVOKED_PREFIX = "auth:revoked-user"
MIN_LIFETIME_SECONDS = 10

# Anything with async ``set(key, value, ex=)``, ``get(key)`` and ``delete(key)``.
TokenStore = Any


@dataclass(frozen=True)
class IssuedToken:
    access_token: str
    expires_in: int
    expires_at: int
    product: str


def load_signing_key(pem: str) -> Ed25519PrivateKey:
    # .env files often hold a PEM on one line with literal "\n".
    key = load_pem_private_key(pem.replace("\\n", "\n").encode(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("The assistant token signing key must be an Ed25519 private key.")
    return key


class AssistantTokens:
    def __init__(
        self,
        signing_key: Ed25519PrivateKey,
        store: TokenStore,
        *,
        ttl_seconds: int = 300,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._private = signing_key
        self._public = signing_key.public_key()
        raw = self._public.public_bytes(Encoding.Raw, PublicFormat.Raw)
        self._kid = hashlib.sha256(raw).hexdigest()[:16]
        self._store = store
        self._ttl = ttl_seconds
        self._clock = clock

    async def issue(self, principal: ProductPrincipal) -> IssuedToken:
        now = int(self._clock())
        lifetime = self._ttl
        product_expiry = _expiry(principal.access_token)
        if product_expiry is not None:
            lifetime = min(lifetime, product_expiry - now)
        lifetime = max(lifetime, MIN_LIFETIME_SECONDS)
        jti = secrets.token_urlsafe(18)
        record = {
            "product": principal.product,
            "account_id": principal.account_id,
            "role": principal.role,
            "tenant": principal.tenant,
            "profile_complete": principal.profile_complete,
            "access_token": principal.access_token,
        }
        try:
            await self._store.set(_key(jti), json.dumps(record), ex=lifetime)
        except Exception as exc:
            logger.error("assistant token store unavailable: %s", type(exc).__name__)
            raise AuthenticationError(AuthFailure.AUTH_UNAVAILABLE) from exc
        token = jwt.encode(
            {
                "iss": ISSUER,
                "aud": AUDIENCE,
                "sub": principal.account_id,
                "product": principal.product,
                "role": principal.role,
                "tenant": principal.tenant,
                "iat": now,
                "exp": now + lifetime,
                "jti": jti,
            },
            self._private,
            algorithm=ALGORITHM,
            headers={"kid": self._kid},
        )
        return IssuedToken(token, lifetime, now + lifetime, principal.product)

    async def verify(self, token: str) -> ProductPrincipal:
        claims = self._decode(token, verify_exp=True)
        try:
            raw = await self._store.get(_key(claims["jti"]))
        except Exception as exc:  # fail closed
            logger.error("assistant token store unavailable: %s", type(exc).__name__)
            raise AuthenticationError(AuthFailure.AUTH_UNAVAILABLE) from exc
        if raw is None:  # expired or revoked
            raise AuthenticationError(AuthFailure.INVALID_TOKEN)
        record = json.loads(raw)
        if record["product"] != claims["product"] or record["account_id"] != claims["sub"]:
            raise AuthenticationError(AuthFailure.INVALID_TOKEN)
        try:
            revoked_at = await self._store.get(_user_key(claims["product"], claims["sub"]))
        except Exception as exc:  # fail closed
            logger.error("assistant token store unavailable: %s", type(exc).__name__)
            raise AuthenticationError(AuthFailure.AUTH_UNAVAILABLE) from exc
        if revoked_at is not None and int(claims["iat"]) <= int(revoked_at):
            raise AuthenticationError(AuthFailure.INVALID_TOKEN)  # the user was signed out
        return ProductPrincipal(
            product=record["product"],
            account_id=record["account_id"],
            role=record["role"],
            access_token=record["access_token"],
            profile_complete=record["profile_complete"],
            tenant=record["tenant"],
        )

    async def revoke(self, token: str) -> None:
        """Ends this assistant token now (the app's sign-out). Expired tokens are accepted
        so signing out never fails."""
        claims = self._decode(token, verify_exp=False)
        try:
            await self._store.delete(_key(claims["jti"]))
        except Exception as exc:
            logger.error("assistant token store unavailable: %s", type(exc).__name__)
            raise AuthenticationError(AuthFailure.AUTH_UNAVAILABLE) from exc

    async def revoke_user(self, product: str, account_id: str) -> None:
        """Ends every assistant token of this user now (the product reported a sign-out
        everywhere, a password change or a blocked account). Tokens issued from the next
        second on work again: the product decides whether the user may sign in."""
        now = int(self._clock())
        try:
            # Tokens live at most ``ttl`` seconds, so the marker can expire after that.
            await self._store.set(_user_key(product, account_id), str(now), ex=self._ttl + 60)
        except Exception as exc:
            logger.error("assistant token store unavailable: %s", type(exc).__name__)
            raise AuthenticationError(AuthFailure.AUTH_UNAVAILABLE) from exc
        logger.info("assistant tokens revoked: product=%s account=%s", product, account_id)

    def _decode(self, token: str, *, verify_exp: bool) -> dict[str, Any]:
        try:
            claims = jwt.decode(
                token,
                self._public,
                algorithms=[ALGORITHM],
                audience=AUDIENCE,
                issuer=ISSUER,
                # Expiry is checked below against this class's clock, the same clock
                # that set it.
                options={
                    "require": ["iss", "aud", "sub", "iat", "exp", "jti", "product", "role"],
                    "verify_exp": False,
                },
            )
        except jwt.PyJWTError:
            raise AuthenticationError(AuthFailure.INVALID_TOKEN) from None
        if verify_exp and claims["exp"] <= self._clock():
            raise AuthenticationError(AuthFailure.INVALID_TOKEN)
        return claims


def looks_like_assistant_token(token: str) -> bool:
    """True when the token was made by CosmicForge (its issuer claim), without trusting it.
    Used only to choose how to check a token, never to accept one."""
    try:
        return jwt.decode(token, options={"verify_signature": False}).get("iss") == ISSUER
    except jwt.PyJWTError:
        return False


def _key(jti: str) -> str:
    return f"{STORE_PREFIX}:{jti}"


def _user_key(product: str, account_id: str) -> str:
    return f"{REVOKED_PREFIX}:{product}:{account_id}"


def _expiry(product_token: str) -> int | None:
    """When the product's own token expires, if it is a JWT that says so. Read without
    checking the signature: only used to shorten our lifetime, never to trust it."""
    try:
        exp = jwt.decode(product_token, options={"verify_signature": False}).get("exp")
    except jwt.PyJWTError:
        return None
    return int(exp) if isinstance(exp, int | float) else None
