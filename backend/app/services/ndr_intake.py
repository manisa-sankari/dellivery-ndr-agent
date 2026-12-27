"""Durable NDR polling, intake deduplication, and recovery."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from app.agent.orchestrator import NDROrchestrator
from app.integrations.tms_client import TMSClient, TMSError
from app.services.credentials import CredentialError, TMSCredentialProvider
from app.services.ndr_reasons import SUPPORTED_REASON_CODES, normalize_reason_code

log = logging.getLogger("ndr.intake")

def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class IntakeEvent:
    tenant_id: str
    event_id: str
    awb: str | None
    ndr_id: str | None
    reason_code: str | None
    status: str
    attempts: int
    conversation_id: str | None
    last_error: str | None
    discovered_at: str
    updated_at: str
    processed_at: str | None


@dataclass(frozen=True)
class PollCheckpoint:
    tenant_id: str
    status: str
    last_started_at: str
    last_completed_at: str | None
    last_error: str | None
    events_seen: int


class NDRIntakeStore:
    """SQLite event ledger; all event and checkpoint changes are durable."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    @property
    def database_path(self) -> str:
        return self._db_path

    def _init_schema(self) -> None:
        with self._lock:
            if self._db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ndr_intake_events (
                    tenant_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    awb TEXT,
                    ndr_id TEXT,
                    reason_code TEXT,
                    status TEXT NOT NULL CHECK (
                        status IN ('pending', 'processing', 'processed', 'failed', 'invalid')
                    ),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    conversation_id TEXT,
                    last_error TEXT,
                    discovered_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    processed_at TEXT,
                    lease_until REAL,
                    PRIMARY KEY (tenant_id, event_id),
                    UNIQUE (tenant_id, ndr_id)
                );
                CREATE INDEX IF NOT EXISTS idx_ndr_intake_status
                    ON ndr_intake_events (tenant_id, status, updated_at);
                CREATE TABLE IF NOT EXISTS ndr_poll_checkpoints (
                    tenant_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    last_started_at TEXT NOT NULL,
                    last_completed_at TEXT,
                    last_error TEXT,
                    events_seen INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            self._conn.commit()

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> IntakeEvent:
        return IntakeEvent(
            tenant_id=row["tenant_id"],
            event_id=row["event_id"],
            awb=row["awb"],
            ndr_id=row["ndr_id"],
            reason_code=row["reason_code"],
            status=row["status"],
            attempts=row["attempts"],
            conversation_id=row["conversation_id"],
            last_error=row["last_error"],
            discovered_at=row["discovered_at"],
            updated_at=row["updated_at"],
            processed_at=row["processed_at"],
        )

    @staticmethod
    def _row_to_checkpoint(row: sqlite3.Row | None) -> PollCheckpoint | None:
        if row is None:
            return None
        return PollCheckpoint(
            tenant_id=row["tenant_id"],
            status=row["status"],
            last_started_at=row["last_started_at"],
            last_completed_at=row["last_completed_at"],
            last_error=row["last_error"],
            events_seen=row["events_seen"],
        )

    def record_event(
        self,
        tenant_id: str,
        event_id: str,
        awb: str | None,
        ndr_id: str | None,
        reason_code: str | None,
        validation_error: str | None = None,
    ) -> IntakeEvent:
        if not tenant_id.strip() or not event_id.strip():
            raise ValueError("tenant_id and event_id are required")
        now = _utc_now()
        initial_status = "invalid" if validation_error else "pending"
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self._conn.execute(
                    """
                    SELECT * FROM ndr_intake_events
                    WHERE tenant_id = ? AND (event_id = ? OR (? IS NOT NULL AND ndr_id = ?))
                    ORDER BY CASE WHEN ndr_id = ? THEN 0 ELSE 1 END
                    LIMIT 1
                    """,
                    (tenant_id, event_id, ndr_id, ndr_id, ndr_id),
                ).fetchone()
                if existing is None:
                    self._conn.execute(
                        """
                        INSERT INTO ndr_intake_events (
                            tenant_id, event_id, awb, ndr_id, reason_code, status,
                            attempts, conversation_id, last_error, discovered_at,
                            updated_at, processed_at, lease_until
                        ) VALUES (?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?, NULL, NULL)
                        """,
                        (
                            tenant_id,
                            event_id,
                            awb,
                            ndr_id,
                            reason_code,
                            initial_status,
                            validation_error,
                            now,
                            now,
                        ),
                    )
                    row = self._conn.execute(
                        """
                        SELECT * FROM ndr_intake_events
                        WHERE tenant_id = ? AND event_id = ?
                        """,
                        (tenant_id, event_id),
                    ).fetchone()
                else:
                    identity_conflict = (
                        (existing["ndr_id"] and ndr_id and existing["ndr_id"] != ndr_id)
                        or (existing["awb"] and awb and existing["awb"] != awb)
                    )
                    if identity_conflict and existing["status"] == "processed":
                        self._conn.execute(
                            """
                            UPDATE ndr_intake_events
                            SET status = 'invalid', last_error = 'event_identity_conflict',
                                updated_at = ?
                            WHERE tenant_id = ? AND event_id = ?
                            """,
                            (now, tenant_id, existing["event_id"]),
                        )
                    elif existing["status"] not in {"processed", "processing"}:
                        status = "invalid" if validation_error or identity_conflict else "pending"
                        error = (
                            "event_identity_conflict"
                            if identity_conflict
                            else validation_error
                        )
                        self._conn.execute(
                            """
                            UPDATE ndr_intake_events
                            SET awb = COALESCE(awb, ?),
                                ndr_id = COALESCE(ndr_id, ?),
                                reason_code = ?,
                                status = ?,
                                last_error = ?,
                                updated_at = ?,
                                lease_until = NULL
                            WHERE tenant_id = ? AND event_id = ?
                            """,
                            (
                                awb,
                                ndr_id,
                                reason_code,
                                status,
                                error,
                                now,
                                tenant_id,
                                existing["event_id"],
                            ),
                        )
                    row = self._conn.execute(
                        """
                        SELECT * FROM ndr_intake_events
                        WHERE tenant_id = ? AND event_id = ?
                        """,
                        (tenant_id, existing["event_id"]),
                    ).fetchone()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return self._row_to_event(row)

    def claim_event(self, tenant_id: str, event_id: str, lease_seconds: float) -> bool:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be a positive finite number")
        now = time.time()
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE ndr_intake_events
                SET status = 'processing', attempts = attempts + 1,
                    updated_at = ?, lease_until = ?
                WHERE tenant_id = ? AND event_id = ? AND status = 'pending'
                """,
                (_utc_now(), now + lease_seconds, tenant_id, event_id),
            )
            self._conn.commit()
            return cursor.rowcount == 1

    def mark_processed(self, tenant_id: str, event_id: str, conversation_id: str) -> None:
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE ndr_intake_events
                SET status = 'processed', conversation_id = ?, last_error = NULL,
                    processed_at = ?, updated_at = ?, lease_until = NULL
                WHERE tenant_id = ? AND event_id = ? AND status = 'processing'
                """,
                (conversation_id, _utc_now(), _utc_now(), tenant_id, event_id),
            )
            self._conn.commit()
        if cursor.rowcount != 1:
            raise RuntimeError("intake event claim was lost before completion")

    def mark_failed(self, tenant_id: str, event_id: str, error_code: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE ndr_intake_events
                SET status = 'failed', last_error = ?, updated_at = ?, lease_until = NULL
                WHERE tenant_id = ? AND event_id = ? AND status = 'processing'
                """,
                (error_code, _utc_now(), tenant_id, event_id),
            )
            self._conn.commit()

    def recover_expired(self, now: float | None = None) -> int:
        cutoff = time.time() if now is None else now
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE ndr_intake_events
                SET status = 'pending', last_error = 'processing_lease_expired',
                    updated_at = ?, lease_until = NULL
                WHERE status = 'processing' AND lease_until <= ?
                """,
                (_utc_now(), cutoff),
            )
            self._conn.commit()
            return cursor.rowcount

    def begin_poll(self, tenant_id: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO ndr_poll_checkpoints (
                    tenant_id, status, last_started_at, last_completed_at,
                    last_error, events_seen
                ) VALUES (?, 'running', ?, NULL, NULL, 0)
                ON CONFLICT(tenant_id) DO UPDATE SET
                    status = 'running',
                    last_started_at = excluded.last_started_at,
                    last_error = NULL,
                    events_seen = 0
                """,
                (tenant_id, _utc_now()),
            )
            self._conn.commit()

    def complete_poll(self, tenant_id: str, events_seen: int) -> None:
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE ndr_poll_checkpoints
                SET status = 'succeeded', last_completed_at = ?,
                    last_error = NULL, events_seen = ?
                WHERE tenant_id = ?
                """,
                (_utc_now(), events_seen, tenant_id),
            )
            self._conn.commit()
        if cursor.rowcount != 1:
            raise KeyError("poll checkpoint was not initialized")

    def fail_poll(self, tenant_id: str, error_code: str, events_seen: int) -> None:
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE ndr_poll_checkpoints
                SET status = 'failed', last_error = ?, events_seen = ?
                WHERE tenant_id = ?
                """,
                (error_code, events_seen, tenant_id),
            )
            self._conn.commit()
        if cursor.rowcount != 1:
            raise KeyError("poll checkpoint was not initialized")

    def get_checkpoint(self, tenant_id: str) -> PollCheckpoint | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM ndr_poll_checkpoints WHERE tenant_id = ?",
                (tenant_id,),
            ).fetchone()
        return self._row_to_checkpoint(row)

    def get_event(self, tenant_id: str, event_id: str) -> IntakeEvent | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM ndr_intake_events
                WHERE tenant_id = ? AND event_id = ?
                """,
                (tenant_id, event_id),
            ).fetchone()
        return self._row_to_event(row) if row is not None else None

    def list_events(self, tenant_id: str, limit: int = 100) -> list[IntakeEvent]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer from 1 to 500")
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM ndr_intake_events
                WHERE tenant_id = ?
                ORDER BY updated_at DESC, event_id ASC
                LIMIT ?
                """,
                (tenant_id, limit),
            ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class NDRPollingService:
    """Single-process, non-overlapping poller for documented open-NDR pages."""

    def __init__(
        self,
        store: NDRIntakeStore,
        orchestrator: NDROrchestrator,
        credential_provider: TMSCredentialProvider,
        tenant_ids: Iterable[str],
        *,
        client_factory: Callable[[str], TMSClient] | None = None,
        interval_seconds: float = 60.0,
        per_page: int = 50,
        max_pages: int = 1000,
        processing_lease_seconds: float = 300.0,
    ) -> None:
        configured_tenants = tuple(tenant_ids)
        if any(not isinstance(tenant, str) or not tenant.strip() for tenant in configured_tenants):
            raise ValueError("at least one non-empty polling tenant is required")
        tenants = tuple(sorted(set(configured_tenants)))
        if not tenants:
            raise ValueError("at least one non-empty polling tenant is required")
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, (int, float))
            or not math.isfinite(interval_seconds)
            or interval_seconds <= 0
        ):
            raise ValueError("interval_seconds must be a positive finite number")
        if isinstance(per_page, bool) or not isinstance(per_page, int) or per_page < 1:
            raise ValueError("per_page must be a positive integer")
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
            raise ValueError("max_pages must be a positive integer")
        if (
            isinstance(processing_lease_seconds, bool)
            or not isinstance(processing_lease_seconds, (int, float))
            or not math.isfinite(processing_lease_seconds)
            or processing_lease_seconds <= 0
        ):
            raise ValueError("processing_lease_seconds must be a positive finite number")
        self.store = store
        self.orchestrator = orchestrator
        self.credential_provider = credential_provider
        self.tenant_ids = tenants
        self.client_factory = client_factory or (lambda key: TMSClient(api_key=key))
        self.interval_seconds = float(interval_seconds)
        self.per_page = per_page
        self.max_pages = max_pages
        self.processing_lease_seconds = float(processing_lease_seconds)
        self._poll_lock = threading.Lock()
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None

    @staticmethod
    def _string_field(event: dict[str, Any], key: str) -> str | None:
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        return None

    @staticmethod
    def _fallback_event_id(event: Any) -> str:
        try:
            serialized = json.dumps(event, sort_keys=True, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            serialized = repr(event)
        digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        return f"invalid:{digest}"

    @classmethod
    def _event_identity(
        cls, event: Any
    ) -> tuple[str, str | None, str | None, str | None, str | None]:
        if not isinstance(event, dict):
            return cls._fallback_event_id(event), None, None, None, "event_must_be_object"
        ndr_id = cls._string_field(event, "ndr_id")
        external_id = cls._string_field(event, "id")
        event_id = ndr_id or external_id or cls._fallback_event_id(event)
        awb = cls._string_field(event, "awb")
        raw_reason_code = cls._string_field(event, "reason_code")
        reason_code = normalize_reason_code(raw_reason_code) if raw_reason_code else None
        if ndr_id is None:
            error = "missing_ndr_id"
        elif awb is None:
            error = "missing_awb"
        elif reason_code is None:
            error = "missing_reason_code"
        elif reason_code not in SUPPORTED_REASON_CODES:
            error = "unsupported_reason_code"
        else:
            error = None
        return event_id, awb, ndr_id, reason_code, error

    def _process_event(self, tenant_id: str, api_key: str, event: Any) -> None:
        event_id, awb, ndr_id, reason_code, validation_error = self._event_identity(event)
        intake_event = self.store.record_event(
            tenant_id,
            event_id,
            awb,
            ndr_id,
            reason_code,
            validation_error,
        )
        if intake_event.status in {"processed", "invalid", "processing"}:
            return
        if not self.store.claim_event(
            tenant_id,
            intake_event.event_id,
            self.processing_lease_seconds,
        ):
            return
        try:
            if not intake_event.awb or not intake_event.ndr_id or not intake_event.reason_code:
                raise ValueError("incomplete_intake_record")
            conversation, _ = self.orchestrator.start_conversation(
                intake_event.awb,
                api_key,
                tenant_id=tenant_id,
                expected_ndr_id=intake_event.ndr_id,
                expected_reason_code=intake_event.reason_code,
            )
            self.store.mark_processed(
                tenant_id,
                intake_event.event_id,
                conversation.conversation_id,
            )
        except Exception as exc:
            error_code = type(exc).__name__
            self.store.mark_failed(tenant_id, intake_event.event_id, error_code)
            log.error("ndr_intake_event_failed error_type=%s", error_code)

    def poll_once(self) -> bool:
        """Run one full scan. Return false when a prior run still owns the poll lock."""
        if not self._poll_lock.acquire(blocking=False):
            return False
        try:
            for tenant_id in self.tenant_ids:
                self.store.recover_expired()
                self.store.begin_poll(tenant_id)
                events_seen = 0
                try:
                    api_key = self.credential_provider.resolve(tenant_id, tenant_id)
                    with self.client_factory(api_key) as client:
                        for event in client.iter_ndr(
                            status="open",
                            per_page=self.per_page,
                            max_pages=self.max_pages,
                        ):
                            events_seen += 1
                            self._process_event(tenant_id, api_key, event)
                    self.store.complete_poll(tenant_id, events_seen)
                except CredentialError as exc:
                    self.store.fail_poll(tenant_id, type(exc).__name__, events_seen)
                    log.error("ndr_poll_failed error_type=%s", type(exc).__name__)
                except TMSError as exc:
                    self.store.fail_poll(tenant_id, type(exc).__name__, events_seen)
                    log.warning("ndr_poll_failed error_type=%s", type(exc).__name__)
                except Exception as exc:
                    error_code = type(exc).__name__
                    self.store.fail_poll(tenant_id, error_code, events_seen)
                    log.error("ndr_poll_failed error_type=%s", error_code)
            return True
        finally:
            self._poll_lock.release()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="ndr-polling-worker")

    async def stop(self) -> None:
        if self._task is None:
            return
        if self._stop_event is not None:
            self._stop_event.set()
        await self._task
        self._task = None
        self._stop_event = None

    async def _run(self) -> None:
        if self._stop_event is None:
            raise RuntimeError("polling worker was not started")
        stop_event = self._stop_event
        while not stop_event.is_set():
            try:
                await asyncio.to_thread(self.poll_once)
            except Exception as exc:
                log.error("ndr_poll_worker_failed error_type=%s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                continue
