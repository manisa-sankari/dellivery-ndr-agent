import time

import jwt
import pytest
from fastapi.testclient import TestClient

from app.agent.orchestrator import NDROrchestrator
from app.agent.state_machine import ConversationStore
from app.integrations.write_store import WriteStore
from app.main import create_app
from app.models.conversation import (
    ConversationMessage,
    ConversationRecord,
    ConversationState,
)
from app.services.credentials import EnvironmentCredentialProvider
from app.services.customer_workflow import WorkflowStore

AUTH_SECRET = "conversation-explorer-test-secret-minimum-32-bytes"


def _token(tenant_id, *, roles=("operator",)):
    return jwt.encode(
        {
            "aud": "dellivery-ndr-agent-api",
            "exp": int(time.time()) + 600,
            "iss": "dellivery-ndr-agent",
            "sub": f"operator-{tenant_id}",
            "tenant_id": tenant_id,
            "roles": list(roles),
        },
        AUTH_SECRET,
        algorithm="HS256",
    )


def _create_conversation(
    store,
    *,
    tenant_id,
    conversation_id,
    awb,
    ndr_id,
    state=ConversationState.AWAITING_CUSTOMER,
    created_at="2026-01-01T00:00:00+00:00",
    updated_at="2026-01-01T00:00:00+00:00",
    messages=(),
    collected_data=None,
):
    record = ConversationRecord(
        conversation_id=conversation_id,
        awb=awb,
        tenant_id=tenant_id,
        ndr_id=ndr_id,
        reason_code="CUSTOMER_NOT_REACHABLE",
        state=state,
        collected_data=collected_data or {},
        messages=list(messages),
        created_at=created_at,
        updated_at=updated_at,
    )
    store.create(record, credential_ref=f"{tenant_id}-test-ref")
    return record


@pytest.fixture
def explorer(tmp_path, monkeypatch):
    monkeypatch.setenv("NDR_POLLING_ENABLED", "false")
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    db_path = tmp_path / "conversations.db"
    conversations = ConversationStore(db_path)
    writes = WriteStore(db_path)
    workflow = WorkflowStore(db_path)
    provider = EnvironmentCredentialProvider(
        {"tenant-a": "test-key-a", "tenant-b": "test-key-b"}
    )
    orchestrator = NDROrchestrator(
        conversations,
        writes,
        credential_provider=provider,
        workflow_store=workflow,
    )
    app = create_app(
        db_path=db_path,
        orchestrator=orchestrator,
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=provider,
    )
    try:
        with TestClient(app, base_url="http://127.0.0.1") as client:
            yield client, conversations
    finally:
        workflow.close()
        writes.close()
        conversations.close()


def test_conversation_endpoint_requires_authentication_and_operator_role(explorer):
    client, _ = explorer

    unauthenticated = client.get("/api/ops/conversations")
    non_operator = client.get(
        "/api/ops/conversations",
        headers={"Authorization": f"Bearer {_token('tenant-a', roles=())}"},
    )

    assert unauthenticated.status_code == 401
    assert non_operator.status_code == 403


def test_metrics_require_authenticated_operator(explorer):
    client, _ = explorer

    assert client.get("/api/ops/metrics").status_code == 401
    assert client.get(
        "/api/ops/metrics",
        headers={"Authorization": f"Bearer {_token('tenant-a', roles=())}"},
    ).status_code == 403


def test_metrics_are_aggregated_and_isolated_by_tenant(explorer):
    client, store = explorer
    _create_conversation(
        store,
        tenant_id="tenant-a",
        conversation_id="conversation-a",
        awb="AWB-A",
        ndr_id="NDR-A",
    )
    _create_conversation(
        store,
        tenant_id="tenant-b",
        conversation_id="conversation-b",
        awb="AWB-B",
        ndr_id="NDR-B",
    )
    intake = client.app.state.intake_store
    intake.record_event("tenant-a", "event-a", "AWB-A", "NDR-A", "ADDRESS_ISSUE")
    intake.record_event("tenant-b", "event-b", "AWB-B", "NDR-B", "ADDRESS_ISSUE")

    tenant_a = client.get(
        "/api/ops/metrics",
        headers={"Authorization": f"Bearer {_token('tenant-a')}"},
    )
    tenant_b = client.get(
        "/api/ops/metrics",
        headers={"Authorization": f"Bearer {_token('tenant-b')}"},
    )

    assert tenant_a.status_code == tenant_b.status_code == 200
    assert tenant_a.json()["ndr_event_count"] == 1
    assert tenant_a.json()["conversation_count"] == 1
    assert tenant_a.json()["active_conversation_count"] == 1
    assert tenant_a.json()["case_counts"]["pending"] == 0
    assert tenant_a.json()["delivery_rescue_rate_percent"] is None
    assert "verified delivered-after-reattempt" in tenant_a.json()["delivery_rescue_rate_note"]
    assert tenant_b.json()["ndr_event_count"] == 1
    assert tenant_b.json()["conversation_count"] == 1


def test_conversation_list_is_tenant_scoped_and_detail_hides_other_tenants(explorer):
    client, store = explorer
    tenant_a = _create_conversation(
        store,
        tenant_id="tenant-a",
        conversation_id="conversation-a",
        awb="AWB-A",
        ndr_id="NDR-A",
    )
    _create_conversation(
        store,
        tenant_id="tenant-b",
        conversation_id="conversation-b",
        awb="AWB-B",
        ndr_id="NDR-B",
    )

    tenant_a_headers = {"Authorization": f"Bearer {_token('tenant-a')}"}
    tenant_b_headers = {"Authorization": f"Bearer {_token('tenant-b')}"}
    list_a = client.get("/api/ops/conversations", headers=tenant_a_headers)
    list_b = client.get("/api/ops/conversations", headers=tenant_b_headers)
    cross_tenant_detail = client.get(
        f"/api/ops/conversations/{tenant_a.conversation_id}",
        headers=tenant_b_headers,
    )

    assert [item["conversation_id"] for item in list_a.json()["conversations"]] == [
        "conversation-a"
    ]
    assert [item["conversation_id"] for item in list_b.json()["conversations"]] == [
        "conversation-b"
    ]
    assert cross_tenant_detail.status_code == 404


def test_conversation_list_filters_by_status_and_awb_or_ndr(explorer):
    client, store = explorer
    _create_conversation(
        store,
        tenant_id="tenant-a",
        conversation_id="conversation-open",
        awb="AWB-OPEN",
        ndr_id="NDR-OPEN",
    )
    _create_conversation(
        store,
        tenant_id="tenant-a",
        conversation_id="conversation-resolved",
        awb="AWB-RESOLVED",
        ndr_id="NDR-RESOLVED",
        state=ConversationState.RESOLVED,
    )
    headers = {"Authorization": f"Bearer {_token('tenant-a')}"}

    by_status = client.get(
        "/api/ops/conversations?status=RESOLVED",
        headers=headers,
    )
    by_awb = client.get(
        "/api/ops/conversations?search=awb-resolved",
        headers=headers,
    )
    by_ndr = client.get(
        "/api/ops/conversations?search=NDR-OPEN",
        headers=headers,
    )

    assert [item["conversation_id"] for item in by_status.json()["conversations"]] == [
        "conversation-resolved"
    ]
    assert [item["conversation_id"] for item in by_awb.json()["conversations"]] == [
        "conversation-resolved"
    ]
    assert [item["conversation_id"] for item in by_ndr.json()["conversations"]] == [
        "conversation-open"
    ]


def test_conversation_list_paginates_and_returns_total_filtered_count(explorer):
    client, store = explorer
    for index in range(3):
        _create_conversation(
            store,
            tenant_id="tenant-a",
            conversation_id=f"conversation-{index}",
            awb=f"AWB-{index}",
            ndr_id=f"NDR-{index}",
            updated_at=f"2026-01-0{index + 1}T00:00:00+00:00",
        )
    headers = {"Authorization": f"Bearer {_token('tenant-a')}"}

    response = client.get(
        "/api/ops/conversations?limit=1&offset=1",
        headers=headers,
    )

    body = response.json()
    assert body["total"] == 3
    assert body["limit"] == 1
    assert body["offset"] == 1
    assert [item["conversation_id"] for item in body["conversations"]] == [
        "conversation-1"
    ]


def test_conversation_detail_returns_masked_messages_and_workflow_state(explorer):
    client, store = explorer
    _create_conversation(
        store,
        tenant_id="tenant-a",
        conversation_id="conversation-detail",
        awb="AWB-DETAIL",
        ndr_id="NDR-DETAIL",
        messages=(
            ConversationMessage(
                role="agent",
                text="Hello Alice Example. Call 9876543210 at 123 Demo Road.",
                created_at="2026-01-01T00:00:00+00:00",
                delivery_status="recorded",
            ),
        ),
        collected_data={
            "customer_name": "Alice Example",
            "existing_address_line1": "123 Demo Road",
        },
    )
    headers = {"Authorization": f"Bearer {_token('tenant-a')}"}

    response = client.get(
        "/api/ops/conversations/conversation-detail",
        headers=headers,
    )

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "AWAITING_CUSTOMER"
    assert body["workflow_state"]["state"] == "AWAITING_CUSTOMER"
    assert body["workflow_state"]["automation_paused"] is False
    assert len(body["messages"]) == 1
    assert body["messages"][0]["delivery_status"] == "recorded"
    assert "Alice Example" not in body["messages"][0]["text"]
    assert "9876543210" not in body["messages"][0]["text"]
    assert "123 Demo Road" not in body["messages"][0]["text"]


def test_conversation_detail_returns_not_found_for_unknown_id(explorer):
    client, _ = explorer

    response = client.get(
        "/api/ops/conversations/not-a-real-conversation",
        headers={"Authorization": f"Bearer {_token('tenant-a')}"},
    )

    assert response.status_code == 404
