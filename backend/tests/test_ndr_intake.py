import asyncio
import sqlite3
import threading
import time

import httpx
import pytest

from app.agent.orchestrator import NDROrchestrator
from app.agent.state_machine import ConversationStore
from app.integrations import tms_client as t
from app.integrations.write_store import WriteStore
from app.services.credentials import EnvironmentCredentialProvider
from app.services.ndr_intake import NDRIntakeStore, NDRPollingService


def _event(ndr_id, awb, reason_code="CUSTOMER_NOT_REACHABLE"):
    return {"ndr_id": ndr_id, "awb": awb, "reason_code": reason_code}


def _make_system(
    tmp_path,
    pages,
    *,
    tenants=None,
    failed_awbs=(),
    list_failures=(),
    interval_seconds=60,
    lease_seconds=300,
):
    db_path = tmp_path / "intake.db"
    conv_store = ConversationStore(db_path)
    write_store = WriteStore(db_path)
    intake_store = NDRIntakeStore(db_path)
    provider = EnvironmentCredentialProvider(tenants or {"tenant-a": "key-a"})
    calls = []
    list_failure_queue = list(list_failures)
    ndr_by_awb = {
        event["awb"]: event
        for page in pages
        for event in page
        if isinstance(event, dict) and isinstance(event.get("awb"), str)
    }

    def handler(request):
        calls.append((request.method, request.url.path, dict(request.url.params)))
        if request.method == "POST":
            raise AssertionError("NDR intake must not perform TMS writes")
        if request.url.path == "/v1/ndr" and "awb" not in request.url.params:
            if list_failure_queue:
                status = list_failure_queue.pop(0)
                return httpx.Response(status, json={"error": "mock failure"})
            page_number = int(request.url.params["page"])
            items = pages[page_number - 1] if page_number <= len(pages) else []
            next_page = page_number + 1 if page_number < len(pages) else None
            return httpx.Response(200, json={"items": items, "next_page": next_page})
        if request.url.path == "/v1/ndr":
            awb = request.url.params["awb"]
            if awb in failed_awbs:
                return httpx.Response(503, json={"error": "temporary"})
            event = ndr_by_awb.get(awb)
            if event is None:
                return httpx.Response(404, json={})
            return httpx.Response(
                200,
                json={
                    **event,
                    "payment_mode": "COD",
                    "brand": "Test",
                    "city": "Bengaluru",
                },
            )
        if request.url.path.startswith("/v1/shipments/"):
            awb = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"awb": awb, "status": "ndr_open"})
        return httpx.Response(404, json={})

    def client_factory(api_key):
        return t.TMSClient(
            api_key=api_key,
            base_url="https://tms.test",
            max_retries=0,
            limiter=t.RateLimiter(clock=lambda: 0.0, sleep=lambda _: None),
            transport=httpx.MockTransport(handler),
        )

    orchestrator = NDROrchestrator(
        conv_store,
        write_store,
        client_factory=client_factory,
        credential_provider=provider,
    )
    service = NDRPollingService(
        intake_store,
        orchestrator,
        provider,
        provider.tenant_ids,
        client_factory=client_factory,
        interval_seconds=interval_seconds,
        processing_lease_seconds=lease_seconds,
    )
    return service, intake_store, conv_store, write_store, db_path, calls, handler


def _conversation_count(db_path):
    with sqlite3.connect(db_path) as connection:
        return connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]


def test_poller_discovers_ndrs_across_multiple_pages(tmp_path):
    pages = [
        [_event("NDR-1", "AWB-1")],
        [_event("NDR-2", "AWB-2", "ADDRESS_ISSUE")],
    ]
    service, store, _, _, _, calls, _ = _make_system(tmp_path, pages)

    assert service.poll_once() is True
    records = store.list_events("tenant-a")
    checkpoint = store.get_checkpoint("tenant-a")

    assert [record.status for record in records] == ["processed", "processed"]
    assert {record.ndr_id for record in records} == {"NDR-1", "NDR-2"}
    assert checkpoint.status == "succeeded"
    assert checkpoint.events_seen == 2
    assert sum(1 for method, path, _ in calls if method == "GET" and path == "/v1/ndr") >= 4
    assert all(method == "GET" for method, _, _ in calls)
    assert _conversation_count(tmp_path / "intake.db") == 2


def test_duplicate_events_and_overlapping_polls_create_one_conversation(tmp_path):
    pages = [
        [_event("NDR-1", "AWB-1"), _event("NDR-2", "AWB-2")],
        [_event("NDR-2", "AWB-2"), _event("NDR-3", "AWB-3")],
    ]
    service, store, _, _, db_path, _, _ = _make_system(tmp_path, pages)

    service.poll_once()
    service.poll_once()

    records = store.list_events("tenant-a")
    assert len(records) == 3
    assert all(record.status == "processed" and record.attempts == 1 for record in records)
    assert _conversation_count(db_path) == 3


def test_restart_reuses_checkpoint_and_recovers_expired_processing_record(tmp_path):
    page = [_event("NDR-1", "AWB-1")]
    service, store, conv_store, write_store, db_path, _, _ = _make_system(
        tmp_path, [page], lease_seconds=0.01
    )
    assert service.poll_once()
    previous_checkpoint = store.get_checkpoint("tenant-a")
    store.close()
    conv_store.close()
    write_store.close()

    reopened = NDRIntakeStore(db_path)
    pending = reopened.record_event(
        "tenant-a", "NDR-2", "AWB-2", "NDR-2", "CUSTOMER_NOT_REACHABLE"
    )
    assert reopened.claim_event("tenant-a", pending.event_id, lease_seconds=0.01)
    time.sleep(0.02)
    assert reopened.recover_expired() == 1
    assert reopened.get_event("tenant-a", "NDR-2").status == "pending"

    new_service, _, new_conv, new_write, _, _, _ = _make_system(tmp_path, [page], lease_seconds=0.01)
    new_service.poll_once()
    assert _conversation_count(db_path) == 1
    checkpoint = new_service.store.get_checkpoint("tenant-a")
    assert checkpoint.last_completed_at >= previous_checkpoint.last_completed_at
    assert new_service.store.get_event("tenant-a", "NDR-1").attempts == 1

    reopened.close()
    new_service.store.close()
    new_conv.close()
    new_write.close()


def test_restart_after_conversation_creation_does_not_create_duplicate(tmp_path):
    event = _event("NDR-crash", "AWB-crash")
    service, store, conv_store, write_store, db_path, _, _ = _make_system(
        tmp_path, [[event]], lease_seconds=0.01
    )
    intake_event = store.record_event(
        "tenant-a",
        "NDR-crash",
        "AWB-crash",
        "NDR-crash",
        "CUSTOMER_NOT_REACHABLE",
    )
    assert store.claim_event("tenant-a", intake_event.event_id, lease_seconds=0.01)

    conversation, _ = service.orchestrator.start_conversation(
        "AWB-crash",
        "key-a",
        tenant_id="tenant-a",
        expected_ndr_id="NDR-crash",
        expected_reason_code="CUSTOMER_NOT_REACHABLE",
    )
    assert store.get_event("tenant-a", "NDR-crash").status == "processing"
    time.sleep(0.02)

    service.poll_once()

    recovered = store.get_event("tenant-a", "NDR-crash")
    assert recovered.status == "processed"
    assert recovered.conversation_id == conversation.conversation_id
    assert _conversation_count(db_path) == 1
    store.close()
    conv_store.close()
    write_store.close()


def test_temporary_tms_failure_keeps_checkpoint_retryable(tmp_path):
    service, store, _, _, _, _, _ = _make_system(
        tmp_path,
        [[_event("NDR-1", "AWB-1")]],
        list_failures=[503],
    )

    assert service.poll_once()
    failed_checkpoint = store.get_checkpoint("tenant-a")
    assert failed_checkpoint.status == "failed"
    assert failed_checkpoint.last_completed_at is None
    assert failed_checkpoint.last_error == "TransientError"

    assert service.poll_once()
    recovered_checkpoint = store.get_checkpoint("tenant-a")
    assert recovered_checkpoint.status == "succeeded"
    assert recovered_checkpoint.last_completed_at is not None
    assert store.get_event("tenant-a", "NDR-1").status == "processed"


def test_invalid_or_incomplete_events_are_persisted_without_conversations(tmp_path):
    page = [
        {"ndr_id": "NDR-no-awb", "reason_code": "ADDRESS_ISSUE"},
        {"id": "event-no-ndr", "awb": "AWB-no-ndr", "reason_code": "CUSTOMER_REFUSED"},
        _event("NDR-unsupported", "AWB-unsupported", "SOMETHING_ELSE"),
    ]
    service, store, _, _, db_path, _, _ = _make_system(tmp_path, [page])

    service.poll_once()

    records = store.list_events("tenant-a")
    assert {record.last_error for record in records} == {
        "missing_awb",
        "missing_ndr_id",
        "unsupported_reason_code",
    }
    assert all(record.status == "invalid" for record in records)
    assert _conversation_count(db_path) == 0


@pytest.mark.parametrize(
    "reason_code",
    [
        "CUSTOMER_NOT_REACHABLE",
        "ADDRESS_ISSUE",
        "FUTURE_DELIVERY_REQUESTED",
        "CUSTOMER_REFUSED",
        "COD_NOT_READY",
    ],
)
def test_existing_supported_reason_codes_remain_accepted(reason_code):
    event_id, awb, ndr_id, normalized, error = NDRPollingService._event_identity(
        _event("NDR-supported", "AWB-supported", reason_code)
    )

    assert event_id == ndr_id
    assert awb == "AWB-supported"
    assert normalized == reason_code
    assert error is None


def test_customer_unavailable_alias_uses_customer_not_reachable_workflow(tmp_path):
    event = _event("NDR-unavailable", "AWB-unavailable", "CUSTOMER_UNAVAILABLE")
    service, intake, conversations, _, db_path, _, _ = _make_system(tmp_path, [[event]])

    service.poll_once()

    intake_event = intake.get_event("tenant-a", "NDR-unavailable")
    assert intake_event.status == "processed"
    assert intake_event.reason_code == "CUSTOMER_NOT_REACHABLE"
    loaded = conversations.get(intake_event.conversation_id, tenant_id="tenant-a")
    assert loaded is not None
    assert loaded[0].reason_code == "CUSTOMER_NOT_REACHABLE"
    assert "preferred date" in loaded[0].messages[0].text
    assert _conversation_count(db_path) == 1


def test_reattempt_request_is_not_accepted_as_an_intake_reason():
    _, _, _, _, error = NDRPollingService._event_identity(
        _event("NDR-reattempt-intent", "AWB-reattempt-intent", "REATTEMPT_REQUEST")
    )

    assert error == "unsupported_reason_code"


def test_one_event_failure_does_not_stop_later_events(tmp_path):
    pages = [[_event("NDR-bad", "AWB-bad"), _event("NDR-good", "AWB-good")]]
    failed_awbs = {"AWB-bad"}
    service, store, _, _, db_path, _, _ = _make_system(
        tmp_path, pages, failed_awbs=failed_awbs
    )

    service.poll_once()

    bad = store.get_event("tenant-a", "NDR-bad")
    good = store.get_event("tenant-a", "NDR-good")
    assert bad.status == "failed" and bad.last_error == "TransientError"
    assert good.status == "processed"
    assert _conversation_count(db_path) == 1
    assert store.get_checkpoint("tenant-a").status == "succeeded"

    failed_awbs.clear()
    service.poll_once()
    assert store.get_event("tenant-a", "NDR-bad").status == "processed"
    assert store.get_event("tenant-a", "NDR-bad").attempts == 2
    assert _conversation_count(db_path) == 2


def test_same_ndr_id_is_deduplicated_per_tenant(tmp_path):
    event = _event("NDR-shared", "AWB-shared")
    tenants = {"tenant-a": "key-a", "tenant-b": "key-b"}
    service, store, _, _, db_path, _, _ = _make_system(
        tmp_path, [[event]], tenants=tenants
    )

    service.poll_once()

    assert [record.status for record in store.list_events("tenant-a")] == ["processed"]
    assert [record.status for record in store.list_events("tenant-b")] == ["processed"]
    assert _conversation_count(db_path) == 2


def test_concurrent_poll_attempt_does_not_overlap(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    service, _, _, _, _, _, handler = _make_system(
        tmp_path, [[_event("NDR-1", "AWB-1")]]
    )

    def blocked_handler(request):
        if request.url.path == "/v1/ndr" and "awb" not in request.url.params:
            entered.set()
            release.wait(timeout=2)
        return handler(request)

    service.client_factory = lambda api_key: t.TMSClient(
        api_key=api_key,
        base_url="https://tms.test",
        max_retries=0,
        limiter=t.RateLimiter(clock=lambda: 0.0, sleep=lambda _: None),
        transport=httpx.MockTransport(blocked_handler),
    )
    thread = threading.Thread(target=service.poll_once)
    thread.start()
    assert entered.wait(timeout=1)
    assert service.poll_once() is False
    release.set()
    thread.join(timeout=3)
    assert not thread.is_alive()


def test_polling_interval_and_shutdown(tmp_path):
    service, store, conv_store, write_store, _, _, _ = _make_system(
        tmp_path, [[]], interval_seconds=60
    )
    poll_count = 0

    def count_poll():
        nonlocal poll_count
        poll_count += 1
        return True

    service.poll_once = count_poll

    async def run_worker():
        service.start()
        first_task = service._task
        service.start()
        assert service._task is first_task
        await asyncio.sleep(0.03)
        await service.stop()
        return poll_count

    assert asyncio.run(run_worker()) == 1
    time.sleep(0.02)
    assert poll_count == 1
    store.close()
    conv_store.close()
    write_store.close()
