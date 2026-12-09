"""Errors shared across the platform and the API error format.

Every error response has the same shape::

    {"detail": {"code": "CARD_EXPIRED", "message": "...", "data": {...}}}

``message`` is safe to show to the user. ``data`` is optional extra context, for
example the replacement card when a price changed.
"""

from typing import Any

from pydantic import BaseModel


class ErrorDetail(BaseModel):
    code: str
    message: str
    data: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    detail: ErrorDetail


class PlatformError(Exception):
    """A request the platform itself refuses (not an error reported by a product)."""

    def __init__(
        self, code: str, message: str, *, status: int, data: dict[str, Any] | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.status = status
        self.data = data

    def detail(self) -> ErrorDetail:
        return ErrorDetail(code=self.code, message=self.message, data=self.data)
