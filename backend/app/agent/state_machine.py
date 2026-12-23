"""Persistent SQLite conversation state machine."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from app.models.conversation import (
    ConversationMessage,
    ConversationRecord,
    ConversationState,
    Language,
)

ALLOWED_TRANSITIONS: dict[ConversationState, frozenset[ConversationState]] = {
    ConversationState.INITIATED: frozenset({ConversationState.CONTACTED}),
    ConversationState.CONTACTED: frozenset({
        ConversationState.AWAITING_CUSTOMER,
        ConversationState.ESCALATED,
        ConversationState.CLOSED,
    }),
    ConversationState.AWAITING_CUSTOMER: frozenset({
        ConversationState.AWAITING_CUSTOMER,
        ConversationState.COLLECTING_INFORMATION,
        ConversationState.VALIDATING,
        ConversationState.AWAITING_CONFIRMATION,
        ConversationState.READY_FOR_WRITEBACK,
        ConversationState.RESOLVED,
        ConversationState.REFUSED,
        ConversationState.ESCALATED,
        ConversationState.OPTED_OUT,
        ConversationState.CLOSED,
    }),
    ConversationState.COLLECTING_INFORMATION: frozenset({
        ConversationState.COLLECTING_INFORMATION,
        ConversationState.VALIDATING,
        ConversationState.AWAITING_CONFIRMATION,
        ConversationState.READY_FOR_WRITEBACK,
        ConversationState.ESCALATED,
        ConversationState.OPTED_OUT,
        ConversationState.CLOSED,
    }),
    ConversationState.VALIDATING: frozenset({
        ConversationState.COLLECTING_INFORMATION,
        ConversationState.AWAITING_CONFIRMATION,
        ConversationState.READY_FOR_WRITEBACK,
        ConversationState.ESCALATED,
        ConversationState.OPTED_OUT,
        ConversationState.CLOSED,
    }),
    ConversationState.AWAITING_CONFIRMATION: frozenset({
        ConversationState.AWAITING_CONFIRMATION,
        ConversationState.COLLECTING_INFORMATION,
        ConversationState.VALIDATING,
        ConversationState.READY_FOR_WRITEBACK,
        ConversationState.RESOLVED,
        ConversationState.REFUSED,
        ConversationState.ESCALATED,
        ConversationState.OPTED_OUT,
        ConversationState.CLOSED,
    }),
    ConversationState.READY_FOR_WRITEBACK: frozenset({
        ConversationState.RESOLVED,
        ConversationState.REFUSED,
        ConversationState.OPTED_OUT,
        ConversationState.ESCALATED,
    }),
    ConversationState.RESOLVED: frozenset({ConversationState.CLOSED}),
    ConversationState.REFUSED: frozenset({ConversationState.CLOSED}),
    ConversationState.ESCALATED: frozenset({ConversationState.CLOSED}),
    ConversationState.OPTED_OUT: frozenset({ConversationState.CLOSED}),
    ConversationState.CLOSED: frozenset(),
}

TERMINAL_STATES = frozenset({
    ConversationState.RESOLVED,
    ConversationState.REFUSED,
    ConversationState.ESCALATED,
    ConversationState.OPTED_OUT,
    ConversationState.CLOSED,
})


class InvalidTransitionError(ValueError):
    """Raised when an illegal conversation state transition is attempted."""


def transition(current: ConversationState, target: ConversationState) -> ConversationState:
    if target not in ALLOWED_TRANSITIONS[current]:
        raise InvalidTransitionError(f"illegal transition: {current.value} -> {target.value}")
    return target


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ConversationStore:
    """Thread-safe SQLite store for conversation state, messages, and session key."""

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
                CREATE TABLE IF NOT EXISTS conversations (
                    conversation_id TEXT PRIMARY KEY,
                    awb TEXT NOT NULL,
                    ndr_id TEXT,
                    reason_code TEXT NOT NULL,
                    brand TEXT,
                    city TEXT,
                    payment_mode TEXT NOT NULL,
                    cod_amount INTEGER,
                    preferred_language TEXT,
                    language TEXT NOT NULL,
                    state TEXT NOT NULL,
                    pending_action TEXT,
                    collected_data_json TEXT NOT NULL,
                    reminder_sent INTEGER NOT NULL DEFAULT 0,
                    turn_count INTEGER NOT NULL DEFAULT 0,
                    write_status TEXT,
                    last_error TEXT,
                    tms_api_key TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def create(self, record: ConversationRecord, *, tms_api_key: str | None = None) -> ConversationRecord:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO conversations (
                    conversation_id, awb, ndr_id, reason_code, brand, city,
                    payment_mode, cod_amount, preferred_language, language, state,
                    pending_action, collected_data_json, reminder_sent, turn_count,
                    write_status, last_error, tms_api_key, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.conversation_id,
                    record.awb,
                    record.ndr_id,
                    record.reason_code,
                    record.brand,
                    record.city,
                    record.payment_mode,
                    record.cod_amount,
                    record.preferred_language.value if record.preferred_language else None,
                    record.language.value,
                    record.state.value,
                    record.pending_action,
                    json.dumps(record.collected_data, ensure_ascii=False),
                    1 if record.reminder_sent else 0,
                    record.turn_count,
                    record.write_status,
                    record.last_error,
                    tms_api_key,
                    record.created_at,
                    record.updated_at,
                ),
            )
            for msg in record.messages:
                self._conn.execute(
                    """
                    INSERT INTO conversation_messages (conversation_id, role, text, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (record.conversation_id, msg.role, msg.text, msg.created_at),
                )
            self._conn.commit()
        return record

    def append_message(self, conversation_id: str, role: str, text: str) -> ConversationMessage:
        msg = ConversationMessage(role=role, text=text, created_at=_utc_now())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO conversation_messages (conversation_id, role, text, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (conversation_id, msg.role, msg.text, msg.created_at),
            )
            self._conn.commit()
        return msg

    def save(self, record: ConversationRecord) -> ConversationRecord:
        record.updated_at = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                UPDATE conversations
                SET language = ?, state = ?, pending_action = ?,
                    collected_data_json = ?, reminder_sent = ?, turn_count = ?,
                    write_status = ?, last_error = ?, updated_at = ?
                WHERE conversation_id = ?
                """,
                (
                    record.language.value,
                    record.state.value,
                    record.pending_action,
                    json.dumps(record.collected_data, ensure_ascii=False),
                    1 if record.reminder_sent else 0,
                    record.turn_count,
                    record.write_status,
                    record.last_error,
                    record.updated_at,
                    record.conversation_id,
                ),
            )
            self._conn.commit()
        return record

    def get(self, conversation_id: str) -> tuple[ConversationRecord, str | None] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM conversations WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if row is None:
                return None
            msg_rows = self._conn.execute(
                """
                SELECT role, text, created_at
                FROM conversation_messages
                WHERE conversation_id = ?
                ORDER BY id ASC
                """,
                (conversation_id,),
            ).fetchall()

        messages = [
            ConversationMessage(role=m["role"], text=m["text"], created_at=m["created_at"])
            for m in msg_rows
        ]
        record = ConversationRecord(
            conversation_id=row["conversation_id"],
            awb=row["awb"],
            ndr_id=row["ndr_id"],
            reason_code=row["reason_code"],
            brand=row["brand"],
            city=row["city"],
            payment_mode=row["payment_mode"],
            cod_amount=row["cod_amount"],
            preferred_language=Language(row["preferred_language"]) if row["preferred_language"] else None,
            language=Language(row["language"]),
            state=ConversationState(row["state"]),
            pending_action=row["pending_action"],
            collected_data=json.loads(row["collected_data_json"]),
            reminder_sent=bool(row["reminder_sent"]),
            turn_count=row["turn_count"],
            write_status=row["write_status"],
            last_error=row["last_error"],
            messages=messages,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
        return record, row["tms_api_key"]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
