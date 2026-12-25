"""Local bearer-token authentication and role authorization helpers."""

from __future__ import annotations

import hmac
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from agentruntime.application.configuration import ApiRole, ApiTokenCredential, role_allows
from agentruntime.exceptions import AgentRuntimeError
from agentruntime.models.common import utc_now


class ApiAuthError(AgentRuntimeError):
    """Raised when API authentication fails (401) or authorization is denied (403)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        code: str,
    ) -> None:
        super().__init__(message, code=code)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class AuthPrincipal:
    """Verified caller identity derived solely from server-side credentials."""

    actor_id: str
    role: ApiRole
    namespace: str

    def require_role(self, required: ApiRole) -> None:
        if not role_allows(self.role, required):
            raise ApiAuthError(
                f"Role '{self.role.value}' is not authorized; '{required.value}' is required.",
                status_code=403,
                code="FORBIDDEN",
            )


def authenticate_request(
    *,
    authorization_header: str | None,
    query_params: Sequence[str],
    credentials: Sequence[ApiTokenCredential],
    now: datetime | None = None,
) -> AuthPrincipal:
    """Authenticate an HTTP request using constant-time bearer-token comparison.

    - Rejects tokens passed in query parameters (e.g. ``?token=...``).
    - Never logs or echoes raw token values.
    """
    lowered_keys = {k.lower() for k in query_params}
    if lowered_keys & {"token", "access_token", "api_key", "authorization"}:
        raise ApiAuthError(
            "Authentication tokens must be sent in the Authorization header, not query params.",
            status_code=401,
            code="TOKEN_IN_QUERY_FORBIDDEN",
        )
    if not authorization_header:
        raise ApiAuthError(
            "Missing Authorization header.",
            status_code=401,
            code="UNAUTHORIZED",
        )
    parts = authorization_header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise ApiAuthError(
            "Authorization header must use Bearer scheme.",
            status_code=401,
            code="INVALID_AUTH_SCHEME",
        )
    presented = parts[1].strip().encode("utf-8")

    matched: ApiTokenCredential | None = None
    for cred in credentials:
        expected = cred.token.encode("utf-8")
        if hmac.compare_digest(presented, expected):
            matched = cred
    if matched is None:
        raise ApiAuthError(
            "Invalid authentication credentials.",
            status_code=401,
            code="INVALID_CREDENTIALS",
        )
    if not matched.enabled:
        raise ApiAuthError(
            "Authentication credential has been disabled.",
            status_code=401,
            code="TOKEN_DISABLED",
        )
    current_time = now if now is not None else utc_now()
    if matched.expires_at is not None and current_time >= matched.expires_at:
        raise ApiAuthError(
            "Authentication credential has expired.",
            status_code=401,
            code="TOKEN_EXPIRED",
        )
    return AuthPrincipal(
        actor_id=matched.actor_id,
        role=matched.role,
        namespace=matched.namespace,
    )
