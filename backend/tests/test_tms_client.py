"""All responses are mocks. Their shapes are assumptions, not observed sandbox data."""
import json
import threading
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from app.integrations import tms_client as t


class Clock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def make(*replies, backoff_jitter=0.0, **kw):
    """Replies are (status, json|str[, headers]) or an exception; the last repeats."""
    seen, queue, clock = [], list(replies), Clock()

    def handler(request):
        seen.append(request)
        r = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(r, Exception):
            raise r
        status, body, *headers = r
        if body is None:
            args = {"content": b""}
        elif isinstance(body, str):
            args = {"text": body}
        else:
            args = {"json": body}
        return httpx.Response(status, headers=headers[0] if headers else None, **args)

    client = t.TMSClient(
        "test-key",
        "https://tms.test",
        sleep=clock.sleep,
        backoff_jitter=backoff_jitter,
        limiter=t.RateLimiter(clock=clock.time, sleep=clock.sleep),
        transport=httpx.MockTransport(handler),
        **kw,
    )
    return client, seen, clock


TIMEOUT = httpx.ReadTimeout("lost")


def test_sends_bearer_key():
    c, seen, _ = make((200, {"ok": 1}))
    c.get_shipment("A1")
    assert seen[0].headers["Authorization"] == "Bearer test-key"


def test_ndr_retrieval_and_pagination():
    c, seen, _ = make(
        (200, {"items": [{"n": 1}], "next_page": 2}),
        (200, {"items": [{"n": 2}], "next_page": None}),
    )
    assert [x["n"] for x in c.iter_ndr()] == [1, 2]
    assert [r.url.params["page"] for r in seen] == ["1", "2"]


def test_empty_page_can_be_followed_by_results():
    c, _, _ = make(
        (200, {"items": [], "next_page": 2}),
        (200, {"items": [{"ndr_id": "N1"}], "next_page": None}),
    )
    assert list(c.iter_ndr()) == [{"ndr_id": "N1"}]


def test_repeated_page_content_fails_safely():
    c, seen, _ = make(
        (200, {"items": [{"ndr_id": "N1"}], "next_page": 2}),
        (200, {"items": [{"ndr_id": "N1"}], "next_page": 3}),
    )
    with pytest.raises(t.MalformedResponseError, match="repeated page contents"):
        list(c.iter_ndr())
    assert len(seen) == 2


def test_overlapping_pages_yield_each_ndr_once():
    c, _, _ = make(
        (200, {"items": [{"ndr_id": "N1"}], "next_page": 2}),
        (200, {"items": [{"ndr_id": "N1"}, {"ndr_id": "N2"}], "next_page": None}),
    )
    assert list(c.iter_ndr()) == [{"ndr_id": "N1"}, {"ndr_id": "N2"}]


def test_pagination_loop_is_stopped():
    c, _, _ = make((200, {"items": [], "next_page": 1}))
    with pytest.raises(t.MalformedResponseError):
        list(c.iter_ndr())


@pytest.mark.parametrize(
    "payload",
    [
        {"items": [], "next_page": True},
        {"items": [], "next_page": 0},
        {"items": [], "next_page": "2"},
        {"items": []},
        {"items": [], "extra": [], "next_page": None},
    ],
)
def test_pagination_edge_cases_rejected(payload):
    c, _, _ = make((200, payload))
    with pytest.raises(t.MalformedResponseError):
        list(c.iter_ndr())


def test_pagination_explicit_items_field_and_max_pages():
    c, _, _ = make(
        (200, {"items": [{"n": 1}], "warnings": [], "next_page": 2}),
        (200, {"items": [{"n": 2}], "warnings": [], "next_page": 3}),
    )
    with pytest.raises(t.MalformedResponseError):
        list(c.iter_ndr(max_pages=1, items_field="items"))


def test_rate_limiter_waits_after_28_calls():
    c, _, clock = make((200, {}))
    for _ in range(29):
        c.get_shipment("A1")
    assert clock.sleeps == [60.0]


def test_process_clients_share_safe_rate_limiter():
    first = t.TMSClient("test-key", "https://tms.test", transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})))
    second = t.TMSClient("test-key", "https://tms.test", transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})))
    assert first.limiter is second.limiter
    assert first.limiter.limit <= 30
    first.close()
    second.close()


def test_rate_limiter_rejects_configuration_over_sandbox_limit():
    with pytest.raises(ValueError):
        t.RateLimiter(limit=31)


def test_rate_limiter_concurrency_does_not_hold_lock_during_sleep():
    limiter = t.RateLimiter(limit=2, window=0.05)
    timestamps = []
    errors = []

    def worker():
        try:
            limiter.acquire()
            timestamps.append(time.monotonic())
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=2.0)

    assert not errors
    assert len(timestamps) == 4


def test_429_honours_retry_after():
    c, seen, clock = make((429, {}, {"Retry-After": "7"}), (200, {}))
    c.get_shipment("A1")
    assert clock.sleeps == [7.0] and len(seen) == 2


def test_429_honours_http_date_retry_after():
    target = datetime.now(timezone.utc) + timedelta(seconds=12)
    header_val = format_datetime(target, usegmt=True)
    c, seen, clock = make((429, {}, {"Retry-After": header_val}), (200, {}))
    c.get_shipment("A1")
    assert len(seen) == 2
    assert len(clock.sleeps) == 1
    assert 5.0 <= clock.sleeps[0] <= 15.0


def test_excessive_retry_after_fails_without_waiting():
    c, seen, clock = make((429, {}, {"Retry-After": "3600"}))
    with pytest.raises(t.RateLimitError):
        c.get_shipment("A1")
    assert clock.sleeps == [] and len(seen) == 1


def test_500_backoff_is_bounded():
    c, seen, clock = make((500, {}), backoff_jitter=0.0)
    with pytest.raises(t.TransientError):
        c.get_shipment("A1")
    assert len(seen) == 4 and clock.sleeps == [1, 2, 4]


def test_500_backoff_default_jitter_is_bounded():
    c, seen, clock = make((500, {}), backoff_jitter=0.2)
    with pytest.raises(t.TransientError):
        c.get_shipment("A1")
    assert len(seen) == 4
    assert 1.0 <= clock.sleeps[0] <= 1.2
    assert 2.0 <= clock.sleeps[1] <= 2.4
    assert 4.0 <= clock.sleeps[2] <= 4.8


def test_retry_limit_can_be_configured_from_environment(monkeypatch):
    monkeypatch.setenv("TMS_MAX_RETRIES", "1")
    c, seen, clock = make((500, {}), backoff_jitter=0.0)
    with pytest.raises(t.TransientError):
        c.get_shipment("A1")
    assert len(seen) == 2
    assert clock.sleeps == [1]


def test_timeout_then_success():
    c, seen, _ = make(TIMEOUT, (200, {}))
    c.get_shipment("A1")
    assert len(seen) == 2


def test_key_reused_on_retry_and_deterministic():
    c, seen, _ = make((429, {}, {"Retry-After": "1"}), (200, {}))
    c.set_prepaid("A1", intent_id="e1")
    assert len({r.headers["Idempotency-Key"] for r in seen}) == 1
    assert t.idempotency_key("A1", "rto", {}, "e1") == t.idempotency_key("A1", "rto", {}, "e1")
    assert t.idempotency_key("A1", "rto", {}, "e1") != t.idempotency_key("A1", "rto", {}, "e2")


def test_idempotency_key_normalizes_whitespace():
    k1 = t.idempotency_key(" A1 ", "address", {"line1": " 12 Main St "}, " e1 ")
    k2 = t.idempotency_key("A1", "address", {"line1": "12 Main St"}, "e1")
    assert k1 == k2


def test_204_no_content_handled_for_write_and_read():
    c, seen, _ = make((204, None), (204, None))
    assert c.opt_out("A1", intent_id="e1") == {}
    assert c.get_shipment("A1") == {}
    assert len(seen) == 2


def test_lost_response_verified_by_read():
    c, seen, _ = make(TIMEOUT, (200, {"mode": "prepaid"}))
    out = c.set_prepaid("A1", intent_id="e1", applied=lambda s: s["mode"] == "prepaid")
    assert out["verified_by_read"]
    assert [r.method for r in seen] == ["POST", "GET"]


def test_lost_response_unverified_is_uncertain():
    c, _, _ = make(TIMEOUT)
    with pytest.raises(t.UncertainWriteError) as e:
        c.opt_out("A1", intent_id="e1")
    assert e.value.key == t.idempotency_key("A1", "opt-out", {}, "e1")


def test_verification_callback_exception_preserves_uncertain_write_error():
    c, _, _ = make(TIMEOUT, (200, {"unexpected": 1}))
    with pytest.raises(t.UncertainWriteError) as e:
        c.set_prepaid("A1", intent_id="e1", applied=lambda s: s["mode"] == "prepaid")
    assert e.value.key == t.idempotency_key("A1", "payment-mode", {"mode": "prepaid"}, "e1")


def test_verification_callback_false_preserves_uncertain_write_error():
    c, _, _ = make(TIMEOUT, (200, {"mode": "cod"}))
    with pytest.raises(t.UncertainWriteError) as e:
        c.set_prepaid("A1", intent_id="e1", applied=lambda s: s["mode"] == "prepaid")
    assert e.value.key == t.idempotency_key("A1", "payment-mode", {"mode": "prepaid"}, "e1")


def test_permanent_write_rejection_is_not_retried():
    c, seen, _ = make((409, {}))
    with pytest.raises(t.TMSError):
        c.confirm_rto("A1", "refused", intent_id="e1")
    assert len(seen) == 1


def test_write_server_error_is_uncertain_without_retry():
    c, seen, _ = make((500, {}))
    with pytest.raises(t.UncertainWriteError) as exc_info:
        c.opt_out("A1", intent_id="e1")
    assert exc_info.value.status == 500
    assert [request.method for request in seen] == ["POST"]


@pytest.mark.parametrize(
    "status,error_type",
    [(400, t.TMSError), (401, t.AuthError), (403, t.PermissionDeniedError), (404, t.NotFoundError)],
)
def test_permanent_errors_are_typed_and_not_retried(status, error_type):
    c, seen, _ = make((status, {}))
    with pytest.raises(error_type):
        c.list_ndr()
    assert len(seen) == 1


def test_permanent_error_not_retried():
    c, seen, _ = make((422, {}))
    with pytest.raises(t.TMSError):
        c.set_prepaid("A1", intent_id="e1")
    assert len(seen) == 1


@pytest.mark.parametrize(
    "environment,value",
    [
        ("TMS_MAX_RETRIES", "-1"),
        ("TMS_MAX_RETRIES", "11"),
        ("TMS_MAX_RETRY_AFTER_SECONDS", "inf"),
        ("TMS_BACKOFF_JITTER", "1.1"),
    ],
)
def test_retry_environment_configuration_is_validated(monkeypatch, environment, value):
    monkeypatch.setenv(environment, value)
    with pytest.raises(ValueError):
        t.TMSClient("test-key", "https://tms.test", transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})))


@pytest.mark.parametrize("body", ["<html>", [1]])
def test_malformed_read(body):
    c, _, _ = make((200, body))
    with pytest.raises(t.MalformedResponseError):
        c.list_ndr()


def test_malformed_write_response_is_uncertain():
    c, _, _ = make((200, "oops"))
    with pytest.raises(t.UncertainWriteError):
        c.set_prepaid("A1", intent_id="e1")


def test_logs_hide_awb_and_address(caplog):
    caplog.set_level("INFO")
    c, _, _ = make((429, {}), (200, {}))
    c.update_address("AWB999", "12 Secret St", "temple", "Theni", "625531", intent_id="e1")
    assert "AWB999" not in caplog.text and "Secret" not in caplog.text
    assert "test-key" not in caplog.text


def test_get_ndr_and_check_pincode():
    c, seen, _ = make((200, {"awb": "A1"}), (200, {"serviceable": True}))
    assert c.get_ndr("A1") == {"awb": "A1"}
    assert c.check_pincode(" 560001 ") == {"serviceable": True}
    assert seen[0].url.params["awb"] == "A1"
    assert seen[1].url.path == "/v1/pincodes/560001"


@pytest.mark.parametrize("bad_pin", ["", "012345", "12345", "1234567", "56000A", None])
def test_invalid_pincode_rejected_without_request(bad_pin):
    c, seen, _ = make((200, {}))
    with pytest.raises(ValueError):
        c.check_pincode(bad_pin)
    with pytest.raises(ValueError):
        c.update_address("A1", "12 Main St", "", "Bengaluru", bad_pin, intent_id="e1")
    assert seen == []


def test_update_address_sends_normalized_payload():
    c, seen, _ = make((200, {"ok": True}))
    out = c.update_address(" A1 ", " 12 Main St ", None, " Bengaluru ", " 560001 ", intent_id=" e1 ")
    assert out == {"ok": True}
    assert seen[0].url.path == "/v1/shipments/A1/address"
    assert json.loads(seen[0].content) == {
        "line1": "12 Main St",
        "landmark": "",
        "city": "Bengaluru",
        "pincode": "560001",
    }


def test_valid_reattempt_scheduling():
    c, seen, _ = make((200, {"scheduled": True}))
    out = c.schedule_reattempt(
        "A1",
        date(2026, 12, 26),
        "evening",
        note=" Call before arriving ",
        intent_id="e1",
        today=date(2026, 12, 24),
    )
    assert out == {"scheduled": True}
    assert seen[0].url.path == "/v1/shipments/A1/reattempt"
    assert json.loads(seen[0].content) == {
        "date": "2026-12-26",
        "slot": "evening",
        "note": "Call before arriving",
    }


@pytest.mark.parametrize("day", [date(2026, 12, 27), date(2026, 12, 30), date(2026, 12, 20)])
def test_bad_reattempt_date_never_sent(day):
    c, seen, _ = make((200, {}))
    with pytest.raises(ValueError):
        c.schedule_reattempt("A1", day, "morning", intent_id="e1", today=date(2026, 12, 24))
    assert seen == []


def test_input_validation_across_public_methods():
    c, seen, _ = make((200, {}))
    with pytest.raises(ValueError):
        c.list_ndr(status="invalid")
    with pytest.raises(ValueError):
        c.list_ndr(page=True)
    with pytest.raises(ValueError):
        c.list_ndr(per_page=0)
    with pytest.raises(ValueError):
        c.get_ndr("   ")
    with pytest.raises(ValueError):
        c.get_shipment("")
    with pytest.raises(ValueError):
        list(c.iter_ndr(status="unknown"))
    with pytest.raises(ValueError):
        list(c.iter_ndr(max_pages=0))
    with pytest.raises(ValueError):
        c.schedule_reattempt("A1", date(2026, 12, 24), "night", intent_id="e1", today=date(2026, 12, 24))
    with pytest.raises(ValueError):
        c.schedule_reattempt("A1", datetime(2026, 12, 24, 10, 0), "morning", intent_id="e1", today=date(2026, 12, 24))
    with pytest.raises(ValueError):
        c.update_address("A1", "   ", "", "Bengaluru", "560001", intent_id="e1")
    with pytest.raises(ValueError):
        c.confirm_rto("A1", "   ", intent_id="e1")
    with pytest.raises(ValueError):
        c.opt_out("A1", intent_id="  ")
    assert seen == []
