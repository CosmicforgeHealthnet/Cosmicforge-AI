"""Service assertions: how a product's backend proves which product it is.

The backend signs a short JWT with its own Ed25519 private key (``alg: EdDSA``)::

    header  {"alg": "EdDSA", "kid": "<key id registered with CosmicForge>"}
    claims  {"iss": "<product id>", "aud": "cosmicforge-ai",
             "iat": now, "exp": now + 60 at most, "jti": "<unique id>"}

CosmicForge checks the signature with the registered public key for (iss, kid), the
audience and times, and refuses any ``jti`` it has already seen (replay). If the
replay store cannot be reached the assertion is refused (fail closed).
"""

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from cosmicforge_ai.security.authentication import AuthenticationError, AuthFailure

logger = logging.getLogger(__name__)

AUDIENCE = "cosmicforge-ai"
ALGORITHM = "EdDSA"
LEEWAY_SECONDS = 5
REPLAY_PREFIX = "auth:assertion"

# (product id, kid) -> the active public key, or None.
KeyLookup = Callable[[str, str], Awaitable[Ed25519PublicKey | None]]
# Anything with async ``set(key, value, ex=, nx=)``: Valkey in production, a fake in tests.
ReplayStore = Any


class ServiceAssertions:
    def __init__(
        self,
        keys: KeyLookup,
        replay: ReplayStore,
        *,
        max_age_seconds: int = 60,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._keys = keys
        self._replay = replay
        self._max_age = max_age_seconds
        self._clock = clock

    async def verify(self, assertion: str) -> str:
        """The product id the assertion proves, or ``INVALID_PRODUCT_CREDENTIAL``."""
        try:
            header = jwt.get_unverified_header(assertion)
            unverified = jwt.decode(assertion, options={"verify_signature": False})
        except jwt.PyJWTError:
            raise _invalid("malformed") from None
        kid, product = header.get("kid"), unverified.get("iss")
        if header.get("alg") != ALGORITHM or not isinstance(kid, str):
            raise _invalid("algorithm or kid")
        if not isinstance(product, str):
            raise _invalid("issuer")

        try:
            key = await self._keys(product, kid)
        except Exception as exc:
            logger.error("product keys unavailable: %s", type(exc).__name__)
            raise AuthenticationError(AuthFailure.AUTH_UNAVAILABLE) from exc
        if key is None:
            raise _invalid("unknown or revoked key", product, kid)

        try:
            claims = jwt.decode(
                assertion,
                key,
                algorithms=[ALGORITHM],
                audience=AUDIENCE,
                issuer=product,
                leeway=LEEWAY_SECONDS,
                options={"require": ["iss", "aud", "iat", "exp", "jti"]},
            )
        except jwt.PyJWTError as exc:
            raise _invalid(type(exc).__name__, product, kid) from None

        iat, exp, jti = claims["iat"], claims["exp"], claims["jti"]
        if not isinstance(jti, str) or not 8 <= len(jti) <= 128:
            raise _invalid("jti", product, kid)
        if exp - iat > self._max_age:
            raise _invalid("lifetime over the limit", product, kid)
        if iat > self._clock() + LEEWAY_SECONDS:
            raise _invalid("issued in the future", product, kid)

        try:
            first_use = await self._replay.set(
                f"{REPLAY_PREFIX}:{product}:{jti}",
                "1",
                ex=self._max_age + 2 * LEEWAY_SECONDS,
                nx=True,
            )
        except Exception as exc:  # fail closed
            logger.error("assertion replay store unavailable: %s", type(exc).__name__)
            raise AuthenticationError(AuthFailure.AUTH_UNAVAILABLE) from exc
        if not first_use:
            raise _invalid("replayed", product, kid)
        return product


def _invalid(why: str, product: str | None = None, kid: str | None = None) -> AuthenticationError:
    logger.warning("service assertion refused: product=%s kid=%s reason=%s", product, kid, why)
    return AuthenticationError(AuthFailure.INVALID_PRODUCT_CREDENTIAL)
