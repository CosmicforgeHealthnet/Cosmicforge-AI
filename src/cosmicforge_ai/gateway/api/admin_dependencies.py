"""Request context for ``/v1/admin``: the signed-in staff member, and the network check.

Staff sessions use their own security scheme (``StaffSession``). A product's assistant
token is never accepted here, and a staff session is never accepted elsewhere.
"""

import ipaddress
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from cosmicforge_ai.administration import Admin
from cosmicforge_ai.security.authentication.staff import StaffAuth, StaffPrincipal
from cosmicforge_ai.shared.errors import PlatformError

staff_session = HTTPBearer(
    auto_error=False,
    scheme_name="StaffSession",
    description="The `session_token` from `POST /v1/admin/auth/login/mfa`. Central Admin only.",
)


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def admin_network(request: Request) -> None:
    """Refuse callers outside ADMIN_ALLOWED_NETWORKS (when set)."""
    allowed = request.app.state.admin_networks
    if not allowed:
        return
    ip = client_ip(request)
    try:
        address = ipaddress.ip_address(ip or "")
    except ValueError:
        address = None
    if address is None or not any(address in network for network in allowed):
        raise PlatformError("ADMIN_NETWORK", "Central Admin isn't reachable from here.", status=403)


def staff_auth(request: Request) -> StaffAuth:
    return request.app.state.staff_auth


def admin(request: Request) -> Admin:
    return request.app.state.admin


async def current_staff(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(staff_session)],
) -> StaffPrincipal:
    admin_network(request)
    token = credentials.credentials.strip() if credentials else None
    return await staff_auth(request).authenticate(token)


CurrentStaff = Annotated[StaffPrincipal, Depends(current_staff)]
