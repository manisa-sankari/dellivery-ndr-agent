"""Generate a local-only operator JWT without exposing a token-issuance endpoint."""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import jwt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.auth import TokenVerificationError, verify_access_token  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--expires-in-seconds",
        type=int,
        default=3600,
        help="token lifetime in seconds (1-86400; default: 3600)",
    )
    args = parser.parse_args()
    if not 1 <= args.expires_in_seconds <= 86400:
        parser.error("--expires-in-seconds must be between 1 and 86400")
    if os.getenv("APP_ENV", "").strip().lower() != "local_demo":
        parser.error("APP_ENV=local_demo is required")
    if os.getenv("LOCAL_DEMO_ENABLED", "").strip().lower() != "true":
        parser.error("LOCAL_DEMO_ENABLED=true is required")
    if "API_AUTH_SECRET" in os.environ:
        parser.error("Unset API_AUTH_SECRET; local demo requires its own throwaway secret")
    if os.getenv("NDR_POLLING_ENABLED", "false").strip().lower() in {"true", "1", "yes"}:
        parser.error("NDR polling must be disabled in local_demo mode")
    if os.getenv("REMINDER_SCHEDULER_ENABLED", "true").strip().lower() in {"true", "1", "yes"}:
        parser.error("The reminder scheduler must be disabled in local_demo mode")

    secret = os.getenv("LOCAL_DEMO_JWT_SECRET", "")
    if len(secret.encode("utf-8")) < 32:
        parser.error("LOCAL_DEMO_JWT_SECRET must contain at least 32 bytes")
    tenant_id = os.getenv("LOCAL_DEMO_TENANT_ID", "").strip()
    if not tenant_id:
        parser.error("LOCAL_DEMO_TENANT_ID is required")
    issuer = os.getenv("API_AUTH_ISSUER", "dellivery-ndr-agent")
    audience = os.getenv("API_AUTH_AUDIENCE", "dellivery-ndr-agent-api")
    if not issuer.strip() or not audience.strip():
        parser.error("API_AUTH_ISSUER and API_AUTH_AUDIENCE must not be empty")

    token = jwt.encode(
        {
            "exp": int(time.time()) + args.expires_in_seconds,
            "iss": issuer,
            "aud": audience,
            "sub": "local-demo-operator",
            "tenant_id": tenant_id,
            "roles": ["operator"],
            "token_use": "local_demo",
        },
        secret,
        algorithm="HS256",
    )
    try:
        verify_access_token(token, secret, issuer=issuer, audience=audience)
    except TokenVerificationError:
        parser.error("generated token did not pass the application's verifier")
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
