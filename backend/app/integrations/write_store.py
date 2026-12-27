"""Lightweight SQLite outbox/state store for idempotent TMS writes.

Stores only non-PII operational metadata (intent_id, awb, action_type,
idempotency_key, write_status, retry_status, timestamps). Request payloads and
customer data are intentionally excluded.
"""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

VALID_WRITE_STATUSES = frozenset({"pending", "succeeded", "uncertain", "failed"})
VALID_RETRY_STATUSES = frozenset({"not_retried", "retrying", "exhausted", "resolved"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class WriteRecord:
    intent_id: str
    awb: str
    action_type: str
    idempotency_key: str
    write_status: str
    retry_status: str
    last_error: str | None
    created_at: str
    updated_at: str
    created_now: bool = False


class WriteStore:
    """Thread-safe SQLite outbox for persisting write intents before dispatch."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            if self._db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tms_write_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    intent_id TEXT NOT NULL,
                    awb TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    write_status TEXT NOT NULL,
                    retry_status TEXT NOT NULL,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(intent_id, awb, action_type)
                )
                """
            )
            self._conn.commit()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> WriteRecord:
        return WriteRecord(
            intent_id=row["intent_id"],
            awb=row["awb"],
            action_type=row["action_type"],
            idempotency_key=row["idempotency_key"],
            write_status=row["write_status"],
            retry_status=row["retry_status"],
            last_error=row["last_error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def record_pending(
        self,
        intent_id: str,
        awb: str,
        action_type: str,
        idempotency_key: str,
    ) -> WriteRecord:
        """Persist a write intent before sending, or return the existing record."""
        now = _utc_now()
        with self._lock:
            existing = self._conn.execute(
                """
                SELECT * FROM tms_write_outbox
                WHERE intent_id = ? AND awb = ? AND action_type = ?
                """,
                (intent_id, awb, action_type),
            ).fetchone()
            if existing is not None:
                return self._row_to_record(existing)

            self._conn.execute(
                """
                INSERT INTO tms_write_outbox (
                    intent_id, awb, action_type, idempotency_key,
                    write_status, retry_status, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'pending', 'not_retried', NULL, ?, ?)
                """,
                (intent_id, awb, action_type, idempotency_key, now, now),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM tms_write_outbox WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return replace(self._row_to_record(row), created_now=True)

    def _update_status(
        self,
        idempotency_key: str,
        write_status: str,
        retry_status: str,
        last_error: str | None = None,
    ) -> WriteRecord:
        if write_status not in VALID_WRITE_STATUSES:
            raise ValueError(f"invalid write_status: {write_status}")
        if retry_status not in VALID_RETRY_STATUSES:
            raise ValueError(f"invalid retry_status: {retry_status}")
        now = _utc_now()
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE tms_write_outbox
                SET write_status = ?, retry_status = ?, last_error = ?, updated_at = ?
                WHERE idempotency_key = ?
                """,
                (write_status, retry_status, last_error, now, idempotency_key),
            )
            if cur.rowcount == 0:
                raise KeyError(f"unknown idempotency_key: {idempotency_key}")
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM tms_write_outbox WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return self._row_to_record(row)

    def mark_retrying(self, idempotency_key: str, last_error: str | None = None) -> WriteRecord:
        return self._update_status(idempotency_key, "pending", "retrying", last_error)

    def mark_succeeded(self, idempotency_key: str) -> WriteRecord:
        return self._update_status(idempotency_key, "succeeded", "resolved", None)

    def mark_uncertain(self, idempotency_key: str, last_error: str | None = None) -> WriteRecord:
        return self._update_status(idempotency_key, "uncertain", "exhausted", last_error)

    def mark_failed(self, idempotency_key: str, last_error: str | None = None) -> WriteRecord:
        return self._update_status(idempotency_key, "failed", "exhausted", last_error)

    def get_by_intent(
        self, intent_id: str, awb: str, action_type: str
    ) -> WriteRecord | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM tms_write_outbox
                WHERE intent_id = ? AND awb = ? AND action_type = ?
                """,
                (intent_id, awb, action_type),
            ).fetchone()
            return self._row_to_record(row) if row is not None else None

    def get_by_key(self, idempotency_key: str) -> WriteRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tms_write_outbox WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return self._row_to_record(row) if row is not None else None

    def list_uncertain(self) -> list[WriteRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tms_write_outbox WHERE write_status = 'uncertain' ORDER BY id ASC"
            ).fetchall()
            return [self._row_to_record(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> WriteStore:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
