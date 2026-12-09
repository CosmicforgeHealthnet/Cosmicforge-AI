"""/v1/tools: the actions the assistant can take, one documented endpoint per tool.

- Read tools run straight away: ``POST /v1/tools/{name}``.
- Write tools never run straight away: ``POST /v1/tools/{name}/prepare`` returns a
  confirmation card, and the action happens only when the user confirms it at
  ``POST /v1/confirmations/{card_id}/confirm``.

No business logic here: routes check access and call the tool or the
confirmations module.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Body, Request, status
from pydantic import BaseModel

from cosmicforge_ai.gateway.api.dependencies import CurrentPrincipal
from cosmicforge_ai.gateway.api.errors import COMMON_ERRORS
from cosmicforge_ai.security.authentication import ProductPrincipal
from cosmicforge_ai.shared.errors import PlatformError
from cosmicforge_ai.tools import confirmations
from cosmicforge_ai.tools.registry import (
    AnyTool,
    ConfirmationLevel,
    ReadTool,
    ToolKind,
    ToolRegistry,
    ToolStatus,
    WriteTool,
)


class ToolInfo(BaseModel):
    name: str
    kind: ToolKind
    description: str
    confirmation_level: ConfirmationLevel
    moves_money: bool
    endpoint: str
    input_schema: dict[str, Any]


def build_router(registry: ToolRegistry) -> APIRouter:
    router = APIRouter(prefix="/v1/tools")

    @router.get(
        "",
        tags=["tools"],
        summary="List the tools this user can use",
        response_model=list[ToolInfo],
        responses={401: COMMON_ERRORS[401]},
    )
    async def list_tools(principal: CurrentPrincipal) -> list[ToolInfo]:
        """Only active tools of the user's own app, for the user's role."""
        return [_info(tool) for tool in registry.available_to(principal)]

    for tool in registry.all():
        if isinstance(tool, ReadTool):
            _add_read_route(router, registry, tool)
        else:
            _add_prepare_route(router, registry, tool)
    return router


def _add_read_route(router: APIRouter, registry: ToolRegistry, tool: ReadTool) -> None:
    definition = tool.definition
    # Each tool's own input model is used as the request body type, so Swagger
    # documents the exact fields. A runtime model as a type is fine for FastAPI.
    model = definition.input_model

    async def run_with_body(
        principal: CurrentPrincipal,
        args: Annotated[model, Body()],  # pyright: ignore[reportInvalidTypeForm]
    ) -> BaseModel:
        _ensure_allowed(registry, tool, principal)
        return await tool.handler(principal, args)

    async def run_without_body(principal: CurrentPrincipal) -> BaseModel:
        _ensure_allowed(registry, tool, principal)
        return await tool.handler(principal, model())

    router.add_api_route(
        f"/{definition.name}",
        run_with_body if model.model_fields else run_without_body,
        methods=["POST"],
        response_model=definition.output_model,
        tags=[_tag(definition.name)],
        summary=definition.description,
        description=_describe(tool),
        operation_id=definition.name.replace(".", "_"),
        responses=COMMON_ERRORS,
    )


def _add_prepare_route(router: APIRouter, registry: ToolRegistry, tool: WriteTool) -> None:
    definition = tool.definition
    model = definition.input_model

    async def prepare(
        request: Request,
        principal: CurrentPrincipal,
        args: Annotated[model, Body()],  # pyright: ignore[reportInvalidTypeForm]
    ) -> confirmations.ConfirmationCard:
        _ensure_allowed(registry, tool, principal)
        return await confirmations.create(
            request.app.state.session_factory,
            tool,
            principal,
            args,
            request.app.state.confirmation_policy,
        )

    router.add_api_route(
        f"/{definition.name}/prepare",
        prepare,
        methods=["POST"],
        status_code=status.HTTP_201_CREATED,
        response_model=confirmations.ConfirmationCard,
        tags=[_tag(definition.name)],
        summary=definition.description,
        description=_describe(tool),
        operation_id=f"{definition.name.replace('.', '_')}_prepare",
        responses=COMMON_ERRORS,
    )


def _ensure_allowed(registry: ToolRegistry, tool: AnyTool, principal: ProductPrincipal) -> None:
    if registry.allowed(tool, principal):
        return
    definition = tool.definition
    if definition.product != principal.product or principal.role not in definition.roles:
        raise PlatformError(
            "TOOL_NOT_ALLOWED", "This action is not available in your app.", status=403
        )
    raise PlatformError(
        "TOOL_UNAVAILABLE",
        "This action is switched off right now."
        if definition.status is not ToolStatus.DEPENDENCY_BLOCKED
        else "This action is not set up yet.",
        status=503,
    )


def _info(tool: AnyTool) -> ToolInfo:
    definition = tool.definition
    suffix = "/prepare" if isinstance(tool, WriteTool) else ""
    return ToolInfo(
        name=definition.name,
        kind=definition.kind,
        description=definition.description,
        confirmation_level=definition.confirmation_level,
        moves_money=definition.moves_money,
        endpoint=f"/v1/tools/{definition.name}{suffix}",
        input_schema=definition.input_schema,
    )


def _tag(name: str) -> str:
    product, module, _ = name.split(".", 2)
    return f"{product}: {module}"


def _describe(tool: AnyTool) -> str:
    definition = tool.definition
    facts = [
        f"**Tool** `{definition.name}` v{definition.version} · "
        f"**roles** {', '.join(sorted(definition.roles))} · "
        f"**data class** `{definition.data_class_out}`",
    ]
    if definition.status is not ToolStatus.ACTIVE:
        facts.append(f"**Status:** `{definition.status}` — calls return 503.")
    if isinstance(tool, WriteTool):
        facts.append(
            "Returns a **confirmation card**; nothing happens yet. Show the card to the user, "
            "then call `POST /v1/confirmations/{card_id}/confirm` if they agree. "
            f"Confirmation level `{definition.confirmation_level}`"
            + (" · moves money (spending limits apply)." if definition.moves_money else ".")
        )
    return "\n\n".join(facts)
