"""End-to-end mocked tests for failure flows, safety, persistence, and evaluator APIs."""
import base64
import hashlib
import hmac
import json
import sqlite3
import time
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agent.orchestrator import NDROrchestrator
from app.agent.prompts import confirmation_prompt
from app.agent.state_machine import ConversationStore
from app.integrations import tms_client as t
from app.integrations.write_store import WriteStore
from app.main import create_app
from app.models.conversation import ConversationState, Language
from app.services.brand_config import BrandConfigProvider
from app.services.credentials import EnvironmentCredentialProvider, InMemoryCredentialProvider
from app.services.ndr_intake import NDRIntakeStore

TODAY = date(2026, 12, 24)  # Thursday; Sunday is 2026-12-27
AUTH_SECRET = "test-auth-secret-that-is-at-least-32-bytes-long"


def _access_token(
    tenant_id,
    *,
    overrides=None,
    omit_claims=(),
    signing_secret=AUTH_SECRET,
):
    def encode(data):
        raw = json.dumps(data, separators=(",", ":"), sort_keys=True).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    header = encode({"alg": "HS256", "typ": "JWT"})
    claims_data = {
        "aud": "dellivery-ndr-agent-api",
        "exp": int(time.time()) + 600,
        "iss": "dellivery-ndr-agent",
        "sub": "test-operator",
        "tenant_id": tenant_id,
    }
    claims_data.update(overrides or {})
    for claim in omit_claims:
        claims_data.pop(claim, None)
    claims = encode(claims_data)
    signing_input = f"{header}.{claims}"
    signature = hmac.new(
        signing_secret.encode(),
        signing_input.encode("ascii"),
        hashlib.sha256,
    ).digest()
    encoded_signature = base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
    return f"{signing_input}.{encoded_signature}"


def _make_harness(
    tmp_path,
    *,
    reason_code="CUSTOMER_NOT_REACHABLE",
    preferred_language=None,
    pincode_serviceable=True,
    post_behavior="ok",
    brand_config_provider=None,
):
    db_path = tmp_path / "agent.db"
    conv_store = ConversationStore(db_path)
    write_store = WriteStore(db_path)
    calls = []

    def handler(request: httpx.Request):
        calls.append((request.method, request.url.path, request.headers.get("Idempotency-Key")))
        if request.method == "GET" and request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "ndr_id": "NDR1",
                    "awb": "AWB100",
                    "reason_code": reason_code,
                    "brand": "boAt",
                    "payment_mode": "COD",
                    "cod_amount": 899,
                    "customer": {"name": "Rohan", "preferred_language": preferred_language},
                    "address": {"city": "Bengaluru", "line1": "Old Addr"},
                },
            )
        if request.method == "GET" and request.url.path.startswith("/v1/shipments/"):
            return httpx.Response(200, json={"awb": "AWB100", "status": "ndr_open"})
        if request.method == "GET" and request.url.path.startswith("/v1/pincodes/"):
            return httpx.Response(200, json={"serviceable": pincode_serviceable})
        if request.method == "POST":
            behavior = (
                post_behavior.get(request.url.path.rsplit("/", 1)[-1], "ok")
                if isinstance(post_behavior, dict)
                else post_behavior
            )
            if behavior == "timeout":
                raise httpx.ReadTimeout("lost")
            if behavior == "500":
                return httpx.Response(500, json={"error": "down"})
            if behavior == "400":
                return httpx.Response(400, json={"error": "rejected"})
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404, json={})

    def client_factory(api_key: str) -> t.TMSClient:
        return t.TMSClient(
            api_key=api_key,
            base_url="https://tms.test",
            max_retries=1,
            backoff_jitter=0.0,
            sleep=lambda _: None,
            limiter=t.RateLimiter(clock=lambda: 0.0, sleep=lambda _: None),
            transport=httpx.MockTransport(handler),
            write_store=write_store,
        )

    orch = NDROrchestrator(
        conv_store,
        write_store,
        client_factory=client_factory,
        today_fn=lambda: TODAY,
        brand_config_provider=brand_config_provider,
    )
    return orch, conv_store, write_store, calls, db_path, client_factory


def test_customer_not_reachable_reattempt_with_confirmation(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(tmp_path, reason_code="CUSTOMER_NOT_REACHABLE")
    rec, opening = orch.start_conversation("AWB100", "key-1")
    assert len(opening) == 1
    assert rec.state == ConversationState.AWAITING_CUSTOMER

    # Customer gives date + slot -> must ask confirmation BEFORE POST /reattempt
    r1 = orch.handle_customer_message(rec.conversation_id, "Tomorrow morning please")
    assert "confirm" in r1[0].lower()
    assert not any(m == "POST" for m, _, _ in calls)

    # Confirm -> executes POST /reattempt
    r2 = orch.handle_customer_message(rec.conversation_id, "Yes")
    assert "scheduled" in r2[0].lower()
    assert any(m == "POST" and p.endswith("/reattempt") for m, p, _ in calls)
    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert saved.state == ConversationState.RESOLVED


def test_customer_unavailable_alias_collects_confirms_and_schedules_once(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path,
        reason_code="CUSTOMER_UNAVAILABLE",
    )
    record, _ = orch.start_conversation("AWB100", "key-1")

    assert record.reason_code == "CUSTOMER_NOT_REACHABLE"
    invalid_date = orch.handle_customer_message(record.conversation_id, "Sunday morning")
    assert "eligible" in invalid_date[0].lower()
    assert not any(method == "POST" for method, _, _ in calls)

    unsupported_slot = orch.handle_customer_message(
        record.conversation_id,
        "2026-12-26 overnight",
    )
    assert "slot" in unsupported_slot[0].lower()
    assert "confirm" not in unsupported_slot[0].lower()
    assert not any(method == "POST" for method, _, _ in calls)

    confirmation = orch.handle_customer_message(record.conversation_id, "2026-12-26 afternoon")
    assert "confirm" in confirmation[0].lower()
    assert not any(method == "POST" for method, _, _ in calls)

    completed = orch.handle_customer_message(record.conversation_id, "Yes")
    saved, _ = conv_store.get(record.conversation_id, tenant_id=record.tenant_id)
    assert "scheduled" in completed[0].lower()
    assert saved.state == ConversationState.RESOLVED
    assert sum(
        method == "POST" and path.endswith("/reattempt")
        for method, path, _ in calls
    ) == 1


def test_customer_unavailable_reattempt_failure_is_escalated_not_reported_success(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path,
        reason_code="CUSTOMER_UNAVAILABLE",
        post_behavior={"reattempt": "400"},
    )
    record, _ = orch.start_conversation("AWB100", "key-1")
    orch.handle_customer_message(record.conversation_id, "2026-12-26 morning")
    assert not any(method == "POST" for method, _, _ in calls)

    reply = orch.handle_customer_message(record.conversation_id, "Yes")
    saved, _ = conv_store.get(record.conversation_id, tenant_id=record.tenant_id)

    assert "scheduled" not in reply[0].lower()
    assert saved.state == ConversationState.ESCALATED
    assert saved.write_status == "failed"
    assert orch.workflow_store.list_cases(record.tenant_id)[0].escalation_reason == "tms_error"
    assert sum(
        method == "POST" and path.endswith("/reattempt")
        for method, path, _ in calls
    ) == 1


def test_tenant_brand_settings_control_name_tone_and_supported_language(tmp_path):
    provider = BrandConfigProvider.from_json(
        json.dumps(
            {
                "tenant-a": {
                    "boAt": {
                        "brand_name": "Aster",
                        "tone": "formal",
                        "allowed_actions": ["reattempt"],
                        "supported_languages": ["en"],
                        "default_language": "en",
                    }
                }
            }
        )
    )
    orch, _, _, _, _, _ = _make_harness(
        tmp_path,
        preferred_language="hi",
        brand_config_provider=provider,
    )

    record, opening = orch.start_conversation(
        "AWB100",
        "key-1",
        tenant_id="tenant-a",
    )

    assert record.brand == "boAt"
    assert record.language == Language.EN
    assert opening[0].startswith("Hello,")
    assert "Aster order" in opening[0]


def test_tenant_brand_policy_escalates_disallowed_action_without_tms_write(tmp_path):
    provider = BrandConfigProvider.from_json(
        json.dumps(
            {
                "tenant-a": {
                    "boAt": {
                        "allowed_actions": [],
                    }
                }
            }
        )
    )
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path,
        brand_config_provider=provider,
    )

    record, _ = orch.start_conversation(
        "AWB100",
        "key-1",
        tenant_id="tenant-a",
    )

    assert record.state == ConversationState.ESCALATED
    assert record.escalation_reason == "brand_policy_restriction"
    assert not any(method == "POST" for method, _, _ in calls)
    assert len(orch.workflow_store.list_cases("tenant-a")) == 1
    assert orch.workflow_store.list_cases("tenant-b") == []
    saved, _ = conv_store.get(record.conversation_id, tenant_id="tenant-a")
    assert saved.state == ConversationState.ESCALATED


def test_brand_config_isolated_per_tenant_and_rejects_bad_defaults():
    provider = BrandConfigProvider.from_json(
        json.dumps(
            {
                "tenant-a": {
                    "boAt": {
                        "allowed_actions": ["reattempt"],
                    }
                }
            }
        )
    )

    assert provider.get("tenant-a", "BOAT").allowed_actions == frozenset({"reattempt"})
    assert provider.get("tenant-b", "boAt").allowed_actions == frozenset(
        {"address_update", "reattempt", "prepaid", "rto"}
    )
    with pytest.raises(ValueError, match="default_language"):
        BrandConfigProvider.from_json(
            json.dumps(
                {
                    "tenant-a": {
                        "boAt": {
                            "supported_languages": ["hi"],
                            "default_language": "en",
                        }
                    }
                }
            )
        )


def test_initial_message_schedules_durable_reminder_without_claiming_delivery(tmp_path):
    orch, _, _, _, _, _ = _make_harness(tmp_path)

    record, opening = orch.start_conversation("AWB100", "key-1")

    jobs = orch.workflow_store.list_reminder_jobs(
        record.tenant_id,
        record.conversation_id,
    )
    outbound = orch.workflow_store._conn.execute(
        """
        SELECT kind, status FROM outbound_message_attempts
        WHERE tenant_id = ? AND conversation_id = ?
        """,
        (record.tenant_id, record.conversation_id),
    ).fetchone()
    assert len(opening) == 1
    assert len(jobs) == 1 and jobs[0]["status"] == "pending"
    assert tuple(outbound) == ("initial", "recorded")


def test_future_delivery_invalid_date_rejected_then_valid(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(tmp_path, reason_code="FUTURE_DELIVERY_REQUESTED")
    rec, _ = orch.start_conversation("AWB100", "key-1")

    # Sunday (2026-12-27) must be rejected
    r_bad = orch.handle_customer_message(rec.conversation_id, "Sunday morning")
    assert "sunday" in r_bad[0].lower() or "eligible" in r_bad[0].lower()
    assert not any(m == "POST" for m, _, _ in calls)

    # Valid Saturday (2026-12-26) + afternoon
    r_ok = orch.handle_customer_message(rec.conversation_id, "2026-12-26 afternoon")
    assert "confirm" in r_ok[0].lower()
    orch.handle_customer_message(rec.conversation_id, "Yes")
    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert saved.state == ConversationState.RESOLVED


def test_address_issue_invalid_pincode_unserviceable_and_missing_fields(tmp_path):
    # First test unserviceable pincode
    orch_un, _, _, calls_un, _, _ = _make_harness(
        tmp_path / "u", reason_code="ADDRESS_ISSUE", pincode_serviceable=False
    )
    rec_un, _ = orch_un.start_conversation("AWB100", "key-1")
    r_un = orch_un.handle_customer_message(rec_un.conversation_id, "Flat 302, Shanti Apartments, near SBI ATM, 560038")
    assert "not serviceable" in r_un[0].lower()
    assert not any(m == "POST" for m, _, _ in calls_un)

    # Now serviceable flow with 5-digit invalid pincode -> missing field -> valid confirm
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path / "s", reason_code="ADDRESS_ISSUE", pincode_serviceable=True
    )
    rec, _ = orch.start_conversation("AWB100", "key-1")

    r1 = orch.handle_customer_message(rec.conversation_id, "Flat 302, Shanti Apartments, 56003")
    assert "invalid" in r1[0].lower()

    r2 = orch.handle_customer_message(rec.conversation_id, "560038")
    assert "landmark" in r2[0].lower()

    r3 = orch.handle_customer_message(rec.conversation_id, "near SBI ATM")
    assert "date" in r3[0].lower() and "slot" in r3[0].lower()
    assert not any(m == "POST" for m, _, _ in calls)

    r4 = orch.handle_customer_message(rec.conversation_id, "2026-12-26 morning")
    assert "confirm" in r4[0].lower()
    assert "SBI ATM" in r4[0] and "560038" in r4[0]
    assert not any(m == "POST" for m, _, _ in calls)
    orch.handle_customer_message(rec.conversation_id, "Yes")
    assert any(m == "POST" and p.endswith("/address") for m, p, _ in calls)
    assert any(m == "POST" and p.endswith("/reattempt") for m, p, _ in calls)
    assert conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)[0].state == ConversationState.RESOLVED


def test_address_issue_initial_request_collects_required_fields_and_confirms(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(tmp_path, reason_code="ADDRESS_ISSUE")
    rec, opening = orch.start_conversation("AWB100", "key-1")
    assert "6-digit pincode" in opening[0]

    first = orch.handle_customer_message(
        rec.conversation_id,
        "My delivery address is incorrect. I want to update it.",
    )
    assert len(first) == 1
    assert "house/flat number and street or address line" in first[0]
    assert "nearby landmark" in first[0]
    assert "valid 6-digit pincode" in first[0]
    assert conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)[0].state == ConversationState.COLLECTING_INFORMATION

    line = orch.handle_customer_message(
        rec.conversation_id,
        "Flat 302, Shanti Apartments",
    )
    assert "nearby landmark" in line[0]
    assert "valid 6-digit pincode" in line[0]
    landmark = orch.handle_customer_message(rec.conversation_id, "near SBI ATM")
    assert "valid 6-digit pincode" in landmark[0]
    pin = orch.handle_customer_message(rec.conversation_id, "560038")
    assert "date" in pin[0].lower() and "slot" in pin[0].lower()

    details = orch.handle_customer_message(rec.conversation_id, "2026-12-26 morning")
    assert "confirm" in details[0].lower()
    assert "both actions" in details[0].lower()
    assert "Flat 302" in details[0]
    assert "SBI ATM" in details[0]
    assert "560038" in details[0]
    assert "2026-12-26" in details[0] and "morning" in details[0]
    assert not any(method == "POST" for method, _, _ in calls)

    success = orch.handle_customer_message(rec.conversation_id, "Yes, I confirm.")
    assert "address" in success[0].lower() and "re-attempt" in success[0].lower()
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/address")) == 1
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/reattempt")) == 1
    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert saved.state == ConversationState.RESOLVED
    assert saved.collected_data["write_actions"] == {
        "address": "succeeded",
        "reattempt": "succeeded",
    }

    repeat = orch.handle_customer_message(rec.conversation_id, "Yes")
    assert repeat and "already been processed" in repeat[0].lower()
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/address")) == 1
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/reattempt")) == 1


def test_address_confirmation_does_not_duplicate_pincode_label(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(tmp_path, reason_code="ADDRESS_ISSUE")
    rec, _ = orch.start_conversation("AWB100", "key-1")

    replies = orch.handle_customer_message(
        rec.conversation_id,
        "Flat 302, Shanti Apartments, Landmark: SBI ATM Pincode: 560038",
    )

    assert len(replies) == 1
    assert "date" in replies[0].lower() and "slot" in replies[0].lower()
    schedule = orch.handle_customer_message(rec.conversation_id, "2026-12-26 afternoon")
    assert schedule[0].count("Pincode:") == 1
    assert "Landmark: SBI ATM," in schedule[0]
    assert "Pincode: 560038" in schedule[0]
    assert conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)[0].state == ConversationState.AWAITING_CONFIRMATION
    assert not any(method == "POST" and path.endswith("/address") for method, path, _ in calls)


def test_address_confirmation_removes_pincode_embedded_in_line1():
    reply = confirmation_prompt(
        Language.EN,
        "address",
        {
            "line1": "Flat 302, Shanti Apartments, Pincode: 560038",
            "landmark": "SBI ATM",
            "pincode": "560038",
        },
    )

    assert reply.count("Pincode:") == 1
    assert reply.count("560038") == 1


def test_llm_request_uses_structured_context_and_persists_original_customer_message(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("OPENAI_API_KEY", "test-llm-key")
    sent_requests = []
    llm_result = {
        "intent": "schedule_reattempt",
        "language": "en",
        "confidence": 0.95,
        "extracted_date": "2026-12-25",
        "extracted_slot": "evening",
    }

    class LLMResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": json.dumps(llm_result)}}]}

    def fake_llm_post(*args, **kwargs):
        del args
        sent_requests.append(kwargs["json"])
        return LLMResponse()

    monkeypatch.setattr("app.agent.intent.httpx.post", fake_llm_post)
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path, reason_code="CUSTOMER_NOT_REACHABLE"
    )
    rec, _ = orch.start_conversation("AWB100", "key-1")
    original = (
        "Flat 12, MG Road, Landmark: SBI ATM, Pincode: 560038. Old Addr was my previous address. "
        "Door No 17, 2nd Cross, Whitefield, Next to Red Lotus Cafe. "
        "Use 12B Oak Avenue near Green Beacon Cafe. "
        "Rohan, call +91 9876543210 or rohan@example.com about AWB100; "
        "please deliver tomorrow evening."
    )

    reply = orch.handle_customer_message(rec.conversation_id, original)

    assert "confirm" in reply[0].lower()
    assert len(sent_requests) == 1
    outbound_request = sent_requests[0]
    outbound = json.dumps(outbound_request)
    user_context = json.loads(outbound_request["messages"][1]["content"])
    assert user_context == {
        "date_present": True,
        "intent": "schedule_reattempt",
        "language": "en",
        "missing_fields": [],
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "requires_confirmation": True,
        "slot": "evening",
    }
    for raw_value in (
        original,
        "Rohan",
        "9876543210",
        "rohan@example.com",
        "AWB100",
        "Flat 12",
        "MG Road",
        "SBI ATM",
        "560038",
        "Old Addr",
        "Door No 17",
        "2nd Cross",
        "Whitefield",
        "Red Lotus Cafe",
        "Next to",
        "12B Oak",
        "Oak Avenue",
        "Green Beacon Cafe",
    ):
        assert raw_value not in outbound

    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert any(message.role == "customer" and message.text == original for message in saved.messages)
    assert saved.collected_data["existing_address_line1"] == "Old Addr"
    assert not any(method == "POST" for method, _, _ in calls)


def test_conversation_persists_only_a_credential_reference(tmp_path):
    orch, _, _, _, db_path, _ = _make_harness(tmp_path)
    raw_key = "raw-evaluation-tms-key-never-store"
    rec, _ = orch.start_conversation("AWB100", raw_key)

    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(conversations)").fetchall()
    }
    saved = connection.execute(
        "SELECT tenant_id, tms_credential_ref FROM conversations WHERE conversation_id = ?",
        (rec.conversation_id,),
    ).fetchone()
    connection.close()

    assert "tms_api_key" not in columns
    assert saved["tenant_id"] == "evaluation"
    assert saved["tms_credential_ref"] != raw_key
    assert orch.credential_provider.resolve("evaluation", saved["tms_credential_ref"]) == raw_key


def test_legacy_persisted_tms_key_is_cleared_on_database_open(tmp_path):
    orch, conv_store, write_store, _, db_path, _ = _make_harness(tmp_path)
    rec, _ = orch.start_conversation("AWB100", "legacy-key-that-must-be-cleared")
    conv_store.close()
    write_store.close()

    connection = sqlite3.connect(db_path)
    connection.execute("ALTER TABLE conversations ADD COLUMN tms_api_key TEXT")
    connection.execute(
        "UPDATE conversations SET tms_api_key = ? WHERE conversation_id = ?",
        ("legacy-key-that-must-be-cleared", rec.conversation_id),
    )
    connection.commit()
    connection.close()

    migrated_store = ConversationStore(db_path)
    migrated_store.close()
    connection = sqlite3.connect(db_path)
    legacy_key = connection.execute(
        "SELECT tms_api_key FROM conversations WHERE conversation_id = ?",
        (rec.conversation_id,),
    ).fetchone()[0]
    connection.close()

    assert legacy_key is None


def test_address_issue_failed_writeback_does_not_claim_success(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path, reason_code="ADDRESS_ISSUE", post_behavior={"address": "400"}
    )
    rec, _ = orch.start_conversation("AWB100", "key-1")
    orch.handle_customer_message(rec.conversation_id, "Flat 302, Shanti Apartments, 560038")
    orch.handle_customer_message(rec.conversation_id, "near SBI ATM")
    orch.handle_customer_message(rec.conversation_id, "2026-12-26 morning")
    reply = orch.handle_customer_message(rec.conversation_id, "Yes")

    assert "support team" in reply[0].lower()
    assert "updated" not in reply[0].lower()
    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert saved.state == ConversationState.ESCALATED
    assert saved.write_status == "failed"
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/address")) == 1
    assert not any(method == "POST" and path.endswith("/reattempt") for method, path, _ in calls)


def test_address_success_then_reattempt_failure_is_partial_and_escalated(tmp_path):
    orch, conv_store, write_store, calls, _, _ = _make_harness(
        tmp_path,
        reason_code="ADDRESS_ISSUE",
        post_behavior={"reattempt": "400"},
    )
    rec, _ = orch.start_conversation("AWB100", "key-1")
    orch.handle_customer_message(
        rec.conversation_id,
        "Flat 302, Shanti Apartments, Landmark: SBI ATM, Pincode: 560038",
    )
    prompt = orch.handle_customer_message(rec.conversation_id, "2026-12-26 morning")
    assert "both actions" in prompt[0].lower()
    assert not any(method == "POST" for method, _, _ in calls)

    reply = orch.handle_customer_message(rec.conversation_id, "Yes")

    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert "address update was accepted" in reply[0].lower()
    assert saved.state == ConversationState.ESCALATED
    assert saved.escalation_reason == "partial_tms_write"
    assert saved.write_status == "partial"
    assert saved.collected_data["write_actions"] == {
        "address": "succeeded",
        "reattempt": "failed",
    }
    assert "do not submit the address update again" in saved.collected_data["operator_instruction"].lower()
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/address")) == 1
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/reattempt")) == 1
    assert write_store.get_by_intent(
        f"{rec.conversation_id}:address",
        "AWB100",
        "address",
    ).write_status == "succeeded"
    assert write_store.get_by_intent(
        f"{rec.conversation_id}:reattempt",
        "AWB100",
        "reattempt",
    ).write_status == "failed"


@pytest.mark.parametrize(
    ("post_behavior", "expected_write_status", "expected_actions", "reattempt_submitted"),
    [
        ({"address": "timeout"}, "uncertain", {"address": "uncertain"}, False),
        (
            {"reattempt": "timeout"},
            "partial",
            {"address": "succeeded", "reattempt": "uncertain"},
            True,
        ),
    ],
)
def test_combined_resolution_uncertain_write_is_never_blindly_retried(
    tmp_path,
    post_behavior,
    expected_write_status,
    expected_actions,
    reattempt_submitted,
):
    orch, conv_store, write_store, calls, _, _ = _make_harness(
        tmp_path,
        reason_code="ADDRESS_ISSUE",
        post_behavior=post_behavior,
    )
    rec, _ = orch.start_conversation("AWB100", "key-1")
    orch.handle_customer_message(
        rec.conversation_id,
        "Flat 302, Shanti Apartments, Landmark: SBI ATM, Pincode: 560038",
    )
    orch.handle_customer_message(rec.conversation_id, "2026-12-26 morning")

    first_reply = orch.handle_customer_message(rec.conversation_id, "Yes")
    repeated_reply = orch.handle_customer_message(rec.conversation_id, "Yes")

    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert "support team" in first_reply[0].lower()
    assert repeated_reply == []
    assert saved.state == ConversationState.ESCALATED
    assert saved.write_status == expected_write_status
    assert saved.collected_data["write_actions"] == expected_actions
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/address")) == 1
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/reattempt")) == int(reattempt_submitted)
    assert len(write_store.list_uncertain()) == 1


def test_address_issue_unknown_pincode_serviceability_is_not_assumed(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path, reason_code="ADDRESS_ISSUE", pincode_serviceable=None
    )
    rec, _ = orch.start_conversation("AWB100", "key-1")
    reply = orch.handle_customer_message(
        rec.conversation_id,
        "Flat 302, Shanti Apartments, near SBI ATM, 560038",
    )

    assert "support team" in reply[0].lower()
    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert saved.state == ConversationState.ESCALATED
    assert saved.last_error == "serviceability_unknown"
    assert not any(method == "POST" and path.endswith("/address") for method, path, _ in calls)


def test_pincode_tms_failure_escalates_without_exposing_error(tmp_path, monkeypatch):
    orch, conv_store, _, calls, _, _ = _make_harness(tmp_path, reason_code="ADDRESS_ISSUE")
    rec, _ = orch.start_conversation("AWB100", "key-1")

    def fail_serviceability(client, pincode):
        del client, pincode
        raise t.RateLimitError("private-upstream-detail", 429)

    monkeypatch.setattr(
        "app.agent.orchestrator.resolution.validate_and_check_pincode",
        fail_serviceability,
    )
    reply = orch.handle_customer_message(
        rec.conversation_id,
        "Flat 302, Shanti Apartments, near SBI ATM, 560038",
    )

    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert "support team" in reply[0].lower()
    assert "private-upstream-detail" not in reply[0]
    assert saved.state == ConversationState.ESCALATED
    assert saved.last_error == "RateLimitError"
    assert not any(method == "POST" for method, _, _ in calls)


def test_address_api_returns_new_customer_facing_message(tmp_path):
    orch, _, _, _, _, _ = _make_harness(tmp_path, reason_code="ADDRESS_ISSUE")
    app = create_app(orchestrator=orch, environment="evaluation")
    with TestClient(app) as client:
        created = client.post(
            "/api/eval/conversations",
            json={"awb": "AWB100", "tms_api_key": "key-1"},
        )
        assert created.status_code == 200
        cid = created.json()["conversation_id"]
        response = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "My delivery address is incorrect. I want to update it."},
        )
        assert response.status_code == 200
        messages = response.json()["messages"]
        assert len(messages) == 1
        assert "house/flat number" in messages[0]["text"].lower()


def test_cod_not_ready_prepaid_and_no_discount_promise(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(tmp_path, reason_code="COD_NOT_READY")
    rec, _ = orch.start_conversation("AWB100", "key-1")

    r_disc = orch.handle_customer_message(rec.conversation_id, "Give me 10% off discount")
    assert "cannot offer" in r_disc[0].lower()
    assert not any(m == "POST" for m, _, _ in calls)

    r_pre = orch.handle_customer_message(rec.conversation_id, "Okay send UPI payment link")
    assert "confirm" in r_pre[0].lower()
    orch.handle_customer_message(rec.conversation_id, "Yes")
    assert any(m == "POST" and p.endswith("/payment-mode") for m, p, _ in calls)
    assert conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)[0].state == ConversationState.RESOLVED


def test_customer_refused_confirm_rto_and_disputed_escalation(tmp_path):
    # Confirmed refusal -> RTO
    orch1, store1, _, calls1, _, _ = _make_harness(tmp_path / "r1", reason_code="CUSTOMER_REFUSED")
    rec1, _ = orch1.start_conversation("AWB100", "key-1")
    r_conf = orch1.handle_customer_message(rec1.conversation_id, "Cancel it, I don't want it")
    assert "confirm" in r_conf[0].lower()
    orch1.handle_customer_message(rec1.conversation_id, "Yes")
    assert any(m == "POST" and p.endswith("/rto") for m, p, _ in calls1)
    assert store1.get(rec1.conversation_id, tenant_id=rec1.tenant_id)[0].state == ConversationState.REFUSED

    # Disputed / never ordered -> Escalate without RTO write
    orch2, store2, _, calls2, _, _ = _make_harness(tmp_path / "r2", reason_code="CUSTOMER_REFUSED")
    rec2, _ = orch2.start_conversation("AWB100", "key-1")
    r_esc = orch2.handle_customer_message(rec2.conversation_id, "I never ordered this!")
    assert "escalated" in r_esc[0].lower()
    assert not any(m == "POST" for m, _, _ in calls2)
    assert store2.get(rec2.conversation_id, tenant_id=rec2.tenant_id)[0].state == ConversationState.ESCALATED
    assert orch2.workflow_store.list_cases(rec2.tenant_id)[0].escalation_reason == "customer_requested_human"


def test_wrong_order_phrase_escalates_for_human_review_without_rto(tmp_path, monkeypatch):
    monkeypatch.setenv("NDR_POLLING_ENABLED", "false")
    monkeypatch.setenv("REMINDER_SCHEDULER_ENABLED", "false")
    orch, conv_store, _, calls, db_path, _ = _make_harness(
        tmp_path,
        reason_code="CUSTOMER_REFUSED",
    )
    record, _ = orch.start_conversation("AWB100", "key-1")

    reply = orch.handle_customer_message(
        record.conversation_id,
        "I received the wrong order",
    )

    saved, _ = conv_store.get(record.conversation_id, tenant_id=record.tenant_id)
    cases = orch.workflow_store.list_cases(record.tenant_id)
    assert "escalated" in reply[0].lower()
    assert saved.state == ConversationState.ESCALATED
    assert saved.escalation_reason == "customer_requested_human"
    assert saved.pending_action is None
    assert len(cases) == 1
    assert not any(method == "POST" for method, _, _ in calls)
    app = create_app(
        db_path=db_path,
        orchestrator=orch,
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=EnvironmentCredentialProvider(
            {record.tenant_id: "server-side-test-credential"}
        ),
    )
    headers = {
        "Authorization": f"Bearer {_access_token(record.tenant_id, overrides={'roles': ['operator']})}"
    }

    with TestClient(app) as client:
        queue = client.get("/api/ops/cases?status=pending", headers=headers)
        detail = client.get(f"/api/ops/cases/{cases[0].case_id}", headers=headers)

    assert queue.status_code == 200
    assert [item["case_id"] for item in queue.json()["cases"]] == [cases[0].case_id]
    assert detail.status_code == 200
    assert detail.json()["case"]["escalation_reason"] == "customer_requested_human"
    assert detail.json()["conversation"]["messages"][-2]["text"] == "I received the wrong order"


def test_unsupported_request_creates_distinguishable_operations_case(tmp_path):
    orch, conv_store, _, _, _, _ = _make_harness(tmp_path)
    record, _ = orch.start_conversation("AWB100", "key-1")

    reply = orch.handle_customer_message(record.conversation_id, "Tell me about the weather")

    saved, _ = conv_store.get(record.conversation_id, tenant_id=record.tenant_id)
    cases = orch.workflow_store.list_cases(record.tenant_id)
    assert reply
    assert saved.escalation_reason == "unsupported_request"
    assert len(cases) == 1
    assert cases[0].escalation_reason == "unsupported_request"


@pytest.mark.parametrize(
    "stop_msg,expected_lang",
    [
        ("STOP", Language.EN),
        ("मैसेज मत भेजो रोको", Language.HI),
        ("Message mat bhejo band karo", Language.HINGLISH),
        ("நிறுத்து", Language.TA),
    ],
)
def test_stop_opt_out_multilingual_and_suppresses_future_messages(tmp_path, stop_msg, expected_lang):
    orch, conv_store, _, calls, _, _ = _make_harness(tmp_path, preferred_language=None)
    rec, _ = orch.start_conversation("AWB100", "key-1")

    r1 = orch.handle_customer_message(rec.conversation_id, stop_msg)
    assert len(r1) == 1
    assert any(m == "POST" and p.endswith("/opt-out") for m, p, _ in calls)
    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert saved.state == ConversationState.OPTED_OUT
    assert saved.language == expected_lang

    # No further automated messages or reminders allowed
    assert orch.handle_customer_message(rec.conversation_id, "hello?") == []
    assert orch.send_reminder(rec.conversation_id) == []


def test_abusive_closes_politely_and_reminders_limited_to_one(tmp_path):
    orch1, store1, _, calls1, _, _ = _make_harness(tmp_path / "a")
    rec1, _ = orch1.start_conversation("AWB100", "key-1")
    r_ab = orch1.handle_customer_message(rec1.conversation_id, "You idiots are a scam")
    assert "closing this chat politely" in r_ab[0].lower()
    assert store1.get(rec1.conversation_id, tenant_id=rec1.tenant_id)[0].state == ConversationState.CLOSED
    assert not any(m == "POST" for m, _, _ in calls1)

    # Reminder: at most 1 for silent customer
    orch2, _, _, _, _, _ = _make_harness(tmp_path / "rem")
    rec2, _ = orch2.start_conversation("AWB100", "key-1")
    assert len(orch2.send_reminder(rec2.conversation_id)) == 1
    assert orch2.send_reminder(rec2.conversation_id) == []


def test_missing_language_metadata_adapts_to_hindi_and_tamil(tmp_path):
    orch, conv_store, _, _, _, _ = _make_harness(tmp_path, preferred_language=None)
    rec, _ = orch.start_conversation("AWB100", "key-1")
    r1 = orch.handle_customer_message(rec.conversation_id, "कल सुबह डिलीवरी कर दो")
    assert conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)[0].language == Language.HI
    assert "पुष्टि" in r1[0]


def test_backend_restart_recovery_and_duplicate_write_prevention(tmp_path):
    orch1, conv1, write1, calls, db_path, client_factory = _make_harness(tmp_path)
    rec, _ = orch1.start_conversation("AWB100", "key-1")
    orch1.handle_customer_message(rec.conversation_id, "Tomorrow morning")
    conv1.close()
    write1.close()

    # Simulate fresh backend restart on same SQLite DB
    conv2 = ConversationStore(db_path)
    write2 = WriteStore(db_path)

    def client_factory_2(api_key: str) -> t.TMSClient:
        c = client_factory(api_key)
        c.write_store = write2
        return c

    orch2 = NDROrchestrator(
        conv2,
        write2,
        client_factory=client_factory_2,
        today_fn=lambda: TODAY,
        credential_provider=orch1.credential_provider,
    )

    r_done = orch2.handle_customer_message(rec.conversation_id, "Yes")
    assert "scheduled" in r_done[0].lower()
    assert sum(1 for m, p, _ in calls if m == "POST" and p.endswith("/reattempt")) == 1

    # Subsequent message in RESOLVED state must NOT send another POST
    orch2.handle_customer_message(rec.conversation_id, "Yes")
    assert sum(1 for m, p, _ in calls if m == "POST" and p.endswith("/reattempt")) == 1
    conv2.close()
    write2.close()


def test_uncertain_tms_write_escalates_without_fabricating_success(tmp_path):
    orch, conv_store, write_store, _, _, _ = _make_harness(tmp_path, post_behavior="timeout")
    rec, _ = orch.start_conversation("AWB100", "key-1")
    orch.handle_customer_message(rec.conversation_id, "Tomorrow morning")
    r_esc = orch.handle_customer_message(rec.conversation_id, "Yes")
    assert "support team" in r_esc[0].lower()
    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert saved.state == ConversationState.ESCALATED
    assert saved.write_status == "uncertain"
    assert len(write_store.list_uncertain()) == 1


def test_evaluator_api_contracts(tmp_path):
    orch, _, _, calls, _, _ = _make_harness(tmp_path, reason_code="CUSTOMER_NOT_REACHABLE")
    app = create_app(orchestrator=orch, environment="evaluation")
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}

        create_resp = client.post("/api/eval/conversations", json={"awb": "AWB100", "tms_api_key": "key-1"})
        assert create_resp.status_code == 200
        body = create_resp.json()
        assert set(body.keys()) == {"conversation_id", "messages"}
        assert len(body["messages"]) == 1 and "text" in body["messages"][0]

        cid = body["conversation_id"]
        m1 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Tomorrow evening"})
        assert m1.status_code == 200
        assert set(m1.json().keys()) == {"messages"}

        m2 = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "Yes"})
        assert m2.status_code == 200
        assert any(m == "POST" and p.endswith("/reattempt") for m, p, _ in calls)


def test_production_authentication_and_tenant_isolation(tmp_path):
    orch, _, _, _, _, _ = _make_harness(tmp_path, reason_code="CUSTOMER_NOT_REACHABLE")
    server_key = "server-side-tenant-key"
    provider = EnvironmentCredentialProvider({"tenant-a": server_key, "tenant-b": "other-key"})
    client_keys = []
    original_factory = orch._client_factory

    def tracking_factory(api_key):
        client_keys.append(api_key)
        return original_factory(api_key)

    orch._client_factory = tracking_factory
    app = create_app(
        orchestrator=orch,
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=provider,
    )
    request_body = {"awb": "AWB100", "tms_api_key": "client-supplied-key"}

    with TestClient(app) as client:
        missing = client.post("/api/eval/conversations", json=request_body)
        assert missing.status_code == 401
        assert "client-supplied-key" not in missing.text

        invalid = client.post(
            "/api/eval/conversations",
            json=request_body,
            headers={"Authorization": "Bearer invalid.token.value"},
        )
        assert invalid.status_code == 401
        assert "client-supplied-key" not in invalid.text

        invalid_body = client.post(
            "/api/eval/conversations",
            json={"awb": "", "tms_api_key": "do-not-echo-this-secret"},
            headers={"Authorization": f"Bearer {_access_token('tenant-a')}"},
        )
        assert invalid_body.status_code == 422
        assert "do-not-echo-this-secret" not in invalid_body.text

        created = client.post(
            "/api/eval/conversations",
            json=request_body,
            headers={"Authorization": f"Bearer {_access_token('tenant-a')}"},
        )
        assert created.status_code == 200
        assert set(created.json()) == {"conversation_id", "messages"}
        assert "client-supplied-key" not in created.text
        assert server_key not in created.text
        assert client_keys[0] == server_key
        conversation_id = created.json()["conversation_id"]

        cross_tenant = client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": "hello"},
            headers={"Authorization": f"Bearer {_access_token('tenant-b')}"},
        )
        assert cross_tenant.status_code == 404

        own_tenant = client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": "hello"},
            headers={"Authorization": f"Bearer {_access_token('tenant-a')}"},
        )
        assert own_tenant.status_code == 200


@pytest.mark.parametrize(
    "token",
    [
        _access_token("tenant-a", overrides={"exp": int(time.time()) - 60}),
        _access_token("tenant-a", signing_secret="incorrect-signing-secret"),
        _access_token("tenant-a", overrides={"iss": "wrong-issuer"}),
        _access_token("tenant-a", overrides={"aud": "wrong-audience"}),
        _access_token("tenant-a", omit_claims=("tenant_id",)),
    ],
    ids=("expired", "bad-signature", "wrong-issuer", "wrong-audience", "missing-tenant"),
)
def test_production_rejects_invalid_jwt_claims(tmp_path, token):
    orch, _, _, _, _, _ = _make_harness(tmp_path, reason_code="CUSTOMER_NOT_REACHABLE")
    app = create_app(
        orchestrator=orch,
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=EnvironmentCredentialProvider({"tenant-a": "server-key"}),
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/eval/conversations",
            json={"awb": "AWB100", "tms_api_key": "client-key"},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 401
    assert "client-key" not in response.text


@pytest.mark.parametrize("with_orchestrator", [False, True])
def test_production_rejects_in_memory_credential_provider(tmp_path, with_orchestrator):
    orchestrator = None
    if with_orchestrator:
        orchestrator, _, _, _, _, _ = _make_harness(tmp_path)
    app = create_app(
        db_path=tmp_path / "app.db",
        orchestrator=orchestrator,
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=InMemoryCredentialProvider(),
    )

    with pytest.raises(RuntimeError, match="In-memory TMS credentials"):
        with TestClient(app):
            pytest.fail("production must reject the in-memory credential provider")


def test_production_mode_fails_closed_without_auth_secret(tmp_path, monkeypatch):
    monkeypatch.delenv("API_AUTH_SECRET", raising=False)
    orch, _, _, _, _, _ = _make_harness(tmp_path)
    app = create_app(
        orchestrator=orch,
        environment="production",
        credential_provider=EnvironmentCredentialProvider({"tenant-a": "server-key"}),
    )

    with pytest.raises(RuntimeError, match="API_AUTH_SECRET"):
        with TestClient(app):
            pass


def test_ndr_intake_status_requires_authentication_and_is_tenant_scoped(tmp_path):
    intake_db = tmp_path / "intake-status.db"
    intake_store = NDRIntakeStore(intake_db)
    intake_store.record_event(
        "tenant-a", "NDR-A", "AWB-A", "NDR-A", "ADDRESS_ISSUE", "missing_reason_code"
    )
    intake_store.record_event(
        "tenant-a", "NDR-A2", "AWB-A2", "NDR-A2", "ADDRESS_ISSUE", "missing_reason_code"
    )
    intake_store.record_event(
        "tenant-b", "NDR-B", "AWB-B", "NDR-B", "CUSTOMER_REFUSED", "missing_awb"
    )
    intake_store.begin_poll("tenant-a")
    intake_store.complete_poll("tenant-a", 2)
    intake_store.close()

    orch, _, _, _, _, _ = _make_harness(tmp_path / "orchestrator")
    app = create_app(
        db_path=intake_db,
        orchestrator=orch,
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=EnvironmentCredentialProvider(
            {"tenant-a": "key-a", "tenant-b": "key-b"}
        ),
    )
    with TestClient(app) as client:
        unauthenticated = client.get("/api/ops/ndr-intake")
        tenant_a = client.get(
            "/api/ops/ndr-intake?limit=1",
            headers={"Authorization": f"Bearer {_access_token('tenant-a')}"},
        )
        tenant_b = client.get(
            "/api/ops/ndr-intake",
            headers={"Authorization": f"Bearer {_access_token('tenant-b')}"},
        )
        invalid_limit = client.get(
            "/api/ops/ndr-intake?limit=501",
            headers={"Authorization": f"Bearer {_access_token('tenant-a')}"},
        )

    assert unauthenticated.status_code == 401
    assert tenant_a.status_code == tenant_b.status_code == 200
    assert len(tenant_a.json()["events"]) == 1
    assert tenant_a.json()["events"][0]["tenant_id"] == "tenant-a"
    assert [event["event_id"] for event in tenant_b.json()["events"]] == ["NDR-B"]
    assert tenant_a.json()["checkpoint"]["status"] == "succeeded"
    assert tenant_a.json()["checkpoint"]["events_seen"] == 2
    assert tenant_a.json()["checkpoint"]["last_completed_at"]
    assert invalid_limit.status_code == 422
    assert "AWB-B" not in tenant_a.text
    assert "AWB-A" not in tenant_b.text


def test_ndr_intake_status_is_not_exposed_in_evaluation_mode(tmp_path):
    orch, _, _, _, _, _ = _make_harness(tmp_path)
    app = create_app(orchestrator=orch, environment="evaluation")

    with TestClient(app) as client:
        response = client.get("/api/ops/ndr-intake")

    assert response.status_code == 404
    assert "AWB100" not in response.text


def test_polling_service_uses_safe_app_startup_and_shutdown(tmp_path, monkeypatch):
    monkeypatch.setenv("NDR_POLLING_ENABLED", "true")
    monkeypatch.setenv("NDR_POLLING_INTERVAL_SECONDS", "17.5")
    orch, _, _, _, db_path, _ = _make_harness(tmp_path)
    lifecycle = []

    class FakePollingService:
        def __init__(self, store, orchestrator, provider, tenant_ids, *, interval_seconds):
            del store, orchestrator, provider
            lifecycle.append(("constructed", tuple(tenant_ids), interval_seconds))

        def start(self):
            lifecycle.append(("started",))

        async def stop(self):
            lifecycle.append(("stopped",))

    monkeypatch.setattr("app.main.NDRPollingService", FakePollingService)
    app = create_app(
        db_path=db_path,
        orchestrator=orch,
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=EnvironmentCredentialProvider({"tenant-a": "server-key"}),
    )
    with TestClient(app):
        assert lifecycle == [("constructed", ("tenant-a",), 17.5), ("started",)]

    assert lifecycle[-1] == ("stopped",)


def test_tms_credentials_are_not_echoed_in_context_errors(tmp_path, monkeypatch):
    orch, _, _, _, _, _ = _make_harness(tmp_path)
    provider = EnvironmentCredentialProvider({"tenant-a": "server-side-secret"})
    app = create_app(
        orchestrator=orch,
        environment="production",
        auth_secret=AUTH_SECRET,
        credential_provider=provider,
    )

    def fail_context(client, awb):
        del client, awb
        raise t.TMSError("server-side-secret")

    monkeypatch.setattr("app.agent.orchestrator.resolution.fetch_ndr_context", fail_context)
    with TestClient(app) as client:
        response = client.post(
            "/api/eval/conversations",
            json={"awb": "AWB100", "tms_api_key": "client-supplied-secret"},
            headers={"Authorization": f"Bearer {_access_token('tenant-a')}"},
        )

    assert response.status_code == 502
    assert "server-side-secret" not in response.text
    assert "client-supplied-secret" not in response.text


@pytest.mark.parametrize(
    "error,status,detail",
    [
        (t.AuthError("credential-secret", 401), 401, "TMS credentials rejected"),
        (t.PermissionDeniedError("private", 403), 403, "TMS permission denied"),
        (t.NotFoundError("shipment"), 404, "shipment not found"),
        (t.RateLimitError("private", 429), 429, "TMS rate limit exceeded"),
        (t.TransientError("private", 503), 503, "TMS temporarily unavailable"),
        (t.MalformedResponseError("private", 200), 502, "TMS returned an invalid response"),
    ],
)
def test_tms_failures_are_distinguished_in_safe_api_errors(
    tmp_path,
    monkeypatch,
    error,
    status,
    detail,
):
    orch, _, _, _, _, _ = _make_harness(tmp_path)

    def fail_context(client, awb):
        del client, awb
        raise error

    monkeypatch.setattr("app.agent.orchestrator.resolution.fetch_ndr_context", fail_context)
    app = create_app(orchestrator=orch, environment="evaluation")
    with TestClient(app) as client:
        response = client.post(
            "/api/eval/conversations",
            json={"awb": "AWB100", "tms_api_key": "client-secret"},
        )

    assert response.status_code == status
    assert response.json()["detail"] == detail
    assert "private" not in response.text
    assert "credential-secret" not in response.text
    assert "client-secret" not in response.text


def test_false_positive_llm_opt_out_does_not_suppress_customer(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-llm-key")

    class LLMResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "intent": "opt_out",
                                    "language": "en",
                                    "confidence": 0.99,
                                    "requires_confirmation": False,
                                }
                            )
                        }
                    }
                ]
            }

    def false_positive_llm_post(*args, **kwargs):
        del args, kwargs
        return LLMResponse()

    monkeypatch.setattr("app.agent.intent.httpx.post", false_positive_llm_post)
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path, reason_code="CUSTOMER_NOT_REACHABLE"
    )
    rec, _ = orch.start_conversation("AWB100", "key-1")

    reply = orch.handle_customer_message(
        rec.conversation_id,
        "Should I opt out? Please deliver tomorrow evening.",
    )

    saved, _ = conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)
    assert "confirm" in reply[0].lower()
    assert saved.state == ConversationState.AWAITING_CONFIRMATION
    assert not any(method == "POST" and path.endswith("/opt-out") for method, path, _ in calls)


def test_reproduction_yes_i_confirm_preserves_reattempt_and_executes_once(tmp_path):
    orch, conv_store, write_store, calls, _, _ = _make_harness(
        tmp_path, reason_code="CUSTOMER_NOT_REACHABLE"
    )
    app = create_app(orchestrator=orch, environment="evaluation")
    with TestClient(app) as client:
        create_resp = client.post(
            "/api/eval/conversations", json={"awb": "AWB100", "tms_api_key": "key-1"}
        )
        assert create_resp.status_code == 200
        cid = create_resp.json()["conversation_id"]

        r1 = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "I am not at home today. Please deliver tomorrow evening."},
        )
        assert r1.status_code == 200
        assert "confirm" in r1.json()["messages"][0]["text"].lower()

        saved_mid, _ = conv_store.get(cid, tenant_id="evaluation")
        assert saved_mid.state == ConversationState.AWAITING_CONFIRMATION
        assert saved_mid.pending_action == "reattempt"
        assert saved_mid.collected_data["date"] == "2026-12-25"
        assert saved_mid.collected_data["slot"] == "evening"
        assert not any(m == "POST" for m, _, _ in calls)

        r2 = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "Yes, I confirm."},
        )
        assert r2.status_code == 200
        reply_text = r2.json()["messages"][0]["text"].lower()
        assert "scheduled" in reply_text
        assert "address" not in reply_text

        reattempt_posts = [c for c in calls if c[0] == "POST" and c[1].endswith("/reattempt")]
        assert len(reattempt_posts) == 1

        saved_end, _ = conv_store.get(cid, tenant_id="evaluation")
        assert saved_end.state == ConversationState.RESOLVED
        assert saved_end.write_status == "succeeded"
        write_rec = write_store.get_by_intent(f"{cid}:reattempt", "AWB100", "reattempt")
        assert write_rec is not None and write_rec.write_status == "succeeded"


@pytest.mark.parametrize(
    "affirmation",
    ["Yes", "Yes, I confirm.", "Confirm", "Okay", "ஆம்", "हाँ, ठीक है"],
)
def test_awaiting_confirmation_accepts_multilingual_affirmatives(tmp_path, affirmation):
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path, reason_code="CUSTOMER_NOT_REACHABLE"
    )
    rec, _ = orch.start_conversation("AWB100", "key-1")
    orch.handle_customer_message(rec.conversation_id, "Tomorrow evening")
    assert conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)[0].state == ConversationState.AWAITING_CONFIRMATION

    orch.handle_customer_message(rec.conversation_id, affirmation)
    reattempt_posts = [c for c in calls if c[0] == "POST" and c[1].endswith("/reattempt")]
    assert len(reattempt_posts) == 1
    assert conv_store.get(rec.conversation_id, tenant_id=rec.tenant_id)[0].state == ConversationState.RESOLVED


def test_create_conversation_rejects_missing_awb_when_ndr_data_is_empty(tmp_path):
    db_path = tmp_path / "agent.db"
    conv_store = ConversationStore(db_path)
    write_store = WriteStore(db_path)

    def handler(request: httpx.Request):
        if request.method == "GET" and request.url.path == "/v1/ndr":
            return httpx.Response(200, json={"data": [], "page": 1, "per_page": 50, "total": 0, "next_page": None})
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "No such shipment"}})

    def client_factory(api_key: str) -> t.TMSClient:
        return t.TMSClient(
            api_key=api_key,
            base_url="https://tms.test",
            backoff_jitter=0.0,
            transport=httpx.MockTransport(handler),
            write_store=write_store,
        )

    orch = NDROrchestrator(conv_store, write_store, client_factory=client_factory, today_fn=lambda: TODAY)
    app = create_app(orchestrator=orch, environment="evaluation")
    with TestClient(app) as client:
        resp = client.post("/api/eval/conversations", json={"awb": "DLVSAMPLE100001", "tms_api_key": "key-1"})
        assert resp.status_code == 404


def test_resolved_conversation_followup_returns_non_empty_message_without_duplicate_write(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path, reason_code="CUSTOMER_NOT_REACHABLE"
    )
    app = create_app(orchestrator=orch, environment="evaluation")
    with TestClient(app) as client:
        create_resp = client.post(
            "/api/eval/conversations", json={"awb": "AWB100", "tms_api_key": "key-1"}
        )
        assert create_resp.status_code == 200
        cid = create_resp.json()["conversation_id"]

        client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "I am not at home today. Please deliver tomorrow evening."},
        )
        r2 = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "Yes, I confirm."},
        )
        assert r2.status_code == 200
        assert "scheduled" in r2.json()["messages"][0]["text"].lower()
        post_count_before = sum(1 for m, _, _ in calls if m == "POST")
        assert post_count_before == 1

        followup = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "My delivery address is incorrect. I want to update it."},
        )
        assert followup.status_code == 200
        msgs = followup.json()["messages"]
        assert len(msgs) == 1 and msgs[0]["text"].strip()
        assert sum(1 for m, _, _ in calls if m == "POST") == post_count_before
