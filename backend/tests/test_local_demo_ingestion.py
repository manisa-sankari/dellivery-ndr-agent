import json
import sqlite3

import pytest

from app.agent.state_machine import ConversationStore
from app.models.conversation import ConversationRecord
from app.services.local_demo_ingestion import (
    IngestionSafetyError,
    LOCAL_DEMO_TENANT_ID,
    LocalDemoTMSClient,
    PROTECTED_EVALUATION_SOURCE,
    run_ingestion,
)


def _event(
    ndr_id="NDR-demo-1",
    awb="AWB-demo-1",
    reason_code="CUSTOMER_NOT_REACHABLE",
):
    return {
        "ndr_id": ndr_id,
        "awb": awb,
        "brand": "Demo",
        "reason_code": reason_code,
        "payment_mode": "COD",
        "customer": {"name": "Demo Customer", "preferred_language": "en"},
        "address": {"line1": "1 Demo Road", "city": "Bengaluru"},
        "attempt_no": 1,
        "attempted_at": "2026-01-01T10:00:00+05:30",
    }


def _write_source(path, records):
    path.write_text(
        "".join(json.dumps(record) + "\n" for record in records),
        encoding="utf-8",
    )
    return path


def _count(path, table):
    with sqlite3.connect(path) as connection:
        return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_dry_run_does_not_create_or_modify_database_or_source(tmp_path):
    source = _write_source(tmp_path / "events.jsonl", [_event()])
    database = tmp_path / "ndr_local_demo.db"
    original_source = source.read_bytes()

    report = run_ingestion(source_path=source, database_path=database)

    assert report.dry_run
    assert report.source_records == 1
    assert report.valid_records == 1
    assert report.intake_events_created == 1
    assert report.conversations_created == 1
    assert report.counts_after["workflow_audit_events"] == 2
    assert not database.exists()
    assert source.read_bytes() == original_source


def test_apply_is_idempotent_for_intake_events_and_conversations(tmp_path):
    source = _write_source(
        tmp_path / "events.jsonl",
        [_event("NDR-demo-1", "AWB-demo-1"), _event("NDR-demo-2", "AWB-demo-2")],
    )
    database = tmp_path / "ndr_local_demo.db"

    first = run_ingestion(source_path=source, database_path=database, apply=True)
    second = run_ingestion(source_path=source, database_path=database, apply=True)

    assert first.intake_events_created == 2
    assert first.intake_events_processed == 2
    assert first.conversations_created == 2
    assert first.operations_cases_created == 0
    assert second.duplicate_records_skipped == 2
    assert second.intake_events_created == 0
    assert second.intake_events_processed == 0
    assert second.conversations_created == 0
    assert _count(database, "ndr_intake_events") == 2
    assert _count(database, "conversations") == 2
    assert _count(database, "operations_cases") == 0
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT DISTINCT status FROM outbound_message_attempts"
        ).fetchall() == [("recorded",)]
        assert connection.execute(
            "SELECT DISTINCT delivery_status FROM conversation_messages"
        ).fetchall() == [("recorded",)]
        assert connection.execute(
            "SELECT DISTINCT state FROM conversations"
        ).fetchall() == [("AWAITING_CUSTOMER",)]
    dry_run_after_apply = run_ingestion(source_path=source, database_path=database)
    assert dry_run_after_apply.duplicate_records_skipped == 2
    assert dry_run_after_apply.counts_after == dry_run_after_apply.counts_before


def test_existing_validation_persists_invalid_events_without_conversations(tmp_path):
    source = _write_source(
        tmp_path / "events.jsonl",
        [
            _event(),
            {"ndr_id": "NDR-missing-awb", "reason_code": "ADDRESS_ISSUE"},
            _event("NDR-unsupported", "AWB-unsupported", "UNKNOWN_REASON"),
        ],
    )
    database = tmp_path / "ndr_local_demo.db"

    report = run_ingestion(source_path=source, database_path=database, apply=True)

    assert report.valid_records == 1
    assert report.rejected_records == 2
    assert report.rejected_by_reason == {
        "missing_awb": 1,
        "unsupported_reason_code": 1,
    }
    assert report.intake_events_created == 3
    assert report.conversations_created == 1
    assert _count(database, "ndr_intake_events") == 3
    assert _count(database, "conversations") == 1
    with sqlite3.connect(database) as connection:
        statuses = dict(
            connection.execute(
                "SELECT status, COUNT(*) FROM ndr_intake_events GROUP BY status"
            )
        )
    assert statuses == {"invalid": 2, "processed": 1}


def test_refuses_a_database_with_other_tenant_records_without_mutating_it(tmp_path):
    database = tmp_path / "target.db"
    store = ConversationStore(database)
    record = ConversationRecord(
        conversation_id="evaluation-conversation",
        awb="AWB-evaluation",
        tenant_id="evaluation",
        ndr_id="NDR-evaluation",
        reason_code="CUSTOMER_NOT_REACHABLE",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )
    store.create(record, credential_ref="evaluation-ref")
    store.close()
    before = database.read_bytes()
    source = _write_source(tmp_path / "events.jsonl", [_event()])

    with pytest.raises(IngestionSafetyError, match="non-local-demo"):
        run_ingestion(source_path=source, database_path=database, apply=True)

    assert database.read_bytes() == before
    assert _count(database, "conversations") == 1
    with sqlite3.connect(database) as connection:
        tenants = connection.execute(
            "SELECT DISTINCT tenant_id FROM conversations"
        ).fetchall()
    assert tenants == [("evaluation",)]


def test_refuses_the_evaluation_conversation_dataset(tmp_path):
    database = tmp_path / "ndr_local_demo.db"

    with pytest.raises(IngestionSafetyError, match="evaluation dataset"):
        run_ingestion(
            source_path=PROTECTED_EVALUATION_SOURCE,
            database_path=database,
            apply=True,
        )

    assert not database.exists()


def test_pipeline_failures_are_reported_and_do_not_create_conversations(tmp_path):
    malformed_context = _event()
    del malformed_context["payment_mode"]
    source = _write_source(tmp_path / "events.jsonl", [malformed_context])
    database = tmp_path / "ndr_local_demo.db"

    report = run_ingestion(source_path=source, database_path=database, apply=True)

    assert not report.succeeded
    assert report.intake_events_created == 1
    assert report.failed_records == 1
    assert report.failed_by_reason == {"MalformedResponseError": 1}
    assert report.conversations_created == 0
    assert _count(database, "operations_cases") == 0


def test_local_demo_adapter_fails_closed_for_network_and_write_calls():
    client = LocalDemoTMSClient((_event(),))

    with pytest.raises(RuntimeError, match="network access is disabled"):
        client._request("GET", "/unexpected")
    with pytest.raises(RuntimeError, match="TMS writes are disabled"):
        client.set_prepaid("AWB-demo-1", intent_id="local-demo-test")


def test_demo_ingestion_uses_only_the_dedicated_tenant(tmp_path):
    source = _write_source(tmp_path / "events.jsonl", [_event()])
    database = tmp_path / "ndr_local_demo.db"

    run_ingestion(source_path=source, database_path=database, apply=True)

    with sqlite3.connect(database) as connection:
        event_tenants = {
            row[0] for row in connection.execute("SELECT DISTINCT tenant_id FROM ndr_intake_events")
        }
        conversation_tenants = {
            row[0] for row in connection.execute("SELECT DISTINCT tenant_id FROM conversations")
        }
    assert event_tenants == {LOCAL_DEMO_TENANT_ID}
    assert conversation_tenants == {LOCAL_DEMO_TENANT_ID}
