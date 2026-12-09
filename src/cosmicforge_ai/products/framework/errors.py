"""Shared error codes for every product adapter (PDR section 10, "Errors")."""

from enum import StrEnum


class ErrorCode(StrEnum):
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    CONFLICT = "CONFLICT"
    RATE_LIMITED = "RATE_LIMITED"
    QUOTE_EXPIRED = "QUOTE_EXPIRED"
    PRICE_CHANGED = "PRICE_CHANGED"
    INSUFFICIENT_FUNDS = "INSUFFICIENT_FUNDS"
    UNAVAILABLE = "UNAVAILABLE"
    TIMEOUT = "TIMEOUT"
    INTERNAL = "INTERNAL"


class ProductError(Exception):
    """A product API call that did not succeed.

    ``outcome_unknown`` is True when a write may have been applied even though no
    success response arrived (for example a timeout after the request was sent).
    Such writes must be reconciled with the product before anything is retried.
    """

    def __init__(
        self,
        code: ErrorCode,
        *,
        product: str,
        message: str,
        status: int | None = None,
        request_id: str | None = None,
        retryable: bool = False,
        outcome_unknown: bool = False,
    ) -> None:
        super().__init__(f"{product}: {code}")
        self.code = code
        self.product = product
        self.message = message
        self.status = status
        self.request_id = request_id
        self.retryable = retryable
        self.outcome_unknown = outcome_unknown
