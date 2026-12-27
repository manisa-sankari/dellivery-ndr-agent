"""Generate a signed operator JWT locally for the deployed Render service."""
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
    parser.add_argument(
        "--subject",
        default="demo-operator",
        help="JWT sub claim (default: demo-operator)",
    )
    args = parser.parse_args()
    if not 1 <= args.expires_in_seconds <= 86400:
        parser.error("--expires-in-seconds must be between 1 and 86400")

    secret = os.getenv("API_AUTH_SECRET", "")
    if len(secret.encode("utf-8")) < 32:
        parser.error("API_AUTH_SECRET must contain at least 32 bytes")
    tenant_id = os.getenv("MOCK_TMS_TENANT_ID", "local-demo").strip()
    if not tenant_id:
        parser.error("MOCK_TMS_TENANT_ID must not be empty")
    issuer = os.getenv("API_AUTH_ISSUER", "dellivery-ndr-agent").strip()
    audience = os.getenv("API_AUTH_AUDIENCE", "dellivery-ndr-agent-api").strip()
    if not issuer or not audience:
        parser.error("API_AUTH_ISSUER and API_AUTH_AUDIENCE must not be empty")

    token = jwt.encode(
        {
            "exp": int(time.time()) + args.expires_in_seconds,
            "iss": issuer,
            "aud": audience,
            "sub": args.subject,
            "tenant_id": tenant_id,
            "roles": ["operator"],
        },
        secret,
        algorithm="HS256",
    )
    try:
        verify_access_token(
            token,
            secret,
            issuer=issuer,
            audience=audience,
            reject_local_demo_tokens=True,
        )
    except TokenVerificationError:
        parser.error("generated token did not pass production verifier")
    print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
