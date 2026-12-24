"""End-to-end mocked tests for failure flows, safety, persistence, and evaluator APIs."""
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

TODAY = date(2026, 12, 24)  # Thursday; Sunday is 2026-12-27


def _make_harness(
    tmp_path,
    *,
    reason_code="CUSTOMER_NOT_REACHABLE",
    preferred_language=None,
    pincode_serviceable=True,
    post_behavior="ok",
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
            if post_behavior == "timeout":
                raise httpx.ReadTimeout("lost")
            if post_behavior == "500":
                return httpx.Response(500, json={"error": "down"})
            if post_behavior == "400":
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
    saved, _ = conv_store.get(rec.conversation_id)
    assert saved.state == ConversationState.RESOLVED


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
    saved, _ = conv_store.get(rec.conversation_id)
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
    assert "confirm" in r3[0].lower()
    assert not any(m == "POST" for m, _, _ in calls)

    orch.handle_customer_message(rec.conversation_id, "Yes")
    assert any(m == "POST" and p.endswith("/address") for m, p, _ in calls)
    assert conv_store.get(rec.conversation_id)[0].state == ConversationState.RESOLVED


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
    assert conv_store.get(rec.conversation_id)[0].state == ConversationState.COLLECTING_INFORMATION

    line = orch.handle_customer_message(
        rec.conversation_id,
        "Flat 302, Shanti Apartments",
    )
    assert "nearby landmark" in line[0]
    assert "valid 6-digit pincode" in line[0]
    landmark = orch.handle_customer_message(rec.conversation_id, "near SBI ATM")
    assert "valid 6-digit pincode" in landmark[0]
    pin = orch.handle_customer_message(rec.conversation_id, "560038")
    assert "confirm" in pin[0].lower()
    assert "Flat 302" in pin[0]
    assert "SBI ATM" in pin[0]
    assert "560038" in pin[0]
    assert not any(method == "POST" and path.endswith("/address") for method, path, _ in calls)

    success = orch.handle_customer_message(rec.conversation_id, "Yes, I confirm.")
    assert "updated" in success[0].lower()
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/address")) == 1
    assert conv_store.get(rec.conversation_id)[0].state == ConversationState.RESOLVED

    repeat = orch.handle_customer_message(rec.conversation_id, "Yes")
    assert repeat and "already been processed" in repeat[0].lower()
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/address")) == 1


def test_address_confirmation_does_not_duplicate_pincode_label(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(tmp_path, reason_code="ADDRESS_ISSUE")
    rec, _ = orch.start_conversation("AWB100", "key-1")

    replies = orch.handle_customer_message(
        rec.conversation_id,
        "Flat 302, Shanti Apartments, Landmark: SBI ATM Pincode: 560038",
    )

    assert len(replies) == 1
    assert replies[0].count("Pincode:") == 1
    assert "Landmark: SBI ATM," in replies[0]
    assert "Pincode: 560038" in replies[0]
    assert conv_store.get(rec.conversation_id)[0].state == ConversationState.AWAITING_CONFIRMATION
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


def test_address_issue_failed_writeback_does_not_claim_success(tmp_path):
    orch, conv_store, _, calls, _, _ = _make_harness(
        tmp_path, reason_code="ADDRESS_ISSUE", post_behavior="400"
    )
    rec, _ = orch.start_conversation("AWB100", "key-1")
    orch.handle_customer_message(rec.conversation_id, "Flat 302, Shanti Apartments, 560038")
    orch.handle_customer_message(rec.conversation_id, "near SBI ATM")
    reply = orch.handle_customer_message(rec.conversation_id, "Yes")

    assert "support team" in reply[0].lower()
    assert "updated" not in reply[0].lower()
    saved, _ = conv_store.get(rec.conversation_id)
    assert saved.state == ConversationState.ESCALATED
    assert saved.write_status == "failed"
    assert sum(1 for method, path, _ in calls if method == "POST" and path.endswith("/address")) == 1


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
    saved, _ = conv_store.get(rec.conversation_id)
    assert saved.state == ConversationState.ESCALATED
    assert saved.last_error == "serviceability_unknown"
    assert not any(method == "POST" and path.endswith("/address") for method, path, _ in calls)


def test_address_api_returns_new_customer_facing_message(tmp_path):
    orch, _, _, _, _, _ = _make_harness(tmp_path, reason_code="ADDRESS_ISSUE")
    app = create_app(orchestrator=orch)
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
    assert conv_store.get(rec.conversation_id)[0].state == ConversationState.RESOLVED


def test_customer_refused_confirm_rto_and_disputed_escalation(tmp_path):
    # Confirmed refusal -> RTO
    orch1, store1, _, calls1, _, _ = _make_harness(tmp_path / "r1", reason_code="CUSTOMER_REFUSED")
    rec1, _ = orch1.start_conversation("AWB100", "key-1")
    r_conf = orch1.handle_customer_message(rec1.conversation_id, "Cancel it, I don't want it")
    assert "confirm" in r_conf[0].lower()
    orch1.handle_customer_message(rec1.conversation_id, "Yes")
    assert any(m == "POST" and p.endswith("/rto") for m, p, _ in calls1)
    assert store1.get(rec1.conversation_id)[0].state == ConversationState.REFUSED

    # Disputed / never ordered -> Escalate without RTO write
    orch2, store2, _, calls2, _, _ = _make_harness(tmp_path / "r2", reason_code="CUSTOMER_REFUSED")
    rec2, _ = orch2.start_conversation("AWB100", "key-1")
    r_esc = orch2.handle_customer_message(rec2.conversation_id, "I never ordered this!")
    assert "escalated" in r_esc[0].lower()
    assert not any(m == "POST" for m, _, _ in calls2)
    assert store2.get(rec2.conversation_id)[0].state == ConversationState.ESCALATED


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
    saved, _ = conv_store.get(rec.conversation_id)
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
    assert store1.get(rec1.conversation_id)[0].state == ConversationState.CLOSED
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
    assert conv_store.get(rec.conversation_id)[0].language == Language.HI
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

    orch2 = NDROrchestrator(conv2, write2, client_factory=client_factory_2, today_fn=lambda: TODAY)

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
    saved, _ = conv_store.get(rec.conversation_id)
    assert saved.state == ConversationState.ESCALATED
    assert saved.write_status == "uncertain"
    assert len(write_store.list_uncertain()) == 1


def test_evaluator_api_contracts(tmp_path):
    orch, _, _, calls, _, _ = _make_harness(tmp_path, reason_code="CUSTOMER_NOT_REACHABLE")
    app = create_app(orchestrator=orch)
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


def test_reproduction_yes_i_confirm_preserves_reattempt_and_executes_once(tmp_path):
    orch, conv_store, write_store, calls, _, _ = _make_harness(
        tmp_path, reason_code="CUSTOMER_NOT_REACHABLE"
    )
    app = create_app(orchestrator=orch)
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

        saved_mid, _ = conv_store.get(cid)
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

        saved_end, _ = conv_store.get(cid)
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
    assert conv_store.get(rec.conversation_id)[0].state == ConversationState.AWAITING_CONFIRMATION

    orch.handle_customer_message(rec.conversation_id, affirmation)
    reattempt_posts = [c for c in calls if c[0] == "POST" and c[1].endswith("/reattempt")]
    assert len(reattempt_posts) == 1
    assert conv_store.get(rec.conversation_id)[0].state == ConversationState.RESOLVED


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
    app = create_app(orchestrator=orch)
    with TestClient(app) as client:
        resp = client.post("/api/eval/conversations", json={"awb": "DLVSAMPLE100001", "tms_api_key": "key-1"})
        assert resp.status_code == 404
