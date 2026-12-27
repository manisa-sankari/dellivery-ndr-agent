"""Tests for persistent SQLite write tracking (WriteStore + TMSClient)."""
import httpx
import pytest

from app.integrations import tms_client as t
from app.integrations.write_store import WriteStore


def test_persists_pending_before_sending_request(tmp_path):
    db_path = tmp_path / "outbox.db"
    store = WriteStore(db_path)
    seen_during_request = []

    def handler(request):
        rec = store.get_by_intent("intent-1", "AWB1", "opt-out")
        seen_during_request.append((rec.write_status, rec.retry_status, rec.idempotency_key))
        return httpx.Response(200, json={"ok": True})

    client = t.TMSClient(
        "test-key",
        "https://tms.test",
        backoff_jitter=0.0,
        transport=httpx.MockTransport(handler),
        write_store=store,
    )
    out = client.opt_out("AWB1", intent_id="intent-1")
    assert out == {"ok": True}
    assert seen_during_request == [
        ("pending", "not_retried", t.idempotency_key("AWB1", "opt-out", {}, "intent-1"))
    ]

    final = store.get_by_intent("intent-1", "AWB1", "opt-out")
    assert final.write_status == "succeeded"
    assert final.retry_status == "resolved"
    store.close()


def test_succeeded_intent_does_not_resend_on_restart(tmp_path):
    db_path = tmp_path / "outbox.db"
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"ok": True})

    store1 = WriteStore(db_path)
    c1 = t.TMSClient("test-key", "https://tms.test", backoff_jitter=0.0,
                     transport=httpx.MockTransport(handler), write_store=store1)
    c1.set_prepaid("AWB1", intent_id="intent-2")
    store1.close()

    store2 = WriteStore(db_path)
    c2 = t.TMSClient("test-key", "https://tms.test", backoff_jitter=0.0,
                     transport=httpx.MockTransport(handler), write_store=store2)
    out = c2.set_prepaid("AWB1", intent_id="intent-2")
    store2.close()

    assert len(calls) == 1
    assert out["already_applied"] is True


def test_uncertain_write_blocks_duplicate_post_and_can_verify_by_read(tmp_path):
    db_path = tmp_path / "outbox.db"
    calls = []

    def timeout_handler(request):
        calls.append(request.method)
        raise httpx.ReadTimeout("lost")

    store1 = WriteStore(db_path)
    c1 = t.TMSClient("test-key", "https://tms.test", max_retries=1, backoff_jitter=0.0,
                     sleep=lambda _: None,
                     limiter=t.RateLimiter(clock=lambda: 0.0, sleep=lambda _: None),
                     transport=httpx.MockTransport(timeout_handler), write_store=store1)
    with pytest.raises(t.UncertainWriteError):
        c1.opt_out("AWB2", intent_id="intent-3")

    assert calls == ["POST"]
    rec = store1.get_by_intent("intent-3", "AWB2", "opt-out")
    assert rec.write_status == "uncertain"
    assert rec.retry_status == "exhausted"
    assert len(store1.list_uncertain()) == 1
    store1.close()

    # Restart without verification callback -> must not issue a second POST
    post_calls = []

    def second_handler(request):
        post_calls.append(request.method)
        return httpx.Response(200, json={"opted_out": True})

    store2 = WriteStore(db_path)
    c2 = t.TMSClient("test-key", "https://tms.test", backoff_jitter=0.0,
                     transport=httpx.MockTransport(second_handler), write_store=store2)
    with pytest.raises(t.UncertainWriteError):
        c2.opt_out("AWB2", intent_id="intent-3")
    assert post_calls == []

    # With applied() verification -> uses GET only, marks succeeded
    out = c2.opt_out("AWB2", intent_id="intent-3", applied=lambda s: s.get("opted_out") is True)
    assert out["verified_by_read"] is True
    assert post_calls == ["GET"]
    assert store2.get_by_intent("intent-3", "AWB2", "opt-out").write_status == "succeeded"
    store2.close()


def test_pending_outbox_entry_after_restart_is_recovered_as_uncertain(tmp_path):
    db_path = tmp_path / "outbox.db"
    key = t.idempotency_key("AWB5", "opt-out", {}, "intent-6")
    store1 = WriteStore(db_path)
    record = store1.record_pending("intent-6", "AWB5", "opt-out", key)
    assert record.created_now is True
    store1.close()

    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(200, json={"ok": True})

    store2 = WriteStore(db_path)
    client = t.TMSClient(
        "test-key",
        "https://tms.test",
        transport=httpx.MockTransport(handler),
        write_store=store2,
    )
    with pytest.raises(t.UncertainWriteError):
        client.opt_out("AWB5", intent_id="intent-6")

    recovered = store2.get_by_intent("intent-6", "AWB5", "opt-out")
    assert calls == []
    assert recovered.write_status == "uncertain"
    assert recovered.last_error == "pending_write_recovered_after_restart"
    store2.close()


def test_server_error_write_is_uncertain_and_never_blindly_retried(tmp_path):
    store = WriteStore(tmp_path / "outbox.db")
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(500, json={"error": "temporary"})

    client = t.TMSClient(
        "test-key",
        "https://tms.test",
        max_retries=3,
        transport=httpx.MockTransport(handler),
        write_store=store,
    )
    with pytest.raises(t.UncertainWriteError):
        client.opt_out("AWB4", intent_id="intent-5")

    record = store.get_by_intent("intent-5", "AWB4", "opt-out")
    assert calls == ["POST"]
    assert record.write_status == "uncertain"
    store.close()


def test_permanent_failure_records_failed_status():
    store = WriteStore(":memory:")

    def handler(request):
        return httpx.Response(422, json={"error": "invalid"})

    client = t.TMSClient("test-key", "https://tms.test", backoff_jitter=0.0,
                         transport=httpx.MockTransport(handler), write_store=store)
    with pytest.raises(t.TMSError):
        client.confirm_rto("AWB3", "refused", intent_id="intent-4")

    rec = store.get_by_intent("intent-4", "AWB3", "rto")
    assert rec.write_status == "failed"
    assert rec.retry_status == "exhausted"
    assert rec.last_error == "TMSError:422"
    store.close()
