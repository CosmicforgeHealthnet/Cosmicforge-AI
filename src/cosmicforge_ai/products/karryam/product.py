"""Roles, branding, scopes, limits — and how to reach Karryam's backend (the KarryGo services).

Every KarryGo service wraps responses the same way:
    success: {"success": true, "data": ...}
    error:   {"success": false, "error": {"code", "message", "request_id", "fields"}}
"""

from dataclasses import dataclass
from typing import Any

import httpx

from cosmicforge_ai.products.framework.client import ErrorDetails, ProductClient
from cosmicforge_ai.products.framework.errors import ErrorCode
from cosmicforge_ai.shared.config.settings import Settings

PRODUCT = "karryam"

_KARRYGO_CODES = {
    "bad_request": ErrorCode.VALIDATION_FAILED,
    "validation_failed": ErrorCode.VALIDATION_FAILED,
    "unauthorized": ErrorCode.UNAUTHORIZED,
    "forbidden": ErrorCode.FORBIDDEN,
    "not_found": ErrorCode.NOT_FOUND,
    "conflict": ErrorCode.CONFLICT,
    "rate_limited": ErrorCode.RATE_LIMITED,
    "service_unavailable": ErrorCode.UNAVAILABLE,
    "internal_error": ErrorCode.INTERNAL,
}


class KarryGoFormat:
    def data(self, body: Any) -> Any:
        return body.get("data") if isinstance(body, dict) else None

    def error(self, body: Any) -> ErrorDetails:
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, dict):
            return ErrorDetails(None, None, None)
        return ErrorDetails(
            code=_KARRYGO_CODES.get(str(error.get("code"))),
            message=error.get("message"),
            request_id=error.get("request_id"),
        )


@dataclass(frozen=True)
class KarryamServices:
    customer: ProductClient
    hauling: ProductClient
    wallet: ProductClient
    support: ProductClient


def create_services(settings: Settings, http: httpx.AsyncClient) -> KarryamServices:
    def client(base_url: str) -> ProductClient:
        return ProductClient(
            product=PRODUCT, base_url=base_url, http=http, response_format=KarryGoFormat()
        )

    return KarryamServices(
        customer=client(settings.karryam_customer_url),
        hauling=client(settings.karryam_hauling_url),
        wallet=client(settings.karryam_wallet_url),
        support=client(settings.karryam_support_url),
    )
