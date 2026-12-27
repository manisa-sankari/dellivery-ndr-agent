"""Security & functional tests for PUBLIC_DEMO_ENABLED and POST /api/demo/session."""
from __future__ import annotations

import time

import jwt
import pytest
from fastapi.testclient import TestClient

from app.integrations.tms_client import TMSClient
from app.main import create_app


def test_public_demo_disabled_by_default(tmp_path, monkeypatch):
    secret = "prod-secret-at-least-32-bytes-long-xyz"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MOCK_TMS_MODE", "true")
    monkeypatch.setenv("MOCK_TMS_TENANT_ID", "local-demo")
    monkeypatch.setenv("API_AUTH_SECRET", secret)
    monkeypatch.delenv("PUBLIC_DEMO_ENABLED", raising=False)

    with TestClient(create_app(db_path=tmp_path / "default_off.db")) as client:
        resp = client.post("/api/demo/session")
        assert resp.status_code == 404

        # Public demo token forged with the same secret must be rejected when disabled
        forged_public = jwt.encode(
            {
                "exp": int(time.time()) + 300,
                "iss": "dellivery-ndr-agent",
                "aud": "dellivery-ndr-agent-api",
                "sub": "public-demo-visitor",
                "tenant_id": "local-demo",
                "roles": ["demo_operator"],
                "token_use": "public_demo",
            },
            secret,
            algorithm="HS256",
        )
        assert client.get(
            "/api/ops/metrics",
            headers={"Authorization": f"Bearer {forged_public}"},
        ).status_code == 401


def test_public_demo_requires_mock_tms_and_local_demo_tenant(tmp_path, monkeypatch):
    secret = "prod-secret-at-least-32-bytes-long-xyz"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MOCK_TMS_MODE", "false")
    monkeypatch.setenv("PUBLIC_DEMO_ENABLED", "true")
    monkeypatch.setenv("API_AUTH_SECRET", secret)
    monkeypatch.setenv("TMS_TENANT_CREDENTIALS_JSON", '{"tenant-a":"key-a"}')

    with pytest.raises(ValueError, match="MOCK_TMS_MODE=true"):
        create_app(db_path=tmp_path / "bad.db")


def test_public_demo_session_jwt_isolation_rate_limit_and_no_network(tmp_path, monkeypatch):
    secret = "render-public-demo-secret-32-bytes-min"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MOCK_TMS_MODE", "true")
    monkeypatch.setenv("MOCK_TMS_TENANT_ID", "local-demo")
    monkeypatch.setenv("PUBLIC_DEMO_ENABLED", "true")
    monkeypatch.setenv("PUBLIC_DEMO_TOKEN_TTL_SECONDS", "600")
    monkeypatch.setenv("PUBLIC_DEMO_RATE_LIMIT_PER_MINUTE", "2")
    monkeypatch.setenv("NDR_POLLING_ENABLED", "false")
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("API_AUTH_SECRET", secret)

    def forbidden_tms(*args, **kwargs):
        raise AssertionError("real TMSClient must never be constructed in public demo")

    monkeypatch.setattr(TMSClient, "__init__", forbidden_tms)

    with TestClient(create_app(db_path=tmp_path / "pub.db")) as client:
        # 1. Issue public demo session (ignores arbitrary tenant/role payload)
        r1 = client.post("/api/demo/session", json={"tenant_id": "other-tenant", "roles": ["operator"]})
        assert r1.status_code == 200
        body = r1.json()
        assert body["tenant_id"] == "local-demo"
        assert body["mode"] == "public_demo"
        assert body["expires_in"] == 600
        assert secret not in r1.text

        token = body["access_token"]
        claims = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            issuer="dellivery-ndr-agent",
            audience="dellivery-ndr-agent-api",
        )
        assert claims["tenant_id"] == "local-demo"
        assert claims["roles"] == ["demo_operator"]
        assert claims["token_use"] == "public_demo"
        assert claims["scope"] == "public_demo"

        headers = {"Authorization": f"Bearer {token}"}

        # 2. Seeded local-demo NDRs and chat work without real TMS calls
        metrics = client.get("/api/ops/metrics", headers=headers)
        assert metrics.status_code == 200
        assert metrics.json()["ndr_event_count"] == 12

        chat = client.post("/api/eval/conversations", json={"awb": "SYNTH-AWB-001"}, headers=headers)
        assert chat.status_code == 200
        assert "LOCAL DEMO SIMULATION" in chat.json()["messages"][0]["text"]

        # 3. Public demo token for another tenant is rejected
        cross_tenant = jwt.encode(
            {
                "exp": int(time.time()) + 300,
                "iss": "dellivery-ndr-agent",
                "aud": "dellivery-ndr-agent-api",
                "sub": "public-demo-visitor",
                "tenant_id": "other-tenant",
                "roles": ["demo_operator"],
                "token_use": "public_demo",
            },
            secret,
            algorithm="HS256",
        )
        assert client.get("/api/ops/metrics", headers={"Authorization": f"Bearer {cross_tenant}"}).status_code == 401

        # 4. Existing owner/operator JWT auth continues to work
        owner_tok = jwt.encode(
            {
                "exp": int(time.time()) + 300,
                "iss": "dellivery-ndr-agent",
                "aud": "dellivery-ndr-agent-api",
                "sub": "owner-1",
                "tenant_id": "local-demo",
                "roles": ["operator"],
            },
            secret,
            algorithm="HS256",
        )
        assert client.get("/api/ops/cases", headers={"Authorization": f"Bearer {owner_tok}"}).status_code == 200

        # 5. Rate limiting triggers 429 on 3rd request within 60s
        assert client.post("/api/demo/session").status_code == 200
        r3 = client.post("/api/demo/session")
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers
