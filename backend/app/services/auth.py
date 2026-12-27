"""Minimal HS256 bearer-token verification for production and local-demo APIs."""
from __future__ import annotations

from dataclasses import dataclass

import jwt
from jwt.exceptions import InvalidTokenError

class TokenVerificationError(ValueError):
    """Raised for any invalid access token without disclosing token contents."""


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    subject: str
    tenant_id: str
    roles: tuple[str, ...] = ()
    token_use: str | None = None


def verify_access_token(
    token: str,
    secret: str,
    *,
    issuer: str,
    audience: str,
    reject_local_demo_tokens: bool = False,
    reject_public_demo_tokens: bool = False,
) -> AuthenticatedPrincipal:
    if len(secret.encode("utf-8")) < 32:
        raise TokenVerificationError("authentication is not configured")
    if len(token) > 8192:
        raise TokenVerificationError("invalid token")
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            issuer=issuer,
            audience=audience,
            leeway=0,
            options={
                "require": ["exp", "iss", "aud", "sub", "tenant_id"],
            },
        )
    except InvalidTokenError as exc:
        raise TokenVerificationError("invalid token") from exc

    token_use = claims.get("token_use")
    if reject_local_demo_tokens and token_use == "local_demo":
        raise TokenVerificationError("invalid token")
    if reject_public_demo_tokens and token_use == "public_demo":
        raise TokenVerificationError("invalid token")

    subject = claims.get("sub")
    tenant_id = claims.get("tenant_id")
    roles_claim = claims.get("roles", [])
    if not isinstance(subject, str) or not subject.strip():
        raise TokenVerificationError("invalid token")
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise TokenVerificationError("invalid token")
    if token_use == "public_demo" and tenant_id != "local-demo":
        raise TokenVerificationError("invalid token")
    if not isinstance(roles_claim, list) or not all(
        isinstance(role, str) and role.strip() for role in roles_claim
    ):
        raise TokenVerificationError("invalid token")
    return AuthenticatedPrincipal(
        subject=subject,
        tenant_id=tenant_id,
        roles=tuple(sorted(set(roles_claim))),
        token_use=token_use if isinstance(token_use, str) else None,
    )
