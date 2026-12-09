"""Turns platform and product errors into the one API error format (``ErrorResponse``)."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from cosmicforge_ai.products.framework.errors import ErrorCode, ProductError
from cosmicforge_ai.shared.errors import ErrorDetail, ErrorResponse, PlatformError

PRODUCT_ERROR_STATUS = {
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.CONFLICT: 409,
    ErrorCode.QUOTE_EXPIRED: 409,
    ErrorCode.PRICE_CHANGED: 409,
    ErrorCode.INSUFFICIENT_FUNDS: 409,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.UNAVAILABLE: 503,
    ErrorCode.TIMEOUT: 504,
    ErrorCode.INTERNAL: 502,
}

# Documented on every tool and confirmation endpoint.
COMMON_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorResponse, "description": "Missing, invalid or expired login."},
    403: {"model": ErrorResponse, "description": "Not allowed, or over a spending limit."},
    404: {"model": ErrorResponse, "description": "Not found for this user."},
    409: {"model": ErrorResponse, "description": "Conflicts with the current state."},
    422: {
        "model": ErrorResponse,
        "description": "The request is invalid (`VALIDATION_FAILED`); "
        "`data.errors` lists each field.",
    },
    503: {"model": ErrorResponse, "description": "The product or tool is unavailable."},
}


def register(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Same shape as every other error. The submitted values are not echoed back.
        errors = [
            {"location": list(e.get("loc", ())), "message": e.get("msg", ""), "type": e.get("type")}
            for e in exc.errors()
        ]
        detail = ErrorDetail(
            code="VALIDATION_FAILED",
            message="Some of the details are missing or invalid.",
            data={"errors": errors},
        )
        body = ErrorResponse(detail=detail)
        return JSONResponse(status_code=422, content=body.model_dump(mode="json"))

    @app.exception_handler(PlatformError)
    async def platform_error(_: Request, exc: PlatformError) -> JSONResponse:
        body = ErrorResponse(detail=exc.detail())
        return JSONResponse(status_code=exc.status, content=body.model_dump(mode="json"))

    @app.exception_handler(ProductError)
    async def product_error(_: Request, exc: ProductError) -> JSONResponse:
        detail = ErrorDetail(
            code=exc.code.value,
            message=exc.message,
            data={"product": exc.product, "product_request_id": exc.request_id},
        )
        body = ErrorResponse(detail=detail)
        return JSONResponse(
            status_code=PRODUCT_ERROR_STATUS.get(exc.code, 502),
            content=body.model_dump(mode="json"),
        )
