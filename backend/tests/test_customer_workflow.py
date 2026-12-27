import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
    Language,
)
from app.services.credentials import EnvironmentCredentialProvider
from app.services.customer_workflow import (
    ReminderScheduler,
    WorkflowConflictError,
    WorkflowStore,
)
from app.services.messaging import (
    DeliveryResult,
    DeliveryStatus,
    RecordingMessagingAdapter,
)

AUTH_SECRET = "test-auth-secret-that-is-at-least-32-bytes-long"


class FakeMessagingAdapter:
    def __init__(self, reminder_statuses=()):
        self.reminder_statuses = list(reminder_statuses)
        self.reminder_calls = []
        self.initial_calls = []
        self.human_calls = []

    def send_initial(self, tenant_id, conversation_id, text):
        self.initial_calls.append((tenant_id, conversation_id, text))
        return DeliveryResult(DeliveryStatus.CONFIRMED, "initial-1")

    def send_reminder(self, tenant_id, conversation_id, text):
        self.reminder_calls.append((tenant_id, conversation_id, text))
        status = (
            self.reminder_statuses.pop(0)
            if self.reminder_statuses
            else DeliveryStatus.CONFIRMED
        )
        return DeliveryResult(status, "reminder-1" if status == DeliveryStatus.CONFIRMED else None)

    def send_human_response(self, tenant_id, conversation_id, operator_id, text):
        self.human_calls.append((tenant_id, conversation_id, operator_id, text))
        return DeliveryResult(DeliveryStatus.RECORDED)


def _token(
    tenant_id,
    *,
    roles=None,
    subject="operator-a",
    secret=AUTH_SECRET,
    issuer="dellivery-ndr-agent",
    audience="dellivery-ndr-agent-api",
    overrides=None,
):
    def encode(data):
        raw = json.dumps(data, separators=(",", ":"), sort_keys=True).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    header = encode({"alg": "HS256", "typ": "JWT"})
    claims_data = {
        "aud": audience,
        "exp": int(time.time()) + 600,
        "iss": issuer,
        "sub": subject,
        "tenant_id": tenant_id,
        "roles": roles or [],
    }
    claims_data.update(overrides or {})
    claims = encode(claims_data)
    signing_input = f"{header}.{claims}"
    signature = hmac.new(
        secret.encode(),
        signing_input.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{signing_input}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"


def _create_system(tmp_path, *, tenant_id="tenant-a", state=ConversationState.AWAITING_CUSTOMER):
    db_path = tmp_path / "workflow.db"
    conversations = ConversationStore(db_path)
    writes = WriteStore(db_path)
    workflow = WorkflowStore(db_path)
    now = datetime.now(timezone.utc).isoformat()
    record = ConversationRecord(
        conversation_id=f"conversation-{tenant_id}",
        awb=f"AWB-{tenant_id}",
        tenant_id=tenant_id,
        ndr_id=f"NDR-{tenant_id}",
        reason_code="CUSTOMER_NOT_REACHABLE",
        language=Language.EN,
        state=state,
        created_at=now,
        updated_at=now,
        messages=[ConversationMessage(role="agent", text="Initial message", created_at=now)],
    )
    conversations.create(record, credential_ref="credential-ref")
    return db_path, conversations, writes, workflow, record


LOCAL_DEMO_ISSUER = "dellivery-local-demo"
LOCAL_DEMO_AUDIENCE = "dellivery-ndr-agent-local-demo"


def _configure_local_demo(monkeypatch, tenant_id="tenant-a"):
    secret = secrets.token_urlsafe(48)
    monkeypatch.setenv("APP_ENV", "local_demo")
    monkeypatch.setenv("LOCAL_DEMO_ENABLED", "true")
    monkeypatch.setenv("LOCAL_DEMO_JWT_SECRET", secret)
    monkeypatch.setenv("LOCAL_DEMO_TENANT_ID", tenant_id)
    monkeypatch.setenv("API_AUTH_ISSUER", LOCAL_DEMO_ISSUER)
    monkeypatch.setenv("API_AUTH_AUDIENCE", LOCAL_DEMO_AUDIENCE)
    monkeypatch.setenv("NDR_POLLING_ENABLED", "false")
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    monkeypatch.delenv("API_AUTH_SECRET", raising=False)
    return secret


def _local_demo_token(secret, tenant_id="tenant-a", *, roles=("operator",), overrides=None):
    return _token(
        tenant_id,
        roles=list(roles),
        subject="local-demo-operator",
        secret=secret,
        issuer=LOCAL_DEMO_ISSUER,
        audience=LOCAL_DEMO_AUDIENCE,
        overrides={"token_use": "local_demo", **(overrides or {})},
    )


def _local_demo_app(db_path, conversations, writes, workflow):
    orchestrator = NDROrchestrator(conversations, writes, workflow_store=workflow)
    return create_app(
        db_path=db_path,
        orchestrator=orchestrator,
        environment="local_demo",
    )


def _due(workflow, record):
    assert workflow.make_reminder_due(record.tenant_id, record.conversation_id)
    return datetime.now(timezone.utc) + timedelta(seconds=1)


def _saved_record(conversations, record):
    loaded = conversations.get(record.conversation_id, tenant_id=record.tenant_id)
    assert loaded is not None
    return loaded[0]


def _escalation_time(job):
    value = job["escalation_due_at"]
    assert isinstance(value, str)
    return datetime.fromisoformat(value) + timedelta(seconds=1)


def _run(workflow, adapter, now, *, response_timeout=30):
    return workflow.run_reminder_cycle(
        adapter,
        initial_wait_seconds=60,
        response_timeout_seconds=response_timeout,
        lease_seconds=30,
        now=now,
    )


def test_reminder_schedule_is_durable_and_only_one_per_waiting_cycle(tmp_path):
    db_path, conversations, _, workflow, record = _create_system(tmp_path)
    assert workflow.schedule_waiting("tenant-a", record.conversation_id, 30)
    assert not workflow.schedule_waiting("tenant-a", record.conversation_id, 30)

    jobs = workflow.list_reminder_jobs("tenant-a", record.conversation_id)
    assert len(jobs) == 1
    assert jobs[0]["status"] == "pending"
    assert jobs[0]["reminder_count"] == 0
    assert jobs[0]["scheduled_at"].endswith("+00:00")
    assert jobs[0]["due_at"].endswith("+00:00")

    workflow.close()
    reopened = WorkflowStore(db_path)
    assert reopened.list_reminder_jobs("tenant-a", record.conversation_id)[0]["job_id"] == jobs[0]["job_id"]
    reopened.close()
    conversations.close()


def test_in_memory_conversation_store_shares_workflow_tables():
    conversations = ConversationStore()
    writes = WriteStore()
    orchestrator = NDROrchestrator(conversations, writes)
    now = datetime.now(timezone.utc).isoformat()
    record = ConversationRecord(
        conversation_id="memory-conversation",
        awb="AWB-memory",
        reason_code="CUSTOMER_NOT_REACHABLE",
        state=ConversationState.AWAITING_CUSTOMER,
        created_at=now,
        updated_at=now,
        messages=[ConversationMessage(role="agent", text="Hello", created_at=now)],
    )
    conversations.create(record, credential_ref="ref")

    assert orchestrator.workflow_store.schedule_waiting(
        "evaluation",
        record.conversation_id,
        10,
    )

    conversations.close()
    writes.close()


def test_customer_reply_cancels_pending_reminder_and_stale_scheduler_job(tmp_path):
    _, conversations, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    conversations.append_message(
        record.conversation_id,
        "customer",
        "Tomorrow evening",
        tenant_id="tenant-a",
    )
    adapter = FakeMessagingAdapter()

    _run(workflow, adapter, due + timedelta(seconds=2))

    job = workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]
    assert job["status"] == "cancelled"
    assert not adapter.reminder_calls
    assert [event["event_type"] for event in workflow.list_audit_events("tenant-a")] == [
        "reminder_scheduled",
        "customer_replied",
    ]


def test_reply_immediately_before_scheduler_execution_prevents_delivery(tmp_path):
    _, conversations, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    conversations.append_message(
        record.conversation_id,
        "customer",
        "Here is my response",
        tenant_id="tenant-a",
    )
    adapter = FakeMessagingAdapter()

    _run(workflow, adapter, due)

    assert not adapter.reminder_calls
    assert workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]["status"] == "cancelled"


def test_confirmed_reminder_is_sent_once_and_duplicate_scheduler_runs_are_idempotent(tmp_path):
    _, _, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    adapter = FakeMessagingAdapter()

    _run(workflow, adapter, due)
    _run(workflow, adapter, due + timedelta(seconds=1))

    jobs = workflow.list_reminder_jobs("tenant-a", record.conversation_id)
    assert len(jobs) == 1
    assert jobs[0]["status"] == "sent"
    assert jobs[0]["reminder_count"] == 1
    assert jobs[0]["escalation_status"] == "pending"
    assert len(adapter.reminder_calls) == 1
    with sqlite3.connect(workflow._db_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM conversation_messages WHERE role = 'agent' AND delivery_status = 'confirmed'"
        ).fetchone()[0] == 1


def test_duplicate_escalation_reuses_the_existing_operations_case(tmp_path):
    _, _, _, workflow, record = _create_system(tmp_path)

    first = workflow.create_escalation(
        "tenant-a",
        record.conversation_id,
        "tms_error",
        "high",
    )
    second = workflow.create_escalation(
        "tenant-a",
        record.conversation_id,
        "tms_error",
        "high",
    )

    assert first.case_id == second.case_id
    assert len(workflow.list_cases("tenant-a")) == 1
    assert [
        event["event_type"]
        for event in workflow.list_audit_events("tenant-a")
    ].count("escalation_created") == 1


def test_restart_recovers_pending_reminder_and_never_resends_uncertain_delivery(tmp_path):
    db_path, conversations, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    workflow.close()

    recovered = WorkflowStore(db_path)
    adapter = FakeMessagingAdapter([DeliveryStatus.UNCERTAIN])
    _run(recovered, adapter, due)
    _run(recovered, adapter, due + timedelta(seconds=1))

    job = recovered.list_reminder_jobs("tenant-a", record.conversation_id)[0]
    assert job["status"] == "uncertain"
    assert job["reminder_count"] == 0
    assert len(adapter.reminder_calls) == 1
    cases = recovered.list_cases("tenant-a")
    assert cases[0].escalation_reason == "reminder_delivery_uncertain"
    recovered.close()
    conversations.close()


@pytest.mark.parametrize(
    "delivery_status,expected_job_status,expected_reason",
    [
        (DeliveryStatus.FAILED, "failed", "reminder_delivery_failed"),
        (DeliveryStatus.RECORDED, "recorded", "delivery_unavailable"),
    ],
)
def test_unconfirmed_reminder_is_not_marked_sent(
    tmp_path,
    delivery_status,
    expected_job_status,
    expected_reason,
):
    _, _, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    adapter = FakeMessagingAdapter([delivery_status])

    _run(workflow, adapter, due)

    job = workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]
    assert job["status"] == expected_job_status
    assert job["reminder_count"] == 0
    assert workflow.list_cases("tenant-a")[0].escalation_reason == expected_reason


def test_expired_sending_lease_becomes_uncertain_and_is_not_replayed(tmp_path):
    _, _, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    with sqlite3.connect(workflow._db_path) as connection:
        connection.execute(
            """
            UPDATE reminder_jobs SET status = 'sending', lease_until = ?
            WHERE tenant_id = ? AND conversation_id = ?
            """,
            ((due - timedelta(seconds=1)).isoformat(), "tenant-a", record.conversation_id),
        )
        connection.commit()
    adapter = FakeMessagingAdapter()

    _run(workflow, adapter, due)

    assert workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]["status"] == "uncertain"
    assert not adapter.reminder_calls


def test_escalation_is_created_after_confirmed_reminder_response_window(tmp_path):
    _, conversations, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    adapter = FakeMessagingAdapter()
    _run(workflow, adapter, due, response_timeout=5)

    sent = workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]
    escalation_time = _escalation_time(sent)
    result = _run(workflow, adapter, escalation_time, response_timeout=5)

    case = workflow.list_cases("tenant-a")[0]
    saved = _saved_record(conversations, record)
    assert result["escalated"] == 1
    assert case.escalation_reason == "no_response"
    assert case.status == "pending"
    assert saved.state == ConversationState.ESCALATED
    assert saved.automation_paused
    assert workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]["escalation_status"] == "created"


def test_reply_after_confirmed_reminder_prevents_no_response_escalation(tmp_path):
    _, conversations, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    adapter = FakeMessagingAdapter()
    _run(workflow, adapter, due, response_timeout=2)
    sent = workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]

    conversations.append_message(
        record.conversation_id,
        "customer",
        "I can receive it",
        tenant_id="tenant-a",
    )
    _run(
        workflow,
        adapter,
        _escalation_time(sent),
        response_timeout=2,
    )

    assert workflow.list_cases("tenant-a") == []
    assert workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]["escalation_status"] == "cancelled"


def test_customer_reply_cancels_no_response_case_and_resumes_waiting_state(tmp_path):
    _, conversations, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    adapter = FakeMessagingAdapter()
    _run(workflow, adapter, due, response_timeout=1)
    sent = workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]
    _run(
        workflow,
        adapter,
        _escalation_time(sent),
        response_timeout=1,
    )

    conversations.append_message(
        record.conversation_id,
        "customer",
        "I am here now",
        tenant_id="tenant-a",
    )
    saved = _saved_record(conversations, record)
    case = workflow.get_case("tenant-a", workflow.list_cases("tenant-a", statuses=("cancelled",))[0].case_id)

    assert saved.state == ConversationState.AWAITING_CUSTOMER
    assert not saved.automation_paused
    assert case is not None and case.status == "cancelled"
    assert workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]["escalation_status"] == "cancelled"


@pytest.mark.parametrize("terminal_state", [ConversationState.RESOLVED, ConversationState.OPTED_OUT])
def test_no_escalation_after_resolution_or_opt_out(tmp_path, terminal_state):
    _, conversations, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    adapter = FakeMessagingAdapter()
    _run(workflow, adapter, due, response_timeout=1)

    loaded = _saved_record(conversations, record)
    loaded.state = terminal_state
    conversations.save(loaded)
    sent = workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]
    _run(
        workflow,
        adapter,
        _escalation_time(sent),
        response_timeout=1,
    )

    assert not workflow.list_cases("tenant-a")
    assert workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]["escalation_status"] == "cancelled"


def test_two_operators_cannot_claim_same_case_and_tenant_scope_is_enforced(tmp_path):
    db_path, _, _, workflow_a, record_a = _create_system(tmp_path, tenant_id="tenant-a")
    _, _, _, workflow_b, record_b = _create_system(tmp_path / "tenant-b", tenant_id="tenant-b")
    case_a = workflow_a.create_escalation("tenant-a", record_a.conversation_id, "no_response")
    case_b = workflow_b.create_escalation("tenant-b", record_b.conversation_id, "no_response")
    another_connection = WorkflowStore(db_path)
    barrier = threading.Barrier(2)
    results = []

    def claim(store, operator):
        barrier.wait()
        try:
            results.append(store.claim_case("tenant-a", case_a.case_id, operator).status)
        except WorkflowConflictError:
            results.append("conflict")

    one = threading.Thread(target=claim, args=(workflow_a, "operator-a"))
    two = threading.Thread(target=claim, args=(another_connection, "operator-b"))
    one.start()
    two.start()
    one.join(timeout=3)
    two.join(timeout=3)

    assert sorted(results) == ["assigned", "conflict"]
    assert workflow_a.get_case("tenant-a", case_b.case_id) is None
    assert workflow_b.get_case("tenant-b", case_b.case_id) is not None
    another_connection.close()
    workflow_b.close()


def test_human_takeover_blocks_ai_and_stale_reminder_jobs(tmp_path):
    _, conversations, writes, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    case = workflow.create_escalation("tenant-a", record.conversation_id, "customer_requested_human")
    workflow.claim_case("tenant-a", case.case_id, "operator-a")
    orchestrator = NDROrchestrator(conversations, writes, workflow_store=workflow)

    reply = orchestrator.handle_customer_message(
        record.conversation_id,
        "Please help me",
        tenant_id="tenant-a",
    )
    scheduler_result = _run(
        workflow,
        FakeMessagingAdapter(),
        datetime.now(timezone.utc) + timedelta(seconds=10),
    )

    saved = _saved_record(conversations, record)
    assert reply == []
    assert scheduler_result["reminders"] == 0
    assert saved.automation_paused
    assert saved.human_owner_id == "operator-a"
    assert workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]["status"] == "cancelled"


def test_human_takeover_cancels_a_sent_reminders_escalation_timer(tmp_path):
    _, _, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 1)
    due = _due(workflow, record)
    adapter = FakeMessagingAdapter()
    _run(workflow, adapter, due, response_timeout=2)
    job = workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]
    case = workflow.create_escalation(
        "tenant-a",
        record.conversation_id,
        "customer_requested_human",
    )
    workflow.claim_case("tenant-a", case.case_id, "operator-a")

    _run(
        workflow,
        adapter,
        _escalation_time(job),
        response_timeout=2,
    )

    assert len(workflow.list_cases("tenant-a")) == 1
    assert workflow.list_reminder_jobs("tenant-a", record.conversation_id)[0]["escalation_status"] == "cancelled"


def test_release_requires_explicit_resume_and_invalidates_old_jobs(tmp_path):
    _, conversations, _, workflow, record = _create_system(tmp_path)
    workflow.schedule_waiting("tenant-a", record.conversation_id, 60)
    case = workflow.create_escalation("tenant-a", record.conversation_id, "customer_requested_human")
    workflow.claim_case("tenant-a", case.case_id, "operator-a")

    released = workflow.release_case(
        "tenant-a",
        case.case_id,
        "operator-a",
        resume_automation=False,
        reminder_delay_seconds=60,
    )
    saved = _saved_record(conversations, record)
    assert released.status == "pending"
    assert saved.automation_paused
    assert not saved.human_owner_id

    workflow.claim_case("tenant-a", case.case_id, "operator-a")
    resumed = workflow.release_case(
        "tenant-a",
        case.case_id,
        "operator-a",
        resume_automation=True,
        reminder_delay_seconds=60,
    )
    saved = _saved_record(conversations, record)
    jobs = workflow.list_reminder_jobs("tenant-a", record.conversation_id)
    assert resumed.status == "cancelled"
    assert not saved.automation_paused
    assert saved.state == ConversationState.AWAITING_CUSTOMER
    assert saved.waiting_generation == 1
    assert jobs[0]["status"] == "cancelled"
    assert jobs[1]["cycle_id"] == 1


def test_recording_adapter_never_claims_external_delivery(tmp_path):
    _, _, _, workflow, record = _create_system(tmp_path)
    adapter = RecordingMessagingAdapter()

    status = workflow.record_initial_delivery(
        "tenant-a",
        record.conversation_id,
        "Hello",
        adapter,
    )

    assert status == DeliveryStatus.RECORDED
    assert adapter.messages[0].kind == "initial"
    with sqlite3.connect(workflow._db_path) as connection:
        assert connection.execute(
            "SELECT status FROM outbound_message_attempts WHERE kind = 'initial'"
        ).fetchone()[0] == "recorded"


def test_operator_api_requires_operator_role_and_masks_case_history(tmp_path):
    db_path, conversations, writes, workflow, record = _create_system(tmp_path)
    conversations.append_message(
        record.conversation_id,
        "customer",
        "Call me at 9876543210, I live at 22 Lakeview Street, pincode 560001",
        tenant_id="tenant-a",
    )
    case = workflow.create_escalation(
        "tenant-a",
        record.conversation_id,
        "unsupported_request",
    )
    tenant_b_record = record.model_copy(
        update={
            "conversation_id": "conversation-tenant-b",
            "tenant_id": "tenant-b",
            "awb": "AWB-tenant-b",
            "ndr_id": "NDR-tenant-b",
        }
    )
    conversations.create(tenant_b_record, credential_ref="other-ref")
    tenant_b_case = workflow.create_escalation(
        "tenant-b",
        tenant_b_record.conversation_id,
        "tms_error",
    )
    orchestrator = NDROrchestrator(conversations, writes, workflow_store=workflow)
    app = create_app(
        db_path=db_path,
        orchestrator=orchestrator,
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=EnvironmentCredentialProvider({"tenant-a": "server-key"}),
    )

    with TestClient(app) as client:
        no_role = client.get(
            "/api/ops/cases",
            headers={"Authorization": f"Bearer {_token('tenant-a')}"},
        )
        unauthorized = client.get("/api/ops/cases")
        cross_tenant = client.get(
            f"/api/ops/cases/{case.case_id}",
            headers={
                "Authorization": f"Bearer {_token('tenant-b', roles=['operator'])}"
            },
        )
        cross_tenant_case = client.get(
            f"/api/ops/cases/{tenant_b_case.case_id}",
            headers={
                "Authorization": f"Bearer {_token('tenant-a', roles=['operator'])}"
            },
        )
        tenant_a_queue = client.get(
            "/api/ops/cases",
            headers={
                "Authorization": f"Bearer {_token('tenant-a', roles=['operator'])}"
            },
        )
        tenant_b_queue = client.get(
            "/api/ops/cases",
            headers={
                "Authorization": f"Bearer {_token('tenant-b', roles=['operator'])}"
            },
        )
        allowed = client.get(
            f"/api/ops/cases/{case.case_id}",
            headers={
                "Authorization": f"Bearer {_token('tenant-a', roles=['operator'])}"
            },
        )

    assert no_role.status_code == 403
    assert unauthorized.status_code == 401
    assert cross_tenant.status_code == 404
    assert cross_tenant_case.status_code == 404
    assert [item["case_id"] for item in tenant_a_queue.json()["cases"]] == [case.case_id]
    assert [item["case_id"] for item in tenant_b_queue.json()["cases"]] == [tenant_b_case.case_id]
    assert allowed.status_code == 200
    assert "9876543210" not in allowed.text
    assert "560001" not in allowed.text
    assert "Lakeview Street" not in allowed.text


def test_local_demo_cli_token_authenticates_operator_queue(tmp_path, monkeypatch):
    _configure_local_demo(monkeypatch)
    db_path, conversations, writes, workflow, record = _create_system(tmp_path)
    case = workflow.create_escalation(
        "tenant-a",
        record.conversation_id,
        "unsupported_request",
    )
    app = _local_demo_app(db_path, conversations, writes, workflow)
    script = Path(__file__).resolve().parents[2] / "scripts" / "generate_local_demo_token.py"
    result = subprocess.run(
        [sys.executable, str(script), "--expires-in-seconds", "900"],
        check=True,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )

    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get(
            "/api/ops/cases",
            headers={"Authorization": f"Bearer {result.stdout.strip()}"},
        )
        claimed = client.post(
            f"/api/ops/cases/{case.case_id}/claim",
            headers={"Authorization": f"Bearer {result.stdout.strip()}"},
        )

    assert response.status_code == 200
    assert [item["case_id"] for item in response.json()["cases"]] == [case.case_id]
    assert claimed.status_code == 200
    assert claimed.json()["case"]["assigned_operator_id"] == "local-demo-operator"


@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": int(time.time()) - 60},
        {"iss": "wrong-issuer"},
        {"aud": "wrong-audience"},
    ],
    ids=("expired", "wrong-issuer", "wrong-audience"),
)
def test_local_demo_rejects_expired_or_mismatched_tokens(tmp_path, monkeypatch, overrides):
    secret = _configure_local_demo(monkeypatch)
    db_path, conversations, writes, workflow, _ = _create_system(tmp_path)
    app = _local_demo_app(db_path, conversations, writes, workflow)
    token = _local_demo_token(secret, overrides=overrides)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get(
            "/api/ops/cases",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 401


def test_local_demo_requires_operator_role(tmp_path, monkeypatch):
    secret = _configure_local_demo(monkeypatch)
    db_path, conversations, writes, workflow, _ = _create_system(tmp_path)
    app = _local_demo_app(db_path, conversations, writes, workflow)
    token = _local_demo_token(secret, roles=())

    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get(
            "/api/ops/cases",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 403


def test_local_demo_keeps_operator_cases_tenant_scoped(tmp_path, monkeypatch):
    secret = _configure_local_demo(monkeypatch)
    db_path, conversations, writes, workflow, record = _create_system(tmp_path)
    tenant_a_case = workflow.create_escalation(
        "tenant-a",
        record.conversation_id,
        "unsupported_request",
    )
    tenant_b_record = record.model_copy(
        update={
            "conversation_id": "conversation-tenant-b",
            "tenant_id": "tenant-b",
            "awb": "AWB-tenant-b",
            "ndr_id": "NDR-tenant-b",
        }
    )
    conversations.create(tenant_b_record, credential_ref="other-ref")
    tenant_b_case = workflow.create_escalation(
        "tenant-b",
        tenant_b_record.conversation_id,
        "tms_error",
    )
    app = _local_demo_app(db_path, conversations, writes, workflow)
    token = _local_demo_token(secret, tenant_id="tenant-a")

    with TestClient(app, base_url="http://127.0.0.1") as client:
        headers = {"Authorization": f"Bearer {token}"}
        queue = client.get("/api/ops/cases", headers=headers)
        cross_tenant = client.get(
            f"/api/ops/cases/{tenant_b_case.case_id}",
            headers=headers,
        )

    assert [item["case_id"] for item in queue.json()["cases"]] == [tenant_a_case.case_id]
    assert cross_tenant.status_code == 404


def test_local_demo_requires_opt_in_and_rejects_production_secret(monkeypatch):
    _configure_local_demo(monkeypatch)
    monkeypatch.setenv("LOCAL_DEMO_ENABLED", "false")
    with pytest.raises(ValueError, match="LOCAL_DEMO_ENABLED"):
        create_app(environment="local_demo")

    monkeypatch.setenv("LOCAL_DEMO_ENABLED", "true")
    monkeypatch.setenv("API_AUTH_SECRET", secrets.token_urlsafe(48))
    with pytest.raises(ValueError, match="API_AUTH_SECRET"):
        create_app(environment="local_demo")

    monkeypatch.delenv("API_AUTH_SECRET")
    monkeypatch.setenv("LOCAL_DEMO_JWT_SECRET", "too-short")
    with pytest.raises(ValueError, match="at least 32 bytes"):
        create_app(environment="local_demo")


def test_local_demo_rejects_non_loopback_server_binding(tmp_path, monkeypatch):
    _configure_local_demo(monkeypatch)
    db_path, conversations, writes, workflow, _ = _create_system(tmp_path)
    app = _local_demo_app(db_path, conversations, writes, workflow)

    with TestClient(app, base_url="http://0.0.0.0") as client:
        response = client.get("/health")

    assert response.status_code == 403


def test_production_does_not_accept_local_demo_token(tmp_path, monkeypatch):
    local_secret = _configure_local_demo(monkeypatch)
    production_secret = local_secret
    db_path, conversations, writes, workflow, _ = _create_system(tmp_path)
    app = create_app(
        db_path=db_path,
        orchestrator=NDROrchestrator(conversations, writes, workflow_store=workflow),
        environment="production",
        auth_secret=production_secret,
        credential_provider=EnvironmentCredentialProvider({"tenant-a": "local-demo-placeholder"}),
    )

    with TestClient(app, base_url="http://127.0.0.1") as client:
        local_demo = client.get(
            "/api/ops/cases",
            headers={"Authorization": f"Bearer {_local_demo_token(local_secret)}"},
        )
        production = client.get(
            "/api/ops/cases",
            headers={
                "Authorization": f"Bearer {_token('tenant-a', roles=['operator'], secret=production_secret, issuer=LOCAL_DEMO_ISSUER, audience=LOCAL_DEMO_AUDIENCE)}"
            },
        )

    assert local_demo.status_code == 401
    assert production.status_code == 200


def test_operator_case_action_endpoints_enforce_claim_and_record_status(tmp_path):
    db_path, conversations, writes, workflow, record = _create_system(tmp_path)
    case = workflow.create_escalation("tenant-a", record.conversation_id, "no_response")
    orchestrator = NDROrchestrator(conversations, writes, workflow_store=workflow)
    app = create_app(
        db_path=db_path,
        orchestrator=orchestrator,
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=EnvironmentCredentialProvider({"tenant-a": "server-key"}),
    )
    headers = {"Authorization": f"Bearer {_token('tenant-a', roles=['operator'])}"}

    with TestClient(app) as client:
        pending_filter = client.get(
            "/api/ops/cases?status=pending&limit=1",
            headers=headers,
        )
        claimed = client.post(f"/api/ops/cases/{case.case_id}/claim", headers=headers)
        assigned_filter = client.get(
            "/api/ops/cases?status=assigned&limit=1",
            headers=headers,
        )
        in_progress = client.patch(
            f"/api/ops/cases/{case.case_id}/status",
            json={"status": "in_progress"},
            headers=headers,
        )
        response = client.post(
            f"/api/ops/cases/{case.case_id}/responses",
            json={"text": "A human operator response"},
            headers=headers,
        )
        resolved = client.patch(
            f"/api/ops/cases/{case.case_id}/status",
            json={
                "status": "resolved",
                "resolution_outcome": "customer_guidance_provided",
            },
            headers=headers,
        )
        resolved_filter = client.get(
            "/api/ops/cases?status=resolved&limit=1",
            headers=headers,
        )
        invalid_filter = client.get(
            "/api/ops/cases?status=unknown",
            headers=headers,
        )
        invalid_transition = client.patch(
            f"/api/ops/cases/{case.case_id}/status",
            json={"status": "pending"},
            headers=headers,
        )

    assert pending_filter.status_code == 200
    assert [item["case_id"] for item in pending_filter.json()["cases"]] == [case.case_id]
    assert claimed.status_code == 200
    assert claimed.json()["case"]["status"] == "assigned"
    assert assigned_filter.status_code == 200
    assert [item["case_id"] for item in assigned_filter.json()["cases"]] == [case.case_id]
    assert in_progress.status_code == 200
    assert response.status_code == 200
    assert response.json()["delivery_status"] == "recorded"
    assert resolved.status_code == 200
    assert resolved.json()["case"]["status"] == "resolved"
    assert resolved.json()["case"]["resolution_outcome"] == "customer_guidance_provided"
    assert resolved_filter.status_code == 200
    assert [item["case_id"] for item in resolved_filter.json()["cases"]] == [case.case_id]
    assert invalid_filter.status_code == 422
    assert invalid_transition.status_code == 422


def test_wrong_order_case_is_searchable_and_exposes_conversation_history(tmp_path):
    db_path, conversations, writes, workflow, record = _create_system(tmp_path)
    conversations.append_message(
        record.conversation_id,
        "customer",
        "I received the wrong order",
        tenant_id="tenant-a",
    )
    case = workflow.create_escalation(
        "tenant-a",
        record.conversation_id,
        "customer_requested_human",
    )
    duplicate = workflow.create_escalation(
        "tenant-a",
        record.conversation_id,
        "customer_requested_human",
    )
    app = create_app(
        db_path=db_path,
        orchestrator=NDROrchestrator(conversations, writes, workflow_store=workflow),
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=EnvironmentCredentialProvider({"tenant-a": "server-key"}),
    )
    headers = {"Authorization": f"Bearer {_token('tenant-a', roles=['operator'])}"}

    with TestClient(app) as client:
        queue = client.get(
            "/api/ops/cases?status=pending&search=AWB-tenant-a",
            headers=headers,
        )
        detail = client.get(f"/api/ops/cases/{case.case_id}", headers=headers)
        cross_tenant = client.get(
            f"/api/ops/cases/{case.case_id}",
            headers={"Authorization": f"Bearer {_token('tenant-b', roles=['operator'])}"},
        )

    assert duplicate.case_id == case.case_id
    assert queue.status_code == 200
    assert queue.json()["total"] == 1
    assert queue.json()["cases"][0]["escalation_reason"] == "customer_requested_human"
    assert detail.status_code == 200
    assert detail.json()["conversation"]["messages"][-1]["text"] == "I received the wrong order"
    assert detail.json()["audit_events"][0]["event_type"] == "escalation_created"
    assert cross_tenant.status_code == 404


def test_case_queue_search_and_pagination_are_tenant_scoped(tmp_path):
    db_path, conversations, writes, workflow, record = _create_system(tmp_path)
    workflow.create_escalation("tenant-a", record.conversation_id, "unsupported_request")
    for index in (2, 3):
        extra = record.model_copy(
            update={
                "conversation_id": f"conversation-tenant-a-{index}",
                "awb": f"AWB-tenant-a-{index}",
                "ndr_id": f"NDR-tenant-a-{index}",
            }
        )
        conversations.create(extra, credential_ref="credential-ref")
        workflow.create_escalation("tenant-a", extra.conversation_id, "unsupported_request")
    other_tenant_record = record.model_copy(
        update={
            "conversation_id": "conversation-tenant-b",
            "tenant_id": "tenant-b",
            "awb": "AWB-tenant-b",
            "ndr_id": "NDR-tenant-b",
        }
    )
    conversations.create(other_tenant_record, credential_ref="other-ref")
    workflow.create_escalation("tenant-b", other_tenant_record.conversation_id, "unsupported_request")
    app = create_app(
        db_path=db_path,
        orchestrator=NDROrchestrator(conversations, writes, workflow_store=workflow),
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=EnvironmentCredentialProvider({"tenant-a": "server-key"}),
    )
    headers = {"Authorization": f"Bearer {_token('tenant-a', roles=['operator'])}"}

    with TestClient(app) as client:
        page = client.get(
            "/api/ops/cases?status=pending&limit=1&offset=1",
            headers=headers,
        )
        search = client.get(
            "/api/ops/cases?status=pending&search=AWB-tenant-a-2",
            headers=headers,
        )

    assert page.status_code == 200
    assert page.json()["total"] == 3
    assert page.json()["limit"] == 1
    assert page.json()["offset"] == 1
    assert len(page.json()["cases"]) == 1
    assert search.status_code == 200
    assert search.json()["total"] == 1
    assert search.json()["cases"][0]["awb"] == "AWB-tenant-a-2"


def test_case_assignment_internal_notes_and_resolution_outcome_are_audited(tmp_path):
    db_path, conversations, writes, workflow, record = _create_system(tmp_path)
    case = workflow.create_escalation("tenant-a", record.conversation_id, "unsupported_request")
    app = create_app(
        db_path=db_path,
        orchestrator=NDROrchestrator(conversations, writes, workflow_store=workflow),
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=EnvironmentCredentialProvider({"tenant-a": "server-key"}),
    )
    operator_a = {"Authorization": f"Bearer {_token('tenant-a', roles=['operator'], subject='operator-a')}"}
    operator_b = {"Authorization": f"Bearer {_token('tenant-a', roles=['operator'], subject='operator-b')}"}
    no_role = {"Authorization": f"Bearer {_token('tenant-a', subject='viewer')}"}

    with TestClient(app) as client:
        denied_assignment = client.post(
            f"/api/ops/cases/{case.case_id}/assign",
            json={"operator_id": "operator-b"},
            headers=no_role,
        )
        assigned = client.post(
            f"/api/ops/cases/{case.case_id}/assign",
            json={"operator_id": "operator-b"},
            headers=operator_a,
        )
        reassignment_conflict = client.post(
            f"/api/ops/cases/{case.case_id}/assign",
            json={"operator_id": "operator-a"},
            headers=operator_a,
        )
        wrong_owner_note = client.post(
            f"/api/ops/cases/{case.case_id}/notes",
            json={"text": "Private review note"},
            headers=operator_a,
        )
        note = client.post(
            f"/api/ops/cases/{case.case_id}/notes",
            json={"text": " Verified the reported order discrepancy."},
            headers=operator_b,
        )
        missing_outcome = client.patch(
            f"/api/ops/cases/{case.case_id}/status",
            json={"status": "resolved"},
            headers=operator_b,
        )
        invalid_outcome = client.patch(
            f"/api/ops/cases/{case.case_id}/status",
            json={"status": "resolved", "resolution_outcome": "delivered"},
            headers=operator_b,
        )
        started = client.patch(
            f"/api/ops/cases/{case.case_id}/status",
            json={"status": "in_progress"},
            headers=operator_b,
        )
        resolved = client.patch(
            f"/api/ops/cases/{case.case_id}/status",
            json={"status": "resolved", "resolution_outcome": "issue_resolved"},
            headers=operator_b,
        )
        detail = client.get(f"/api/ops/cases/{case.case_id}", headers=operator_b)
        cross_tenant = client.get(
            f"/api/ops/cases/{case.case_id}",
            headers={"Authorization": f"Bearer {_token('tenant-b', roles=['operator'])}"},
        )

    assert denied_assignment.status_code == 403
    assert assigned.status_code == 200
    assert assigned.json()["case"]["assigned_operator_id"] == "operator-b"
    assert reassignment_conflict.status_code == 409
    assert wrong_owner_note.status_code == 403
    assert note.status_code == 200
    assert started.status_code == 200
    assert missing_outcome.status_code == 422
    assert invalid_outcome.status_code == 422
    assert resolved.status_code == 200
    assert resolved.json()["case"]["resolution_outcome"] == "issue_resolved"
    assert resolved.json()["case"]["resolved_at"]
    assert cross_tenant.status_code == 404
    assert detail.status_code == 200
    audit = detail.json()["audit_events"]
    assignment_event = next(event for event in audit if event["event_type"] == "case_assigned")
    note_event = next(event for event in audit if event["event_type"] == "operator_note_added")
    resolution_event = next(event for event in audit if event["event_type"] == "case_resolved")
    assert assignment_event["actor_id"] == "operator-a"
    assert assignment_event["details"]["assigned_operator_id"] == "operator-b"
    assert assignment_event["created_at"]
    assert note_event["actor_id"] == "operator-b"
    assert note_event["details"]["note"] == "Verified the reported order discrepancy."
    assert note_event["created_at"]
    assert resolution_event["actor_id"] == "operator-b"
    assert resolution_event["details"]["resolution_outcome"] == "issue_resolved"
    assert resolution_event["created_at"]
    messages = workflow.get_conversation_messages("tenant-a", record.conversation_id)
    assert all(message["role"] != "operator" for message in messages)


def test_operator_response_is_recorded_with_delivery_status_and_audit(tmp_path):
    _, conversations, writes, workflow, record = _create_system(tmp_path)
    case = workflow.create_escalation("tenant-a", record.conversation_id, "no_response")
    workflow.claim_case("tenant-a", case.case_id, "operator-a")
    adapter = RecordingMessagingAdapter()
    status = workflow.record_operator_response(
        "tenant-a",
        case.case_id,
        "operator-a",
        "I can help with that.",
        adapter,
    )

    assert status == DeliveryStatus.RECORDED
    assert adapter.messages[-1].kind == "human_response"
    messages = workflow.get_conversation_messages("tenant-a", record.conversation_id)
    assert messages[-1]["role"] == "operator"
    assert messages[-1]["delivery_status"] == "recorded"
    events = [event["event_type"] for event in workflow.list_audit_events("tenant-a")]
    assert "case_claimed" in events
    assert "human_takeover" in events
    assert "case_status_updated" in events
    assert "operator_response" in events
    audit_json = json.dumps(workflow.list_audit_events("tenant-a"))
    assert "I can help with that." not in audit_json
    assert _saved_record(conversations, record).human_owner_id == "operator-a"
    writes.close()


def test_scheduler_lifecycle_starts_once_and_stops_cleanly(tmp_path):
    _, _, _, workflow, _ = _create_system(tmp_path)
    scheduler = ReminderScheduler(
        workflow,
        FakeMessagingAdapter(),
        initial_wait_seconds=60,
        response_timeout_seconds=60,
        interval_seconds=60,
    )

    async def run():
        scheduler.start()
        first = scheduler._task
        scheduler.start()
        assert scheduler._task is first
        await asyncio.sleep(0.02)
        await scheduler.stop()
        return scheduler._task

    assert asyncio.run(run()) is None


def test_app_lifecycle_configures_and_stops_durable_scheduler(tmp_path, monkeypatch):
    db_path, conversations, writes, workflow, _ = _create_system(tmp_path)
    adapter = FakeMessagingAdapter()
    orchestrator = NDROrchestrator(
        conversations,
        writes,
        workflow_store=workflow,
        messaging_adapter=adapter,
    )
    observed = []
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "true")
    monkeypatch.setenv("REMINDER_INITIAL_WAIT_SECONDS", "12")
    monkeypatch.setenv("REMINDER_RESPONSE_TIMEOUT_SECONDS", "34")
    monkeypatch.setenv("REMINDER_SCHEDULER_INTERVAL_SECONDS", "2")
    monkeypatch.setenv("REMINDER_DELIVERY_LEASE_SECONDS", "56")

    class FakeScheduler:
        def __init__(
            self,
            store,
            active_adapter,
            *,
            initial_wait_seconds,
            response_timeout_seconds,
            interval_seconds,
            lease_seconds,
        ):
            assert store is workflow
            assert active_adapter is adapter
            observed.append(
                (
                    initial_wait_seconds,
                    response_timeout_seconds,
                    interval_seconds,
                    lease_seconds,
                )
            )

        def start(self):
            observed.append("started")

        async def stop(self):
            observed.append("stopped")

    monkeypatch.setattr("app.main.ReminderScheduler", FakeScheduler)
    app = create_app(
        db_path=db_path,
        orchestrator=orchestrator,
        environment="evaluation",
    )
    with TestClient(app):
        assert observed == [(12, 34, 2, 56), "started"]

    assert observed[-1] == "stopped"

