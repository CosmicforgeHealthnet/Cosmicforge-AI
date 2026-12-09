"""Base HTTP client for product APIs: auth, timeouts, read retries, error mapping.

Reads are retried up to three times with exponential backoff. Writes are never
retried: a write whose outcome is unknown raises ``ProductError`` with
``outcome_unknown=True`` so orchestration can reconcile it with the product.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from cosmicforge_ai.observability.logging import request_id_var
from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError

logger = logging.getLogger(__name__)

READ_TIMEOUT_SECONDS = 10.0
WRITE_TIMEOUT_SECONDS = 20.0
READ_RETRIES = 3
BACKOFF_SECONDS = 0.25

_RETRYABLE_READ_CODES = {ErrorCode.TIMEOUT, ErrorCode.UNAVAILABLE, ErrorCode.RATE_LIMITED}

_STATUS_CODES: dict[int, ErrorCode] = {
    400: ErrorCode.VALIDATION_FAILED,
    401: ErrorCode.UNAUTHORIZED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    409: ErrorCode.CONFLICT,
    422: ErrorCode.VALIDATION_FAILED,
    429: ErrorCode.RATE_LIMITED,
    502: ErrorCode.UNAVAILABLE,
    503: ErrorCode.UNAVAILABLE,
    504: ErrorCode.TIMEOUT,
}


@dataclass(frozen=True)
class ErrorDetails:
    code: ErrorCode | None
    message: str | None
    request_id: str | None


class ResponseFormat(Protocol):
    """How one product wraps successful results and errors in its responses."""

    def data(self, body: Any) -> Any: ...

    def error(self, body: Any) -> ErrorDetails: ...


class ProductClient:
    """Calls one service of one product, always on behalf of a single user."""

    def __init__(
        self,
        *,
        product: str,
        base_url: str,
        http: httpx.AsyncClient,
        response_format: ResponseFormat,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.product = product
        self.base_url = base_url.rstrip("/")
        self._http = http
        self._format = response_format
        self._sleep = sleep

    async def get(
        self, path: str, *, token: str, params: Mapping[str, str | int] | None = None
    ) -> Any:
        """Read. Retried on timeouts, rate limits and unavailability."""
        return await self._read("GET", path, token=token, params=params)

    async def post_read(self, path: str, *, token: str, json: Any) -> Any:
        """A POST that changes nothing (for example a price estimate). Retried like a read."""
        return await self._read("POST", path, token=token, json=json)

    async def post(
        self, path: str, *, token: str, json: Any, idempotency_key: str | None = None
    ) -> Any:
        """Write. Never retried."""
        return await self._send(
            "POST", path, token=token, json=json, idempotency_key=idempotency_key, write=True
        )

    async def put(
        self, path: str, *, token: str, json: Any, idempotency_key: str | None = None
    ) -> Any:
        """Write. Never retried."""
        return await self._send(
            "PUT", path, token=token, json=json, idempotency_key=idempotency_key, write=True
        )

    async def _read(
        self,
        method: str,
        path: str,
        *,
        token: str,
        params: Mapping[str, str | int] | None = None,
        json: Any = None,
    ) -> Any:
        attempt = 0
        while True:
            try:
                return await self._send(
                    method, path, token=token, params=params, json=json, write=False
                )
            except ProductError as exc:
                if not exc.retryable or attempt >= READ_RETRIES:
                    raise
                await self._sleep(BACKOFF_SECONDS * 2**attempt)
                attempt += 1

    async def _send(
        self,
        method: str,
        path: str,
        *,
        token: str,
        params: Mapping[str, str | int] | None = None,
        json: Any = None,
        idempotency_key: str | None = None,
        write: bool,
    ) -> Any:
        is_write = write
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if request_id := request_id_var.get():
            headers["X-Request-ID"] = request_id
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        started = time.perf_counter()
        try:
            response = await self._http.request(
                method,
                self.base_url + path,
                params=params,
                json=json,
                headers=headers,
                timeout=WRITE_TIMEOUT_SECONDS if is_write else READ_TIMEOUT_SECONDS,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            # The request never reached the product, so nothing happened there.
            raise self._error(ErrorCode.UNAVAILABLE, "The service could not be reached.") from exc
        except httpx.TimeoutException as exc:
            raise self._error(
                ErrorCode.TIMEOUT, "The service did not answer in time.", outcome_unknown=is_write
            ) from exc
        except httpx.TransportError as exc:
            raise self._error(
                ErrorCode.UNAVAILABLE,
                "The connection to the service failed.",
                outcome_unknown=is_write,
            ) from exc
        finally:
            duration_ms = (time.perf_counter() - started) * 1000
            logger.info("%s %s %s %.1fms", self.product, method, path, duration_ms)

        body = _json_or_none(response)
        if response.is_success:
            return self._format.data(body)
        raise self._http_error(response.status_code, body, is_write=is_write)

    def _http_error(self, status: int, body: Any, *, is_write: bool) -> ProductError:
        details = self._format.error(body) if body is not None else ErrorDetails(None, None, None)
        code = details.code or _STATUS_CODES.get(status, ErrorCode.INTERNAL)
        # A 500/502/504 on a write may come after the product already applied it.
        # A 503 is the product explicitly refusing, so nothing was applied.
        unknown = is_write and status >= 500 and status != 503
        return self._error(
            code,
            details.message or "The service returned an error.",
            status=status,
            request_id=details.request_id,
            outcome_unknown=unknown,
        )

    def _error(
        self,
        code: ErrorCode,
        message: str,
        *,
        status: int | None = None,
        request_id: str | None = None,
        outcome_unknown: bool = False,
    ) -> ProductError:
        return ProductError(
            code,
            product=self.product,
            message=message,
            status=status,
            request_id=request_id,
            retryable=code in _RETRYABLE_READ_CODES and not outcome_unknown,
            outcome_unknown=outcome_unknown,
        )


def _json_or_none(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None
