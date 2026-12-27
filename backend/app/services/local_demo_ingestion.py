"""Offline local-demo ingestion through the normal NDR intake pipeline."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterator, NoReturn

from app.agent.orchestrator import NDROrchestrator
from app.agent.state_machine import ConversationStore
from app.integrations.tms_client import TMSClient
from app.integrations.write_store import WriteStore
from app.services.credentials import CredentialError
from app.services.messaging import RecordingMessagingAdapter
from app.services.ndr_intake import NDRIntakeStore, NDRPollingService
from app.services.customer_workflow import WorkflowStore

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DATABASE = ROOT / "data" / "ndr_local_demo.db"
PROTECTED_DATABASE = ROOT / "data" / "ndr_agent.db"
DEFAULT_NDR_SOURCE = ROOT / "data" / "ndr_events.jsonl"
PROTECTED_EVALUATION_SOURCE = ROOT / "data" / "sample_conversations.jsonl"
LOCAL_DEMO_TENANT_ID = "local-demo"
OFFLINE_CREDENTIAL = "local-demo-offline"

COUNTED_TABLES = (
    "ndr_intake_events",
    "ndr_poll_checkpoints",
    "conversations",
    "conversation_messages",
    "operations_cases",
    "reminder_jobs",
    "workflow_audit_events",
    "outbound_message_attempts",
    "tms_write_outbox",
)


class IngestionSafetyError(RuntimeError):
    """Raised when an ingestion target is not isolated to the local-demo tenant."""


@dataclass(frozen=True)
class SourceData:
    records: tuple[Any, ...]
    source_records: int
    valid_records: int
    rejected_by_reason: dict[str, int]


@dataclass(frozen=True)
class DatabaseSnapshot:
    counts: dict[str, int]
    intake_event_ids: frozenset[str]
    processed_ndr_ids: frozenset[str]
    conversation_ndr_ids: frozenset[str]


@dataclass(frozen=True)
class IngestionReport:
    dry_run: bool
    source_records: int
    valid_records: int
    rejected_records: int
    rejected_by_reason: dict[str, int]
    duplicate_records_skipped: int
    intake_events_created: int
    intake_events_processed: int
    conversations_created: int
    conversations_skipped: int
    failed_records: int
    failed_by_reason: dict[str, int]
    operations_cases_created: int
    counts_before: dict[str, int]
    counts_after: dict[str, int]
    checkpoint_status: str | None

    @property
    def succeeded(self) -> bool:
        return self.dry_run or (
            self.failed_records == 0 and self.checkpoint_status == "succeeded"
        )


class LocalDemoCredentialProvider:
    """Supplies only a non-secret marker to the in-process read-only adapter."""

    @property
    def tenant_ids(self) -> tuple[str, ...]:
        return (LOCAL_DEMO_TENANT_ID,)

    def register(self, tenant_id: str, supplied_key: str | None) -> str:
        if tenant_id != LOCAL_DEMO_TENANT_ID or supplied_key != OFFLINE_CREDENTIAL:
            raise CredentialError("only the local-demo offline adapter is allowed")
        return OFFLINE_CREDENTIAL

    def resolve(self, tenant_id: str, credential_ref: str) -> str:
        if tenant_id != LOCAL_DEMO_TENANT_ID or credential_ref not in {
            LOCAL_DEMO_TENANT_ID,
            OFFLINE_CREDENTIAL,
        }:
            raise CredentialError("only the local-demo offline adapter is allowed")
        return OFFLINE_CREDENTIAL


class LocalDemoTMSClient(TMSClient):
    """Dataset-backed TMS read interface; all network and write paths fail closed."""

    def __init__(self, records: tuple[Any, ...]) -> None:
        self._records = records
        self._by_awb = {
            record["awb"]: record
            for record in records
            if isinstance(record, dict)
            and isinstance(record.get("awb"), str)
            and record["awb"].strip()
        }

    def __enter__(self) -> LocalDemoTMSClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        return None

    def _request(self, *_: Any, **__: Any) -> Any:
        del __
        raise RuntimeError("network access is disabled for local-demo ingestion")

    def iter_ndr(
        self,
        status: str = "open",
        per_page: int = 50,
        max_pages: int = 1000,
        items_field: str | None = None,
    ) -> Iterator[Any]:
        del per_page, max_pages, items_field
        if status != "open":
            raise ValueError("local-demo ingestion only supports open NDRs")
        yield from self._records

    def get_ndr(self, awb: str) -> dict[str, Any]:
        record = self._by_awb.get(awb)
        if record is None:
            raise KeyError("AWB is not in the local-demo source dataset")
        return record

    def get_shipment(self, awb: str) -> dict[str, str]:
        if awb not in self._by_awb:
            raise KeyError("AWB is not in the local-demo source dataset")
        return {"awb": awb}

    def list_ndr(
        self,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
    ) -> dict[str, Any]:
        if status != "open" or page < 1 or per_page < 1:
            raise ValueError("invalid local-demo NDR page request")
        start = (page - 1) * per_page
        stop = start + per_page
        return {
            "items": list(self._records[start:stop]),
            "next_page": page + 1 if stop < len(self._records) else None,
        }

    def check_pincode(self, pincode: str) -> NoReturn:
        del pincode
        raise RuntimeError("pincode lookups are disabled for local-demo ingestion")

    def schedule_reattempt(
        self,
        awb: str,
        day: date,
        slot: str,
        note: str = "",
        *,
        intent_id: str,
        applied: Callable[[dict[str, Any]], bool] | None = None,
        today: date | None = None,
    ) -> NoReturn:
        del awb, day, slot, note, intent_id, applied, today
        raise RuntimeError("TMS writes are disabled for local-demo ingestion")

    def update_address(
        self,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        *,
        intent_id: str,
        applied: Callable[[dict[str, Any]], bool] | None = None,
    ) -> NoReturn:
        del awb, line1, landmark, city, pincode, intent_id, applied
        raise RuntimeError("TMS writes are disabled for local-demo ingestion")

    def set_prepaid(
        self,
        awb: str,
        *,
        intent_id: str,
        applied: Callable[[dict[str, Any]], bool] | None = None,
    ) -> NoReturn:
        del awb, intent_id, applied
        raise RuntimeError("TMS writes are disabled for local-demo ingestion")

    def confirm_rto(
        self,
        awb: str,
        reason: str,
        *,
        intent_id: str,
        applied: Callable[[dict[str, Any]], bool] | None = None,
    ) -> NoReturn:
        del awb, reason, intent_id, applied
        raise RuntimeError("TMS writes are disabled for local-demo ingestion")

    def opt_out(
        self,
        awb: str,
        *,
        intent_id: str,
        applied: Callable[[dict[str, Any]], bool] | None = None,
    ) -> NoReturn:
        del awb, intent_id, applied
        raise RuntimeError("TMS writes are disabled for local-demo ingestion")


def _read_source(path: Path) -> SourceData:
    records: list[Any] = []
    rejected: Counter[str] = Counter()
    source_records = 0

    with path.open("r", encoding="utf-8") as source:
        for line in source:
            source_records += 1
            if not line.strip():
                rejected["empty_line"] += 1
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                rejected["malformed_json"] += 1
                continue

            records.append(record)
            _, _, _, _, validation_error = NDRPollingService._event_identity(record)
            if validation_error:
                rejected[validation_error] += 1

    valid_records = 0
    for record in records:
        _, _, _, _, validation_error = NDRPollingService._event_identity(record)
        if validation_error:
            continue
        valid_records += 1

    return SourceData(
        records=tuple(records),
        source_records=source_records,
        valid_records=valid_records,
        rejected_by_reason=dict(sorted(rejected.items())),
    )


def _quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _read_database_snapshot(path: Path) -> DatabaseSnapshot:
    if not path.exists():
        return DatabaseSnapshot(
            counts={table: 0 for table in COUNTED_TABLES},
            intake_event_ids=frozenset(),
            processed_ndr_ids=frozenset(),
            conversation_ndr_ids=frozenset(),
        )

    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        existing_tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        for table in existing_tables:
            if table.startswith("sqlite_"):
                continue
            quoted_table = _quote_identifier(table)
            columns = {
                row[1] for row in connection.execute(f"PRAGMA table_info({quoted_table})")
            }
            if "tenant_id" in columns:
                foreign_tenants = connection.execute(
                    f"SELECT DISTINCT tenant_id FROM {quoted_table} "
                    "WHERE tenant_id IS NULL OR tenant_id != ?",
                    (LOCAL_DEMO_TENANT_ID,),
                ).fetchall()
                if foreign_tenants:
                    raise IngestionSafetyError(
                        f"database contains non-local-demo rows in {table}"
                    )

        counts = {table: 0 for table in COUNTED_TABLES}
        for table in COUNTED_TABLES:
            if table not in existing_tables:
                continue
            quoted_table = _quote_identifier(table)
            columns = {
                row[1] for row in connection.execute(f"PRAGMA table_info({quoted_table})")
            }
            if "tenant_id" in columns:
                foreign_tenants = connection.execute(
                    f"SELECT DISTINCT tenant_id FROM {quoted_table} "
                    "WHERE tenant_id IS NULL OR tenant_id != ?",
                    (LOCAL_DEMO_TENANT_ID,),
                ).fetchall()
                if foreign_tenants:
                    raise IngestionSafetyError(
                        f"database contains non-local-demo rows in {table}"
                    )
                counts[table] = connection.execute(
                    f"SELECT COUNT(*) FROM {quoted_table} WHERE tenant_id = ?",
                    (LOCAL_DEMO_TENANT_ID,),
                ).fetchone()[0]
            elif table == "conversation_messages":
                if "conversations" not in existing_tables:
                    counts[table] = connection.execute(
                        f"SELECT COUNT(*) FROM {quoted_table}"
                    ).fetchone()[0]
                    if counts[table]:
                        raise IngestionSafetyError(
                            "database contains conversation messages without tenant ownership"
                        )
                else:
                    counts[table] = connection.execute(
                        """
                        SELECT COUNT(*)
                        FROM conversation_messages m
                        JOIN conversations c ON c.conversation_id = m.conversation_id
                        WHERE c.tenant_id = ?
                        """,
                        (LOCAL_DEMO_TENANT_ID,),
                    ).fetchone()[0]
                    all_messages = connection.execute(
                        f"SELECT COUNT(*) FROM {quoted_table}"
                    ).fetchone()[0]
                    if counts[table] != all_messages:
                        raise IngestionSafetyError(
                            "database contains messages without local-demo tenant ownership"
                        )
            elif table == "tms_write_outbox":
                counts[table] = connection.execute(
                    f"SELECT COUNT(*) FROM {quoted_table}"
                ).fetchone()[0]
                if counts[table]:
                    raise IngestionSafetyError(
                        "database contains TMS write-outbox rows with no tenant ownership"
                    )

        processed_ndr_ids: frozenset[str] = frozenset()
        intake_event_ids: frozenset[str] = frozenset()
        if "ndr_intake_events" in existing_tables:
            intake_event_ids = frozenset(
                row[0]
                for row in connection.execute(
                    "SELECT event_id FROM ndr_intake_events WHERE tenant_id = ?",
                    (LOCAL_DEMO_TENANT_ID,),
                )
            )
            processed_ndr_ids = frozenset(
                row[0]
                for row in connection.execute(
                    """
                    SELECT ndr_id FROM ndr_intake_events
                    WHERE tenant_id = ? AND status = 'processed' AND ndr_id IS NOT NULL
                    """,
                    (LOCAL_DEMO_TENANT_ID,),
                )
            )

        conversation_ndr_ids: frozenset[str] = frozenset()
        if "conversations" in existing_tables:
            conversation_ndr_ids = frozenset(
                row[0]
                for row in connection.execute(
                    """
                    SELECT ndr_id FROM conversations
                    WHERE tenant_id = ? AND ndr_id IS NOT NULL
                    """,
                    (LOCAL_DEMO_TENANT_ID,),
                )
            )
        return DatabaseSnapshot(
            counts,
            intake_event_ids,
            processed_ndr_ids,
            conversation_ndr_ids,
        )
    finally:
        connection.close()


def _validate_target(database_path: Path) -> Path:
    resolved = database_path.resolve()
    shares_protected_file = (
        resolved.exists()
        and PROTECTED_DATABASE.exists()
        and os.path.samefile(resolved, PROTECTED_DATABASE)
    )
    if resolved == PROTECTED_DATABASE.resolve() or shares_protected_file:
        raise IngestionSafetyError(
            "refusing to use data/ndr_agent.db; choose the separate local-demo database"
        )
    return resolved


def run_ingestion(
    *,
    source_path: Path = DEFAULT_NDR_SOURCE,
    database_path: Path = DEFAULT_DATABASE,
    apply: bool = False,
) -> IngestionReport:
    if source_path.resolve() == PROTECTED_EVALUATION_SOURCE.resolve():
        raise IngestionSafetyError(
            "refusing to ingest data/sample_conversations.jsonl; it is an evaluation dataset"
        )
    source = _read_source(source_path)
    target = _validate_target(database_path)
    before = _read_database_snapshot(target)

    source_ndr_ids: list[str] = []
    for record in source.records:
        _, _, ndr_id, _, validation_error = NDRPollingService._event_identity(record)
        if not validation_error and ndr_id is not None:
            source_ndr_ids.append(ndr_id)

    source_id_counts = Counter(source_ndr_ids)
    duplicates_skipped = sum(
        count if ndr_id in before.processed_ndr_ids else max(0, count - 1)
        for ndr_id, count in source_id_counts.items()
    )
    existing_conversation_skips = sum(
        1
        for ndr_id in source_id_counts
        if ndr_id not in before.processed_ndr_ids
        and ndr_id in before.conversation_ndr_ids
    )
    rejected_records = sum(source.rejected_by_reason.values())
    duplicate_records = Counter(source.rejected_by_reason)
    if duplicates_skipped:
        duplicate_records["duplicate_or_already_ingested"] += duplicates_skipped

    if not apply:
        projected = dict(before.counts)
        new_valid_ids = set(source_ndr_ids) - before.processed_ndr_ids
        source_event_ids = {
            NDRPollingService._event_identity(record)[0] for record in source.records
        }
        projected["ndr_intake_events"] += len(
            source_event_ids - before.intake_event_ids
        )
        projected["ndr_poll_checkpoints"] = max(
            before.counts["ndr_poll_checkpoints"], 1
        )
        new_conversation_ids = new_valid_ids - before.conversation_ndr_ids
        projected["conversations"] += len(new_conversation_ids)
        projected["conversation_messages"] += len(new_conversation_ids)
        projected["reminder_jobs"] += len(new_conversation_ids)
        projected["workflow_audit_events"] += 2 * len(new_conversation_ids)
        projected["outbound_message_attempts"] += len(new_conversation_ids)
        return IngestionReport(
            dry_run=True,
            source_records=source.source_records,
            valid_records=source.valid_records,
            rejected_records=rejected_records,
            rejected_by_reason=dict(sorted(duplicate_records.items())),
            duplicate_records_skipped=duplicates_skipped,
            intake_events_created=len(new_valid_ids),
            intake_events_processed=len(new_valid_ids),
            conversations_created=len(new_valid_ids),
            conversations_skipped=duplicates_skipped + existing_conversation_skips,
            failed_records=0,
            failed_by_reason={},
            operations_cases_created=0,
            counts_before=before.counts,
            counts_after=projected,
            checkpoint_status=None,
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    conversations = ConversationStore(target)
    writes = WriteStore(target)
    intake = NDRIntakeStore(target)
    workflow = WorkflowStore(target)
    credentials = LocalDemoCredentialProvider()
    messaging = RecordingMessagingAdapter()
    adapter_factory = lambda _: LocalDemoTMSClient(source.records)
    orchestrator = NDROrchestrator(
        conversations,
        writes,
        client_factory=adapter_factory,
        credential_provider=credentials,
        workflow_store=workflow,
        messaging_adapter=messaging,
    )
    poller = NDRPollingService(
        intake,
        orchestrator,
        credentials,
        credentials.tenant_ids,
        client_factory=adapter_factory,
    )
    try:
        if not poller.poll_once():
            raise RuntimeError("local-demo intake poll was already running")
        checkpoint = intake.get_checkpoint(LOCAL_DEMO_TENANT_ID)
        if checkpoint is None:
            raise RuntimeError("local-demo intake did not create its checkpoint")
    finally:
        intake.close()
        workflow.close()
        writes.close()
        conversations.close()

    after = _read_database_snapshot(target)
    connection = sqlite3.connect(f"{target.as_uri()}?mode=ro", uri=True)
    try:
        event_statuses = {
            status: count
            for status, count in connection.execute(
                """
                SELECT status, COUNT(*) FROM ndr_intake_events
                WHERE tenant_id = ? GROUP BY status
                """,
                (LOCAL_DEMO_TENANT_ID,),
            )
        }
        failed_by_reason = {
            error: count
            for error, count in connection.execute(
                """
                SELECT last_error, COUNT(*) FROM ndr_intake_events
                WHERE tenant_id = ? AND status = 'failed'
                GROUP BY last_error ORDER BY last_error
                """,
                (LOCAL_DEMO_TENANT_ID,),
            )
        }
    finally:
        connection.close()

    processed_ndr_ids = after.processed_ndr_ids - before.processed_ndr_ids
    created_conversation_ids = after.conversation_ndr_ids - before.conversation_ndr_ids
    return IngestionReport(
        dry_run=False,
        source_records=source.source_records,
        valid_records=source.valid_records,
        rejected_records=rejected_records,
        rejected_by_reason=dict(sorted(duplicate_records.items())),
        duplicate_records_skipped=duplicates_skipped,
        intake_events_created=max(
            0, after.counts["ndr_intake_events"] - before.counts["ndr_intake_events"]
        ),
        intake_events_processed=len(processed_ndr_ids),
        conversations_created=len(created_conversation_ids),
        conversations_skipped=duplicates_skipped + existing_conversation_skips,
        failed_records=event_statuses.get("failed", 0),
        failed_by_reason=failed_by_reason,
        operations_cases_created=max(
            0, after.counts["operations_cases"] - before.counts["operations_cases"]
        ),
        counts_before=before.counts,
        counts_after=after.counts,
        checkpoint_status=checkpoint.status,
    )


def _print_report(report: IngestionReport, database_path: Path) -> None:
    mode = "dry-run (no data written)" if report.dry_run else "apply"
    print(f"Mode: {mode}")
    print(f"Tenant: {LOCAL_DEMO_TENANT_ID}")
    print(f"Database: {database_path.resolve()}")
    print(f"Source records: {report.source_records}")
    print(f"Valid records: {report.valid_records}")
    print(f"Rejected records: {report.rejected_records}")
    print(f"Duplicate records skipped: {report.duplicate_records_skipped}")
    print(f"Intake events created: {report.intake_events_created}")
    print(f"Intake events successfully ingested: {report.intake_events_processed}")
    print(f"Conversations created: {report.conversations_created}")
    print(f"Conversations skipped: {report.conversations_skipped}")
    print(f"Failed records: {report.failed_records}")
    print(f"Operations cases created: {report.operations_cases_created}")
    print(f"Checkpoint status: {report.checkpoint_status or 'not written (dry-run)'}")
    if report.rejected_by_reason:
        print("Rejected / skipped reasons:")
        for reason, count in report.rejected_by_reason.items():
            print(f"  {reason}: {count}")
    if report.failed_by_reason:
        print("Pipeline failure reasons:")
        for reason, count in report.failed_by_reason.items():
            print(f"  {reason}: {count}")
    print("Database counts before:")
    for table, count in report.counts_before.items():
        print(f"  {table}: {count}")
    print("Database counts after:" if not report.dry_run else "Projected database counts:")
    for table, count in report.counts_after.items():
        print(f"  {table}: {count}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate or ingest the NDR JSONL dataset into the isolated local-demo tenant."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and report without writing (the default)",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="persist through the offline local-demo intake pipeline",
    )
    parser.add_argument("--source", type=Path, default=DEFAULT_NDR_SOURCE)
    args = parser.parse_args(argv)
    try:
        report = run_ingestion(
            source_path=args.source,
            apply=args.apply,
        )
    except (IngestionSafetyError, OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        print(f"Local-demo ingestion stopped: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    _print_report(report, DEFAULT_DATABASE)
    return 0 if report.succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
