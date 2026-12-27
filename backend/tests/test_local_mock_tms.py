import time
from datetime import date
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from app.agent.orchestrator import NDROrchestrator
from app.agent.state_machine import ConversationStore
from app.integrations.tms_client import TMSClient, TMSError
from app.integrations.write_store import WriteStore
from app.main import create_app
from app.services.local_mock_tms import LocalMockTMSAdapter
from app.services.customer_workflow import WorkflowStore

LOCAL_SECRET = "local-demo-test-secret-that-is-at-least-32-bytes"
TODAY = date(2026, 12, 24)


def _event():
    return {
        "ndr_id": "NDR-MOCK-1",
        "awb": "AWB-MOCK-1",
        "reason_code": "ADDRESS_ISSUE",
        "brand": "Demo",
        "payment_mode": "COD",
        "customer": {"name": "Demo Customer", "preferred_language": "en"},
        "address": {
            "line1": "Old address",
            "city": "Bengaluru",
            "pincode": "560001",
        },
    }


def _local_demo_token():
    return jwt.encode(
        {
            "aud": "dellivery-ndr-agent-api",
            "exp": int(time.time()) + 600,
            "iss": "dellivery-ndr-agent",
            "sub": "local-demo-operator",
            "tenant_id": "local-demo",
            "roles": ["operator"],
            "token_use": "local_demo",
        },
        LOCAL_SECRET,
        algorithm="HS256",
    )


def _configure_local_demo(monkeypatch):
    monkeypatch.setenv("LOCAL_DEMO_ENABLED", "true")
    monkeypatch.setenv("LOCAL_DEMO_JWT_SECRET", LOCAL_SECRET)
    monkeypatch.setenv("LOCAL_DEMO_TENANT_ID", "local-demo")
    monkeypatch.setenv("NDR_POLLING_ENABLED", "false")
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    monkeypatch.delenv("API_AUTH_SECRET", raising=False)


@pytest.fixture
def local_demo_app(tmp_path, monkeypatch):
    _configure_local_demo(monkeypatch)
    db_path = tmp_path / "local-demo-test.db"
    conversations = ConversationStore(db_path)
    writes = WriteStore(db_path)
    workflow = WorkflowStore(db_path)
    orchestrator = NDROrchestrator(
        conversations,
        writes,
        workflow_store=workflow,
        today_fn=lambda: TODAY,
    )
    adapter = LocalMockTMSAdapter([_event()])
    app = create_app(
        db_path=db_path,
        orchestrator=orchestrator,
        environment="local_demo",
        local_mock_tms_adapter=adapter,
    )
    try:
        with TestClient(app, base_url="http://127.0.0.1") as client:
            yield client, adapter, conversations
    finally:
        workflow.close()
        writes.close()
        conversations.close()


def test_local_demo_rejects_supplied_credentials_and_uses_no_network(
    local_demo_app,
    monkeypatch,
):
    client, adapter, conversations = local_demo_app
    network_attempts = []

    def forbidden_init(self, *args, **kwargs):
        del self, args, kwargs
        network_attempts.append("TMSClient constructed")
        raise AssertionError("real TMS client construction is forbidden in local-demo mode")

    def forbidden_request(self, *args, **kwargs):
        del self, args, kwargs
        network_attempts.append("TMSClient request")
        raise AssertionError("real TMS requests are forbidden in local-demo mode")

    monkeypatch.setattr(TMSClient, "__init__", forbidden_init)
    monkeypatch.setattr(TMSClient, "_request", forbidden_request)
    headers = {"Authorization": f"Bearer {_local_demo_token()}"}

    rejected = client.post(
        "/api/eval/conversations",
        json={"awb": "AWB-MOCK-1", "tms_api_key": "must-never-reach-a-client"},
        headers=headers,
    )
    assert rejected.status_code == 422
    assert "must-never-reach-a-client" not in rejected.text
    assert not network_attempts

    created = client.post(
        "/api/eval/conversations",
        json={"awb": "AWB-MOCK-1"},
        headers=headers,
    )
    assert created.status_code == 200
    conversation_id = created.json()["conversation_id"]
    assert "LOCAL DEMO SIMULATION" in created.json()["messages"][0]["text"]
    assert not network_attempts

    def reply(text):
        return client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": text},
            headers=headers,
        )

    address = reply(
        "Flat 12, Main Road, Landmark: City Library, Pincode: 560002"
    )
    assert address.status_code == 200
    assert "date" in address.json()["messages"][0]["text"].lower()
    assert adapter.operation_log == ()

    confirmation = reply("2026-12-26 morning")
    assert "both actions" in confirmation.json()["messages"][0]["text"].lower()
    assert adapter.operation_log == ()

    success = reply("Yes")
    assert success.status_code == 200
    success_text = success.json()["messages"][0]["text"]
    assert "LOCAL DEMO SIMULATION" in success_text
    assert "no real TMS system or shipment was contacted or changed" in success_text
    assert len(adapter.operation_log) == 2
    assert {item["action"] for item in adapter.operation_log} == {"address", "reattempt"}
    assert all(item["simulated"] for item in adapter.operation_log)
    saved, _ = conversations.get(conversation_id, tenant_id="local-demo")
    assert saved.write_status == "simulated_succeeded"
    assert not network_attempts


def test_local_demo_rejects_external_messaging_adapter(tmp_path, monkeypatch):
    _configure_local_demo(monkeypatch)

    class ExternalMessagingAdapter:
        def send_initial(self, *args):
            raise AssertionError("external messaging must never be reached")

        def send_reminder(self, *args):
            raise AssertionError("external messaging must never be reached")

        def send_human_response(self, *args):
            raise AssertionError("external messaging must never be reached")

    with pytest.raises(ValueError, match="recording-only messaging adapter"):
        create_app(
            db_path=tmp_path / "unsafe-messaging.db",
            environment="local_demo",
            messaging_adapter=ExternalMessagingAdapter(),
        )


def test_local_demo_defaults_to_isolated_database_and_rejects_protected_path(
    tmp_path,
    monkeypatch,
):
    _configure_local_demo(monkeypatch)
    protected_db = tmp_path / "ndr_agent.db"
    expected_demo_db = tmp_path / "ndr_local_demo.db"
    monkeypatch.setattr("app.main.DEFAULT_DB_PATH", protected_db)
    monkeypatch.delenv("NDR_DB_PATH", raising=False)

    app = create_app(environment="local_demo")
    with TestClient(app, base_url="http://127.0.0.1"):
        actual_db = Path(app.state.orchestrator.conv_store.database_path).resolve()
        assert actual_db == expected_demo_db.resolve()

    monkeypatch.setenv("NDR_DB_PATH", str(protected_db))
    with pytest.raises(ValueError, match="protected default database"):
        create_app(environment="local_demo")


def test_local_demo_rejects_overridden_network_capable_tms_mock(tmp_path, monkeypatch):
    _configure_local_demo(monkeypatch)

    class UnsafeMockAdapter(LocalMockTMSAdapter):
        def _request(self, *args, **kwargs):
            raise AssertionError("an injected network-capable mock must not be used")

    with pytest.raises(ValueError, match="built-in no-network TMS mock"):
        create_app(
            db_path=tmp_path / "unsafe-tms.db",
            environment="local_demo",
            local_mock_tms_adapter=UnsafeMockAdapter([_event()]),
        )


def test_local_mock_tms_simulates_reads_failures_and_idempotent_writes(tmp_path):
    writes = WriteStore(tmp_path / "mock-outbox.db")
    adapter = LocalMockTMSAdapter([_event()], write_store=writes)
    try:
        with adapter:
            assert adapter.get_ndr("AWB-MOCK-1")["reason_code"] == "ADDRESS_ISSUE"
            assert adapter.get_shipment("AWB-MOCK-1")["awb"] == "AWB-MOCK-1"
            assert adapter.check_pincode("560002") == {
                "serviceable": True,
                "simulated": True,
            }

            first = adapter.update_address(
                "AWB-MOCK-1",
                "Flat 12, Main Road",
                "City Library",
                "Bengaluru",
                "560002",
                intent_id="conversation-address",
            )
            duplicate = adapter.update_address(
                "AWB-MOCK-1",
                "Flat 12, Main Road",
                "City Library",
                "Bengaluru",
                "560002",
                intent_id="conversation-address",
            )
            assert first["simulated"] is True
            assert duplicate["already_applied"] is True
            assert len(adapter.operation_log) == 1

            adapter.fail_next("reattempt", outcome="failed")
            with pytest.raises(TMSError, match="simulated local mock"):
                adapter.schedule_reattempt(
                    "AWB-MOCK-1",
                    date(2026, 12, 26),
                    "morning",
                    intent_id="conversation-reattempt",
                    today=TODAY,
                )
            assert adapter.operation_log[-1]["status"] == "failed"
            assert len(adapter.operation_log) == 2
    finally:
        writes.close()
