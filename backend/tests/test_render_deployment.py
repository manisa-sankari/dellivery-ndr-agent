"""Tests for Render single-service deployment: MOCK_TMS_MODE, CORS, and SPA serving."""
from __future__ import annotations

import time

import jwt
from fastapi.testclient import TestClient

from app.integrations.tms_client import TMSClient
from app.main import create_app


def _prod_token(secret: str, tenant_id: str = "local-demo", roles: list[str] | None = None) -> str:
    return jwt.encode(
        {
            "exp": int(time.time()) + 300,
            "iss": "dellivery-ndr-agent",
            "aud": "dellivery-ndr-agent-api",
            "sub": "demo-operator",
            "tenant_id": tenant_id,
            "roles": roles if roles is not None else ["operator"],
        },
        secret,
        algorithm="HS256",
    )


def test_production_mock_tms_mode_requires_prod_jwt_and_uses_no_network(tmp_path, monkeypatch):
    secret = "render-prod-secret-at-least-32-bytes-long"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MOCK_TMS_MODE", "true")
    monkeypatch.setenv("MOCK_TMS_TENANT_ID", "local-demo")
    monkeypatch.setenv("NDR_POLLING_ENABLED", "false")
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("API_AUTH_SECRET", secret)
    monkeypatch.setenv("CORS_ALLOW_ORIGINS", "https://example.onrender.com")

    def forbidden_tms(*args, **kwargs):
        raise AssertionError("real TMSClient must never be constructed in MOCK_TMS_MODE")

    monkeypatch.setattr(TMSClient, "__init__", forbidden_tms)

    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>NDR UI</body></html>", encoding="utf-8")
    (dist_dir / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    monkeypatch.setenv("FRONTEND_DIST_DIR", str(dist_dir))

    app = create_app(db_path=tmp_path / "render.db")
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}

        # SPA routes and static assets served; unknown /api routes stay 404
        assert "NDR UI" in client.get("/").text
        assert "NDR UI" in client.get("/queue").text
        assert client.get("/assets/app.js").status_code == 200
        assert client.get("/api/nonexistent").status_code == 404

        # Unauthenticated or local_demo token rejected
        assert client.get("/api/ops/metrics").status_code == 401
        local_tok = jwt.encode(
            {
                "exp": int(time.time()) + 300,
                "iss": "dellivery-ndr-agent",
                "aud": "dellivery-ndr-agent-api",
                "sub": "local-demo-operator",
                "tenant_id": "local-demo",
                "roles": ["operator"],
                "token_use": "local_demo",
            },
            secret,
            algorithm="HS256",
        )
        assert client.get("/api/ops/metrics", headers={"Authorization": f"Bearer {local_tok}"}).status_code == 401

        # Valid production token works with simulated mock TMS
        tok = _prod_token(secret)
        headers = {"Authorization": f"Bearer {tok}", "Origin": "https://example.onrender.com"}
        metrics = client.get("/api/ops/metrics", headers=headers)
        assert metrics.status_code == 200
        assert metrics.headers.get("access-control-allow-origin") == "https://example.onrender.com"

        created = client.post(
            "/api/eval/conversations",
            json={"awb": "SYNTH-AWB-005", "tms_api_key": "ignored-placeholder"},
            headers=headers,
        )
        assert created.status_code == 200
        assert "LOCAL DEMO SIMULATION" in created.json()["messages"][0]["text"]


def test_production_mock_tms_mode_starts_cleanly_when_fixture_missing(tmp_path, monkeypatch):
    secret = "render-prod-secret-at-least-32-bytes-long"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MOCK_TMS_MODE", "true")
    monkeypatch.setenv("MOCK_TMS_TENANT_ID", "local-demo")
    monkeypatch.setenv("NDR_POLLING_ENABLED", "false")
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("API_AUTH_SECRET", secret)
    monkeypatch.setenv("LOCAL_DEMO_TMS_FIXTURE", str(tmp_path / "missing_ndr_events.jsonl"))

    app = create_app(db_path=tmp_path / "tmp_ephemeral.db")
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        tok = _prod_token(secret)
        headers = {"Authorization": f"Bearer {tok}"}
        metrics = client.get("/api/ops/metrics", headers=headers)
        assert metrics.status_code == 200
        assert metrics.json()["ndr_event_count"] == 0

        # Does not fabricate fake records when fixture is absent
        missing = client.post(
            "/api/eval/conversations",
            json={"awb": "DLVSAMPLE100013", "tms_api_key": "ignored"},
            headers=headers,
        )
        assert missing.status_code == 404


def test_render_synthetic_demo_fixture_seeds_idempotently_across_restarts(tmp_path, monkeypatch):
    secret = "render-prod-secret-at-least-32-bytes-long"
    db_path = tmp_path / "render_demo.db"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MOCK_TMS_MODE", "true")
    monkeypatch.setenv("MOCK_TMS_TENANT_ID", "local-demo")
    monkeypatch.setenv("NDR_POLLING_ENABLED", "false")
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("API_AUTH_SECRET", secret)
    monkeypatch.delenv("LOCAL_DEMO_TMS_FIXTURE", raising=False)

    def forbidden_tms(*args, **kwargs):
        raise AssertionError("real TMSClient must never be constructed in MOCK_TMS_MODE")

    monkeypatch.setattr(TMSClient, "__init__", forbidden_tms)

    tok = _prod_token(secret)
    headers = {"Authorization": f"Bearer {tok}"}

    # First boot seeds 12 synthetic records
    with TestClient(create_app(db_path=db_path)) as client1:
        m1 = client1.get("/api/ops/metrics", headers=headers).json()
        assert m1["ndr_event_count"] == 12
        assert m1["conversation_count"] == 12

        # Verify wrong-order dispute escalation on SYNTH-AWB-009
        convs = client1.get("/api/ops/conversations?search=SYNTH-AWB-009", headers=headers).json()["conversations"]
        assert len(convs) == 1
        cid = convs[0]["conversation_id"]
        esc = client1.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "I never ordered this!"},
            headers=headers,
        )
        assert esc.status_code == 200
        assert "escalated" in esc.json()["messages"][0]["text"].lower()

    # Second boot (restart) against same DB must NOT duplicate records
    with TestClient(create_app(db_path=db_path)) as client2:
        m2 = client2.get("/api/ops/metrics", headers=headers).json()
        assert m2["ndr_event_count"] == 12
        assert m2["conversation_count"] == 12


def test_render_synthetic_demo_end_to_end_flows(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from app.integrations.tms_client import IST

    secret = "render-prod-secret-at-least-32-bytes-long"
    db_path = tmp_path / "render_flows.db"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MOCK_TMS_MODE", "true")
    monkeypatch.setenv("MOCK_TMS_TENANT_ID", "local-demo")
    monkeypatch.setenv("NDR_POLLING_ENABLED", "false")
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("API_AUTH_SECRET", secret)
    monkeypatch.delenv("LOCAL_DEMO_TMS_FIXTURE", raising=False)

    def forbidden_tms(*args, **kwargs):
        raise AssertionError("real TMSClient must never be constructed in MOCK_TMS_MODE")

    monkeypatch.setattr(TMSClient, "__init__", forbidden_tms)

    today_ist = datetime.now(IST).date()
    valid_day = today_ist + timedelta(days=1)
    if valid_day.weekday() == 6:
        valid_day += timedelta(days=1)

    headers = {"Authorization": f"Bearer {_prod_token(secret)}"}

    with TestClient(create_app(db_path=db_path)) as client:
        # 1. CUSTOMER_NOT_REACHABLE -> date + slot -> confirm -> simulated reattempt
        c1 = client.post("/api/eval/conversations", json={"awb": "SYNTH-AWB-001"}, headers=headers)
        assert c1.status_code == 200
        cid1 = c1.json()["conversation_id"]
        r1 = client.post(
            f"/api/eval/conversations/{cid1}/messages",
            json={"text": f"{valid_day.isoformat()} evening"},
            headers=headers,
        )
        assert "confirm" in r1.json()["messages"][0]["text"].lower()
        r1_ok = client.post(f"/api/eval/conversations/{cid1}/messages", json={"text": "Yes"}, headers=headers)
        assert "scheduled" in r1_ok.json()["messages"][0]["text"].lower()
        assert "LOCAL DEMO SIMULATION" in r1_ok.json()["messages"][0]["text"]

        # 2. ADDRESS_ISSUE -> address + landmark + pincode -> date + slot -> confirm -> simulated writes
        c2 = client.post("/api/eval/conversations", json={"awb": "SYNTH-AWB-005"}, headers=headers)
        assert c2.status_code == 200
        cid2 = c2.json()["conversation_id"]
        r2a = client.post(
            f"/api/eval/conversations/{cid2}/messages",
            json={"text": "Flat 42, Demo Park, near City Library, 560038"},
            headers=headers,
        )
        assert "date" in r2a.json()["messages"][0]["text"].lower()
        r2b = client.post(
            f"/api/eval/conversations/{cid2}/messages",
            json={"text": f"{valid_day.isoformat()} morning"},
            headers=headers,
        )
        assert "confirm" in r2b.json()["messages"][0]["text"].lower()
        r2_ok = client.post(f"/api/eval/conversations/{cid2}/messages", json={"text": "Yes"}, headers=headers)
        assert "address" in r2_ok.json()["messages"][0]["text"].lower()
        assert "re-attempt" in r2_ok.json()["messages"][0]["text"].lower()

        # 3. Wrong-order dispute -> escalates to operator queue without RTO write
        c3 = client.post("/api/eval/conversations", json={"awb": "SYNTH-AWB-009"}, headers=headers)
        assert c3.status_code == 200
        cid3 = c3.json()["conversation_id"]
        r3 = client.post(
            f"/api/eval/conversations/{cid3}/messages",
            json={"text": "I never ordered this!"},
            headers=headers,
        )
        assert "escalated" in r3.json()["messages"][0]["text"].lower()
        cases = client.get("/api/ops/cases?status=pending", headers=headers).json()["cases"]
        assert any(case["conversation_id"] == cid3 for case in cases)


def test_cod_not_ready_address_correction_requires_date_slot_and_confirmation_before_writeback(
    tmp_path, monkeypatch
):
    from datetime import datetime, timedelta
    from app.integrations.tms_client import IST

    secret = "render-prod-secret-at-least-32-bytes-long"
    db_path = tmp_path / "cod_addr.db"
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MOCK_TMS_MODE", "true")
    monkeypatch.setenv("MOCK_TMS_TENANT_ID", "local-demo")
    monkeypatch.setenv("NDR_POLLING_ENABLED", "false")
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("API_AUTH_SECRET", secret)
    monkeypatch.delenv("LOCAL_DEMO_TMS_FIXTURE", raising=False)

    today_ist = datetime.now(IST).date()
    valid_day = today_ist + timedelta(days=1)
    if valid_day.weekday() == 6:
        valid_day += timedelta(days=1)

    headers = {"Authorization": f"Bearer {_prod_token(secret)}"}
    app = create_app(db_path=db_path)

    with TestClient(app) as client:
        adapter = app.state.local_mock_tms_adapter
        write_store = app.state.orchestrator.write_store

        # Start conversation on a COD_NOT_READY shipment (SYNTH-AWB-012 in synthetic fixture)
        created = client.post("/api/eval/conversations", json={"awb": "SYNTH-AWB-012"}, headers=headers)
        assert created.status_code == 200
        cid = created.json()["conversation_id"]
        open_text = created.json()["messages"][0]["text"]
        assert "SYNTH-AWB-012" in open_text and "[AWB]" not in open_text

        # Step 1: Request address correction
        r1 = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "I want to update my delivery address"},
            headers=headers,
        )
        assert r1.status_code == 200
        assert "updated" not in r1.json()["messages"][0]["text"].lower()

        # Step 2: Provide line1, landmark, and pincode
        client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Flat 12, Main Road"}, headers=headers)
        client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "near City Library"}, headers=headers)
        r_pin = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "560038"}, headers=headers)
        assert r_pin.status_code == 200
        pin_reply = r_pin.json()["messages"][0]["text"].lower()
        assert "updated" not in pin_reply
        assert "date" in pin_reply and "slot" in pin_reply

        # Must NOT have executed any TMS write or outbox entry yet
        assert adapter.operation_log == ()
        assert write_store.get_by_intent(f"{cid}:address", "SYNTH-AWB-012", "address") is None

        # Step 3: Provide date and slot -> asks explicit confirmation, still zero writes
        r_slot = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": f"{valid_day.isoformat()} evening"},
            headers=headers,
        )
        assert "confirm" in r_slot.json()["messages"][0]["text"].lower()
        assert adapter.operation_log == ()

        # Step 4: Explicit confirmation -> executes both address and reattempt writes
        r_ok = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Yes"}, headers=headers)
        assert r_ok.status_code == 200
        ok_text = r_ok.json()["messages"][0]["text"].lower()
        assert "address" in ok_text and "re-attempt" in ok_text

        assert [op["action"] for op in adapter.operation_log] == ["address", "reattempt"]
        assert all(op["status"] == "succeeded" for op in adapter.operation_log)
        assert adapter._shipments["SYNTH-AWB-012"]["address"]["pincode"] == "560038"
        assert adapter._shipments["SYNTH-AWB-012"]["reattempt"]["date"] == valid_day.isoformat()

        addr_outbox = write_store.get_by_intent(f"{cid}:address", "SYNTH-AWB-012", "address")
        reattempt_outbox = write_store.get_by_intent(f"{cid}:reattempt", "SYNTH-AWB-012", "reattempt")
        assert addr_outbox is not None and addr_outbox.write_status == "succeeded"
        assert reattempt_outbox is not None and reattempt_outbox.write_status == "succeeded"

        detail = client.get(f"/api/ops/conversations/{cid}", headers=headers).json()
        assert detail["workflow_state"]["state"] == "RESOLVED"
        assert detail["workflow_state"]["write_actions"] == {
            "address": "simulated_succeeded",
            "reattempt": "simulated_succeeded",
        }

        # Verify initial greeting keeps actual AWB and address-collection prompts have no placeholders
        agent_texts = [m["text"] for m in detail["messages"] if m["role"] == "agent"]
        assert agent_texts
        assert "SYNTH-AWB-012" in agent_texts[0]
        assert "[AWB]" not in agent_texts[0]
        # Address-collection prompt (agent_texts[1..4]) must never show [ADDRESS], [LANDMARK], or [PINCODE]
        for text in agent_texts[:5]:
            for placeholder in ("[AWB]", "[ADDRESS]", "[LANDMARK]", "[PINCODE]"):
                assert placeholder not in text
