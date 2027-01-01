"""Central authentication for the assistant API: one place that knows which product
and which user every request comes from.

    product backend ──(service assertion + user's product token)──► exchange()
                                                                   │ 1. which product: assertion
                                                                   │ 2. product switched on?
                                                                   │ 3. which user: the product says
                                                                   ▼ 4. role allowed?
    product app ◄──────────── 5-minute assistant token ────────────┘

    product app ──(Authorization: Bearer <assistant token>)──► principal()
                         product + user come from the token, never from a header

Legacy (development only by default): the user's own product token with an
``X-CF-Product`` header, checked with the product on every request.
"""

import logging
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from cosmicforge_ai.products import registry
from cosmicforge_ai.products.registry.config import ProductConfig, load_configs
from cosmicforge_ai.security import kill_switches
from cosmicforge_ai.security.authentication import (
    AuthenticationError,
    AuthFailure,
    ProductAuthenticator,
    ProductPrincipal,
    authenticate,
)
from cosmicforge_ai.security.authentication.assistant_tokens import (
    AssistantTokens,
    IssuedToken,
    load_signing_key,
    looks_like_assistant_token,
)
from cosmicforge_ai.security.authentication.service_tokens import ServiceAssertions
from cosmicforge_ai.security.kill_switches import ProductSwitch
from cosmicforge_ai.shared.config.settings import Settings
from cosmicforge_ai.shared.errors import PlatformError

logger = logging.getLogger(__name__)


class CentralAuth:
    def __init__(
        self,
        *,
        products: Mapping[str, ProductConfig],
        authenticators: Mapping[str, ProductAuthenticator],
        assertions: ServiceAssertions,
        tokens: AssistantTokens,
        switch: ProductSwitch,
        legacy_header: bool,
    ) -> None:
        self.products = products
        self._authenticators = authenticators
        self._assertions = assertions
        self._tokens = tokens
        self._switch = switch
        self.legacy_header = legacy_header

    async def exchange(self, product_assertion: str, user_token: str) -> IssuedToken:
        """A product's backend trades its signed assertion and its user's own login
        token for an assistant token bound to that product and user."""
        product = await self._assertions.verify(product_assertion)
        await self._switch.ensure_enabled(product)
        config = self.products[product]
        principal = await authenticate(product, user_token.strip(), self._authenticators)
        if principal.role not in config.roles:
            raise AuthenticationError(AuthFailure.ROLE_NOT_ALLOWED)
        principal = replace(principal, tenant=config.tenant)
        issued = await self._tokens.issue(principal)
        logger.info(
            "assistant token issued: product=%s account=%s expires_in=%d",
            product,
            principal.account_id,
            issued.expires_in,
        )
        return issued

    async def product(self, product_assertion: str) -> str:
        """The product a backend's signed assertion proves (single use, 60 s). For
        product-to-platform calls that act for no user, such as usage reports."""
        return await self._assertions.verify(product_assertion)

    async def principal(self, bearer: str | None, product_header: str | None) -> ProductPrincipal:
        """The verified caller of an assistant API request."""
        if not bearer:
            raise AuthenticationError(AuthFailure.MISSING_TOKEN)
        if self.legacy_header and product_header and not looks_like_assistant_token(bearer):
            await self._switch.ensure_enabled(product_header)
            principal = await authenticate(product_header, bearer, self._authenticators)
            config = self.products[principal.product]
            if principal.role not in config.roles:
                raise AuthenticationError(AuthFailure.ROLE_NOT_ALLOWED)
            principal = replace(principal, tenant=config.tenant)
        else:
            # The product comes from the signed token; any X-CF-Product header is ignored.
            principal = await self._tokens.verify(bearer)
        await self._switch.ensure_enabled(principal.product)
        return principal

    async def serving_state(self, product: str) -> str:
        """For ``GET /v1/status``: available, read_only, paused or unavailable. Raises
        ``UNKNOWN_PRODUCT`` for a product that isn't connected."""
        try:
            await self._switch.ensure_enabled(product)
        except PlatformError as exc:
            if exc.code == "UNKNOWN_PRODUCT":
                raise
            return "unavailable" if exc.code == "ASSISTANT_UNAVAILABLE" else "paused"
        return kill_switches.board().state(product)

    async def revoke_user(self, product: str, account_id: str) -> None:
        """End all of a user's assistant tokens (identity revocation events)."""
        await self._tokens.revoke_user(product, account_id)

    async def sign_out(self, bearer: str | None) -> None:
        if not bearer:
            raise AuthenticationError(AuthFailure.MISSING_TOKEN)
        await self._tokens.revoke(bearer)


def load_products(settings: Settings) -> dict[str, ProductConfig]:
    """Reviewed product configs. Development-only products exist only in development."""
    configs = load_configs(Path(settings.products_config_dir))
    return {
        product: config
        for product, config in configs.items()
        if settings.is_development or not config.development_only
    }


def signing_key(settings: Settings) -> Ed25519PrivateKey:
    if settings.assistant_token_signing_key:
        return load_signing_key(settings.assistant_token_signing_key.get_secret_value())
    if not settings.is_development:
        raise RuntimeError("ASSISTANT_TOKEN_SIGNING_KEY is required outside development and CI.")
    logger.warning(
        "no ASSISTANT_TOKEN_SIGNING_KEY: using a temporary key; "
        "assistant tokens stop working when the API restarts"
    )
    return Ed25519PrivateKey.generate()


def build_central_auth(
    settings: Settings,
    *,
    products: Mapping[str, ProductConfig],
    authenticators: Mapping[str, ProductAuthenticator],
    key: Ed25519PrivateKey,
    db: registry.Db,
    valkey: Any,
) -> CentralAuth:
    missing = sorted(set(products) - set(authenticators))
    if missing:
        raise RuntimeError(f"No user authenticator for configured products: {missing}")

    async def active_key(product: str, kid: str) -> Ed25519PublicKey | None:
        found = await registry.find_active_key(db, product, kid)
        return found.public_key if found else None

    async def state(product: str) -> registry.ProductState | None:
        return await registry.get_state(db, product)

    return CentralAuth(
        products=products,
        authenticators=authenticators,
        assertions=ServiceAssertions(
            active_key, valkey, max_age_seconds=settings.service_assertion_max_age_seconds
        ),
        tokens=AssistantTokens(key, valkey, ttl_seconds=settings.assistant_token_ttl_seconds),
        switch=ProductSwitch(state, products, cache_seconds=settings.kill_switch_cache_seconds),
        legacy_header=settings.legacy_header_auth_enabled,
    )
