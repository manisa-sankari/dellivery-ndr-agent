"""Persistent SQLite conversation state machine."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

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
    ConversationState.ESCALATED: frozenset({
        ConversationState.AWAITING_CUSTOMER,
        ConversationState.COLLECTING_INFORMATION,
        ConversationState.AWAITING_CONFIRMATION,
        ConversationState.RESOLVED,
        ConversationState.CLOSED,
    }),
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


class ConversationPausedError(RuntimeError):
    """Raised when an automated response races with a human handoff."""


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

    @property
    def database_path(self) -> str:
        return self._db_path

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA secure_delete = ON")
            if self._db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    conversation_id TEXT PRIMARY KEY,
                    awb TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'evaluation',
                    tms_credential_ref TEXT,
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
                    automation_paused INTEGER NOT NULL DEFAULT 0,
                    human_owner_id TEXT,
                    human_owned_at TEXT,
                    resume_state TEXT,
                    escalation_reason TEXT,
                    waiting_generation INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(conversations)").fetchall()
            }
            if "tenant_id" not in columns:
                self._conn.execute(
                    "ALTER TABLE conversations ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'evaluation'"
                )
            if "tms_credential_ref" not in columns:
                self._conn.execute(
                    "ALTER TABLE conversations ADD COLUMN tms_credential_ref TEXT"
                )
            for name, definition in (
                ("automation_paused", "INTEGER NOT NULL DEFAULT 0"),
                ("human_owner_id", "TEXT"),
                ("human_owned_at", "TEXT"),
                ("resume_state", "TEXT"),
                ("escalation_reason", "TEXT"),
                ("waiting_generation", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    self._conn.execute(f"ALTER TABLE conversations ADD COLUMN {name} {definition}")
            if "tms_api_key" in columns:
                self._conn.execute("UPDATE conversations SET tms_api_key = NULL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    delivery_status TEXT
                )
                """
            )
            message_columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(conversation_messages)").fetchall()
            }
            if "delivery_status" not in message_columns:
                self._conn.execute(
                    "ALTER TABLE conversation_messages ADD COLUMN delivery_status TEXT"
                )
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS reminder_jobs (
                    job_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    cycle_id INTEGER NOT NULL,
                    scheduled_at TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN ('pending', 'sending', 'sent', 'recorded',
                                   'failed', 'uncertain', 'cancelled')
                    ),
                    reminder_count INTEGER NOT NULL DEFAULT 0,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    lease_until TEXT,
                    sent_at TEXT,
                    escalation_due_at TEXT,
                    escalation_status TEXT NOT NULL DEFAULT 'not_scheduled'
                        CHECK (escalation_status IN (
                            'not_scheduled', 'pending', 'created', 'cancelled'
                        )),
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (tenant_id, conversation_id, cycle_id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_one_sent_reminder_per_cycle
                    ON reminder_jobs (tenant_id, conversation_id, cycle_id)
                    WHERE status = 'sent';
                CREATE INDEX IF NOT EXISTS idx_reminder_jobs_due
                    ON reminder_jobs (status, due_at, escalation_status, escalation_due_at);
                CREATE TABLE IF NOT EXISTS operations_cases (
                    case_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    cycle_id INTEGER NOT NULL,
                    awb TEXT,
                    ndr_id TEXT,
                    escalation_reason TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN ('pending', 'assigned', 'in_progress',
                                   'resolved', 'cancelled')
                    ),
                    assigned_operator_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    claimed_at TEXT,
                    released_at TEXT,
                    resolved_at TEXT,
                    dedupe_key TEXT NOT NULL,
                    UNIQUE (tenant_id, dedupe_key)
                );
                CREATE INDEX IF NOT EXISTS idx_operations_cases_queue
                    ON operations_cases (tenant_id, status, created_at);
                CREATE UNIQUE INDEX IF NOT EXISTS idx_operations_one_active_case
                    ON operations_cases (tenant_id, conversation_id)
                    WHERE status IN ('pending', 'assigned', 'in_progress');
                CREATE TABLE IF NOT EXISTS workflow_audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    conversation_id TEXT,
                    case_id TEXT,
                    event_type TEXT NOT NULL,
                    actor_id TEXT,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_workflow_audit_tenant
                    ON workflow_audit_events (tenant_id, created_at);
                CREATE TABLE IF NOT EXISTS outbound_message_attempts (
                    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    case_id TEXT,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    provider_message_id TEXT,
                    actor_id TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )
            self._conn.execute(
                "UPDATE conversations SET automation_paused = 1 WHERE state = 'ESCALATED'"
            )
            self._conn.commit()

    def create(
        self,
        record: ConversationRecord,
        *,
        credential_ref: str,
    ) -> ConversationRecord:
        existing_id: str | None = None
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if record.ndr_id:
                    existing = self._conn.execute(
                        """
                        SELECT conversation_id
                        FROM conversations
                        WHERE tenant_id = ? AND ndr_id = ?
                        ORDER BY created_at ASC
                        LIMIT 1
                        """,
                        (record.tenant_id, record.ndr_id),
                    ).fetchone()
                    if existing is not None:
                        existing_id = existing["conversation_id"]
                if existing_id is None:
                    self._conn.execute(
                        """
                        INSERT INTO conversations (
                            conversation_id, awb, tenant_id, tms_credential_ref,
                            ndr_id, reason_code, brand, city,
                            payment_mode, cod_amount, preferred_language, language, state,
                            pending_action, collected_data_json, reminder_sent, turn_count,
                            write_status, last_error, automation_paused, human_owner_id,
                            human_owned_at, resume_state, escalation_reason, waiting_generation,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record.conversation_id,
                            record.awb,
                            record.tenant_id,
                            credential_ref,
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
                            1 if record.automation_paused else 0,
                            record.human_owner_id,
                            record.human_owned_at,
                            record.resume_state.value if record.resume_state else None,
                            record.escalation_reason,
                            record.waiting_generation,
                            record.created_at,
                            record.updated_at,
                        ),
                    )
                    for msg in record.messages:
                        self._conn.execute(
                            """
                            INSERT INTO conversation_messages (
                                conversation_id, role, text, created_at, delivery_status
                            ) VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                record.conversation_id,
                                msg.role,
                                msg.text,
                                msg.created_at,
                                msg.delivery_status,
                            ),
                        )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        if existing_id is not None:
            existing_record = self.get(existing_id, tenant_id=record.tenant_id)
            if existing_record is None:
                raise RuntimeError("existing NDR conversation disappeared")
            return existing_record[0]
        return record

    def append_message(
        self,
        conversation_id: str,
        role: Literal["agent", "customer", "operator", "system"],
        text: str,
        *,
        tenant_id: str,
    ) -> ConversationMessage:
        msg = ConversationMessage(role=role, text=text, created_at=_utc_now())
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """
                    SELECT automation_paused, human_owner_id, state, resume_state
                    FROM conversations WHERE conversation_id = ? AND tenant_id = ?
                    """,
                    (conversation_id, tenant_id),
                ).fetchone()
                if row is None:
                    raise KeyError("conversation not found")
                self._conn.execute(
                    """
                    INSERT INTO conversation_messages (
                        conversation_id, role, text, created_at, delivery_status
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (conversation_id, role, text, msg.created_at, None),
                )
                if role == "customer":
                    now = msg.created_at
                    self._conn.execute(
                        """
                        UPDATE conversations
                        SET waiting_generation = waiting_generation + 1,
                            turn_count = turn_count + 1,
                            reminder_sent = 0,
                            updated_at = ?
                        WHERE conversation_id = ? AND tenant_id = ?
                        """,
                        (now, conversation_id, tenant_id),
                    )
                    self._conn.execute(
                        """
                        UPDATE reminder_jobs
                        SET status = CASE WHEN status IN ('pending', 'sending')
                                          THEN 'cancelled' ELSE status END,
                            escalation_status = CASE WHEN escalation_status = 'pending'
                                                     THEN 'cancelled' ELSE escalation_status END,
                            updated_at = ?
                        WHERE tenant_id = ? AND conversation_id = ?
                        """,
                        (now, tenant_id, conversation_id),
                    )
                    pending_no_response = self._conn.execute(
                        """
                        SELECT case_id FROM operations_cases
                        WHERE tenant_id = ? AND conversation_id = ?
                          AND escalation_reason = 'no_response' AND status = 'pending'
                        """,
                        (tenant_id, conversation_id),
                    ).fetchone()
                    if pending_no_response and not row["human_owner_id"]:
                        self._conn.execute(
                            """
                            UPDATE operations_cases
                            SET status = 'cancelled', updated_at = ?
                            WHERE case_id = ?
                            """,
                            (now, pending_no_response["case_id"]),
                        )
                        self._conn.execute(
                            """
                            UPDATE reminder_jobs
                            SET escalation_status = 'cancelled', updated_at = ?
                            WHERE tenant_id = ? AND conversation_id = ?
                              AND escalation_status = 'created'
                            """,
                            (now, tenant_id, conversation_id),
                        )
                        self._conn.execute(
                            """
                            UPDATE conversations
                            SET state = COALESCE(resume_state, 'AWAITING_CUSTOMER'),
                                resume_state = NULL, escalation_reason = NULL,
                                automation_paused = 0
                            WHERE conversation_id = ? AND tenant_id = ?
                            """,
                            (conversation_id, tenant_id),
                        )
                        row = dict(row)
                        row["automation_paused"] = 0
                        row["state"] = row["resume_state"] or "AWAITING_CUSTOMER"
                        self._conn.execute(
                            """
                            INSERT INTO workflow_audit_events (
                                tenant_id, conversation_id, case_id, event_type,
                                actor_id, details_json, created_at
                            ) VALUES (?, ?, ?, 'case_cancelled', NULL, '{}', ?)
                            """,
                            (tenant_id, conversation_id, pending_no_response["case_id"], now),
                        )
                    self._conn.execute(
                        """
                        INSERT INTO workflow_audit_events (
                            tenant_id, conversation_id, event_type, actor_id,
                            details_json, created_at
                        ) VALUES (?, ?, 'customer_replied', NULL, '{}', ?)
                        """,
                        (tenant_id, conversation_id, now),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return msg

    def save(self, record: ConversationRecord) -> ConversationRecord:
        record.updated_at = _utc_now()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                current = self._conn.execute(
                    """
                    SELECT automation_paused, human_owner_id, state
                    FROM conversations WHERE conversation_id = ? AND tenant_id = ?
                    """,
                    (record.conversation_id, record.tenant_id),
                ).fetchone()
                if current is None:
                    raise KeyError("conversation not found")
                if current["automation_paused"] or current["human_owner_id"]:
                    raise ConversationPausedError("conversation is owned by human operations")
                resume_state = record.resume_state.value if record.resume_state else None
                is_escalated = record.state == ConversationState.ESCALATED
                cursor = self._conn.execute(
                    """
                    UPDATE conversations
                    SET language = ?, state = ?, pending_action = ?,
                        collected_data_json = ?, reminder_sent = ?, turn_count = ?,
                        write_status = ?, last_error = ?, updated_at = ?,
                        automation_paused = CASE WHEN ? THEN 1 ELSE automation_paused END,
                        resume_state = CASE WHEN ? THEN COALESCE(resume_state, ?) ELSE resume_state END,
                        escalation_reason = CASE WHEN ? THEN ? ELSE escalation_reason END
                    WHERE conversation_id = ? AND tenant_id = ?
                      AND automation_paused = 0 AND human_owner_id IS NULL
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
                        1 if is_escalated else 0,
                        1 if is_escalated else 0,
                        resume_state,
                        1 if is_escalated else 0,
                        record.escalation_reason,
                        record.conversation_id,
                        record.tenant_id,
                    ),
                )
                if cursor.rowcount == 0:
                    raise ConversationPausedError("conversation is owned by human operations")
                if record.state in {
                    ConversationState.RESOLVED,
                    ConversationState.REFUSED,
                    ConversationState.OPTED_OUT,
                    ConversationState.CLOSED,
                }:
                    now = record.updated_at
                    self._conn.execute(
                        """
                        UPDATE reminder_jobs
                        SET status = CASE WHEN status IN ('pending', 'sending')
                                          THEN 'cancelled' ELSE status END,
                            escalation_status = CASE WHEN escalation_status = 'pending'
                                                     THEN 'cancelled' ELSE escalation_status END,
                            updated_at = ?
                        WHERE tenant_id = ? AND conversation_id = ?
                        """,
                        (now, record.tenant_id, record.conversation_id),
                    )
                    self._conn.execute(
                        """
                        UPDATE operations_cases
                        SET status = 'cancelled', updated_at = ?
                        WHERE tenant_id = ? AND conversation_id = ?
                          AND escalation_reason = 'no_response' AND status = 'pending'
                        """,
                        (now, record.tenant_id, record.conversation_id),
                    )
                    self._conn.execute(
                        """
                        INSERT INTO workflow_audit_events (
                            tenant_id, conversation_id, event_type, actor_id,
                            details_json, created_at
                        ) VALUES (?, ?, 'reminder_cancelled', NULL, '{}', ?)
                        """,
                        (record.tenant_id, record.conversation_id, now),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return record

    def append_automated_message(
        self,
        conversation_id: str,
        text: str,
        *,
        tenant_id: str,
    ) -> ConversationMessage | None:
        msg = ConversationMessage(role="agent", text=text, created_at=_utc_now())
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """
                    SELECT 1 FROM conversations
                    WHERE conversation_id = ? AND tenant_id = ?
                      AND automation_paused = 0 AND human_owner_id IS NULL
                    """,
                    (conversation_id, tenant_id),
                ).fetchone()
                if row is None:
                    self._conn.rollback()
                    return None
                self._conn.execute(
                    """
                    INSERT INTO conversation_messages (
                        conversation_id, role, text, created_at, delivery_status
                    ) VALUES (?, 'agent', ?, ?, NULL)
                    """,
                    (conversation_id, text, msg.created_at),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return msg

    def get(
        self,
        conversation_id: str,
        *,
        tenant_id: str,
    ) -> tuple[ConversationRecord, str | None] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM conversations WHERE conversation_id = ? AND tenant_id = ?",
                (conversation_id, tenant_id),
            ).fetchone()
            if row is None:
                return None
            msg_rows = self._conn.execute(
                """
                SELECT role, text, created_at
                     , delivery_status
                FROM conversation_messages
                WHERE conversation_id = ?
                ORDER BY id ASC
                """,
                (conversation_id,),
            ).fetchall()

        messages = [
            ConversationMessage(
                role=m["role"],
                text=m["text"],
                created_at=m["created_at"],
                delivery_status=m["delivery_status"],
            )
            for m in msg_rows
        ]
        record = ConversationRecord(
            conversation_id=row["conversation_id"],
            awb=row["awb"],
            tenant_id=row["tenant_id"],
            tms_credential_ref=row["tms_credential_ref"],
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
            waiting_generation=row["waiting_generation"],
            automation_paused=bool(row["automation_paused"]),
            human_owner_id=row["human_owner_id"],
            human_owned_at=row["human_owned_at"],
            resume_state=ConversationState(row["resume_state"]) if row["resume_state"] else None,
            escalation_reason=row["escalation_reason"],
            write_status=row["write_status"],
            last_error=row["last_error"],
            messages=messages,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
        return record, row["tms_credential_ref"]

    def list_conversations(
        self,
        tenant_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
        search: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        if not tenant_id.strip():
            raise ValueError("tenant_id is required")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer from 1 to 500")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        if status is not None and status not in {state.value for state in ConversationState}:
            raise ValueError("status is not a valid conversation state")

        conditions = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        if status is not None:
            conditions.append("state = ?")
            params.append(status)
        if search and search.strip():
            escaped = search.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_")
            pattern = f"%{escaped}%"
            conditions.append(
                "(awb LIKE ? COLLATE NOCASE ESCAPE '!' "
                "OR COALESCE(ndr_id, '') LIKE ? COLLATE NOCASE ESCAPE '!')"
            )
            params.extend((pattern, pattern))

        where_clause = " AND ".join(conditions)
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) FROM conversations WHERE {where_clause}",
                tuple(params),
            ).fetchone()[0]
            rows = self._conn.execute(
                f"""
                SELECT conversation_id, awb, ndr_id, state AS status,
                       reason_code, created_at, updated_at
                FROM conversations
                WHERE {where_clause}
                ORDER BY updated_at DESC, conversation_id ASC
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()
        return [dict(row) for row in rows], total

    def close(self) -> None:
        with self._lock:
            self._conn.close()
