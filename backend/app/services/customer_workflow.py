"""Durable reminder, handoff, and operator-queue workflows."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.models.conversation import ConversationState
from app.services.messaging import (
    DeliveryStatus,
    MessagingAdapter,
)

log = logging.getLogger("ndr.customer_workflow")

WAITING_STATES = frozenset({
    ConversationState.AWAITING_CUSTOMER.value,
    ConversationState.COLLECTING_INFORMATION.value,
    ConversationState.AWAITING_CONFIRMATION.value,
})
VALID_CASE_STATUSES = frozenset({
    "pending", "assigned", "in_progress", "resolved", "cancelled",
})
VALID_ESCALATION_REASONS = frozenset({
    "no_response",
    "ai_uncertainty",
    "tms_error",
    "tms_uncertain",
    "unsupported_request",
    "customer_requested_human",
    "partial_tms_write",
    "reminder_delivery_failed",
    "reminder_delivery_uncertain",
    "delivery_unavailable",
    "brand_policy_restriction",
})
VALID_RESOLUTION_OUTCOMES = frozenset({
    "customer_guidance_provided",
    "follow_up_scheduled",
    "issue_resolved",
    "no_action_required",
    "duplicate_case",
})
CASE_TRANSITIONS = {
    "pending": frozenset({"assigned", "cancelled"}),
    "assigned": frozenset({"pending", "in_progress", "resolved", "cancelled"}),
    "in_progress": frozenset({"pending", "resolved", "cancelled"}),
    "resolved": frozenset(),
    "cancelled": frozenset(),
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime | None = None) -> str:
    return (value or _utc_now()).isoformat()


def _delivery_status(result: Any) -> DeliveryStatus:
    value = getattr(result, "status", None)
    try:
        return DeliveryStatus(value)
    except (TypeError, ValueError):
        return DeliveryStatus.UNCERTAIN


@dataclass(frozen=True)
class OperationsCase:
    case_id: str
    tenant_id: str
    conversation_id: str
    cycle_id: int
    awb: str | None
    ndr_id: str | None
    escalation_reason: str
    priority: str
    status: str
    assigned_operator_id: str | None
    created_at: str
    updated_at: str
    claimed_at: str | None
    released_at: str | None
    resolved_at: str | None
    resolution_outcome: str | None


class WorkflowConflictError(ValueError):
    """Raised when an operator attempts an invalid workflow transition."""


class WorkflowForbiddenError(PermissionError):
    """Raised when an operator does not own the active case."""


class WorkflowStore:
    """SQLite-backed scheduler state, operations queue, and audit trail."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        connection: sqlite3.Connection | None = None,
        lock: Any | None = None,
    ) -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = lock or threading.RLock()
        self._owns_connection = connection is None
        self._conn = (
            connection
            if connection is not None
            else sqlite3.connect(self._db_path, check_same_thread=False, timeout=30)
        )
        self._conn.row_factory = sqlite3.Row
        if self._db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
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
                resolution_outcome TEXT,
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
        case_columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(operations_cases)")
        }
        if "resolution_outcome" not in case_columns:
            self._conn.execute(
                "ALTER TABLE operations_cases ADD COLUMN resolution_outcome TEXT"
            )
        self._conn.commit()

    @staticmethod
    def _case(row: sqlite3.Row | None) -> OperationsCase | None:
        if row is None:
            return None
        return OperationsCase(
            case_id=row["case_id"],
            tenant_id=row["tenant_id"],
            conversation_id=row["conversation_id"],
            cycle_id=row["cycle_id"],
            awb=row["awb"],
            ndr_id=row["ndr_id"],
            escalation_reason=row["escalation_reason"],
            priority=row["priority"],
            status=row["status"],
            assigned_operator_id=row["assigned_operator_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            claimed_at=row["claimed_at"],
            released_at=row["released_at"],
            resolved_at=row["resolved_at"],
            resolution_outcome=row["resolution_outcome"],
        )

    def _audit(
        self,
        tenant_id: str,
        conversation_id: str | None,
        event_type: str,
        *,
        case_id: str | None = None,
        actor_id: str | None = None,
        details: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO workflow_audit_events (
                tenant_id, conversation_id, case_id, event_type,
                actor_id, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tenant_id,
                conversation_id,
                case_id,
                event_type,
                actor_id,
                json.dumps(details or {}, sort_keys=True),
                created_at or _timestamp(),
            ),
        )

    def _create_case_locked(
        self,
        tenant_id: str,
        conversation_id: str,
        cycle_id: int,
        reason: str,
        priority: str,
        *,
        now: str,
    ) -> OperationsCase:
        existing = self._conn.execute(
            """
            SELECT * FROM operations_cases
            WHERE tenant_id = ? AND conversation_id = ?
              AND status IN ('pending', 'assigned', 'in_progress')
            """,
            (tenant_id, conversation_id),
        ).fetchone()
        if existing is not None:
            return self._case(existing)  # type: ignore[return-value]

        conversation = self._conn.execute(
            """
            SELECT awb, ndr_id, state, resume_state
            FROM conversations WHERE tenant_id = ? AND conversation_id = ?
            """,
            (tenant_id, conversation_id),
        ).fetchone()
        if conversation is None:
            raise KeyError("conversation not found")
        case_id = uuid.uuid4().hex
        dedupe_key = f"{conversation_id}:{cycle_id}:{reason}"
        self._conn.execute(
            """
            INSERT INTO operations_cases (
                case_id, tenant_id, conversation_id, cycle_id, awb, ndr_id,
                escalation_reason, priority, status, assigned_operator_id,
                created_at, updated_at, claimed_at, released_at, resolved_at, dedupe_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, ?, NULL, NULL, NULL, ?)
            ON CONFLICT(tenant_id, dedupe_key) DO NOTHING
            """,
            (
                case_id,
                tenant_id,
                conversation_id,
                cycle_id,
                conversation["awb"],
                conversation["ndr_id"],
                reason,
                priority,
                now,
                now,
                dedupe_key,
            ),
        )
        case = self._conn.execute(
            """
            SELECT * FROM operations_cases
            WHERE tenant_id = ? AND dedupe_key = ?
            """,
            (tenant_id, dedupe_key),
        ).fetchone()
        if case is None:
            active = self._conn.execute(
                """
                SELECT * FROM operations_cases
                WHERE tenant_id = ? AND conversation_id = ?
                  AND status IN ('pending', 'assigned', 'in_progress')
                """,
                (tenant_id, conversation_id),
            ).fetchone()
            if active is None:
                raise RuntimeError("operations case could not be persisted")
            return self._case(active)  # type: ignore[return-value]

        self._conn.execute(
            """
            UPDATE conversations
            SET state = 'ESCALATED', automation_paused = 1,
                resume_state = COALESCE(resume_state, state),
                escalation_reason = ?, updated_at = ?
            WHERE tenant_id = ? AND conversation_id = ?
            """,
            (reason, now, tenant_id, conversation_id),
        )
        self._cancel_reminders_locked(tenant_id, conversation_id, now)
        self._audit(
            tenant_id,
            conversation_id,
            "escalation_created",
            case_id=case["case_id"],
            details={"reason": reason, "priority": priority},
            created_at=now,
        )
        return self._case(case)  # type: ignore[return-value]

    def schedule_waiting(self, tenant_id: str, conversation_id: str, delay_seconds: float) -> bool:
        if (
            isinstance(delay_seconds, bool)
            or not isinstance(delay_seconds, (int, float))
            or not math.isfinite(delay_seconds)
            or delay_seconds <= 0
        ):
            raise ValueError("reminder delay must be a positive finite number")
        now = _utc_now()
        scheduled_at = _timestamp(now)
        due_at = _timestamp(now + timedelta(seconds=delay_seconds))
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                conversation = self._conn.execute(
                    """
                    SELECT state, automation_paused, human_owner_id, waiting_generation
                    FROM conversations WHERE tenant_id = ? AND conversation_id = ?
                    """,
                    (tenant_id, conversation_id),
                ).fetchone()
                if conversation is None:
                    raise KeyError("conversation not found")
                if (
                    conversation["state"] not in WAITING_STATES
                    or conversation["automation_paused"]
                    or conversation["human_owner_id"]
                    or not self._has_current_agent_wait_locked(
                        tenant_id,
                        conversation_id,
                    )
                ):
                    self._conn.commit()
                    return False
                cycle_id = conversation["waiting_generation"]
                cursor = self._conn.execute(
                    """
                    INSERT INTO reminder_jobs (
                        job_id, tenant_id, conversation_id, cycle_id,
                        scheduled_at, due_at, status, reminder_count,
                        attempt_count, lease_until, sent_at, escalation_due_at,
                        escalation_status, last_error, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, 0, NULL, NULL, NULL,
                              'not_scheduled', NULL, ?, ?)
                    ON CONFLICT(tenant_id, conversation_id, cycle_id) DO NOTHING
                    """,
                    (
                        uuid.uuid4().hex,
                        tenant_id,
                        conversation_id,
                        cycle_id,
                        scheduled_at,
                        due_at,
                        scheduled_at,
                        scheduled_at,
                    ),
                )
                if cursor.rowcount == 1:
                    self._audit(
                        tenant_id,
                        conversation_id,
                        "reminder_scheduled",
                        details={"cycle_id": cycle_id, "due_at": due_at},
                        created_at=scheduled_at,
                    )
                self._conn.commit()
                return cursor.rowcount == 1
            except Exception:
                self._conn.rollback()
                raise

    def recover_waiting(self, delay_seconds: float) -> int:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT tenant_id, conversation_id
                FROM conversations c
                WHERE c.state IN ('AWAITING_CUSTOMER', 'COLLECTING_INFORMATION',
                                  'AWAITING_CONFIRMATION')
                  AND c.automation_paused = 0 AND c.human_owner_id IS NULL
                  AND EXISTS (
                      SELECT 1 FROM conversation_messages agent
                      WHERE agent.conversation_id = c.conversation_id
                        AND agent.role = 'agent'
                        AND NOT EXISTS (
                            SELECT 1 FROM conversation_messages customer
                            WHERE customer.conversation_id = c.conversation_id
                              AND customer.role = 'customer'
                              AND customer.id > agent.id
                        )
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM reminder_jobs j
                      WHERE j.tenant_id = c.tenant_id
                        AND j.conversation_id = c.conversation_id
                        AND j.cycle_id = c.waiting_generation
                  )
                """
            ).fetchall()
        return sum(
            self.schedule_waiting(row["tenant_id"], row["conversation_id"], delay_seconds)
            for row in rows
        )

    def _has_current_agent_wait_locked(
        self,
        tenant_id: str,
        conversation_id: str,
    ) -> bool:
        return self._conn.execute(
            """
            SELECT 1 FROM conversations c
            WHERE c.tenant_id = ? AND c.conversation_id = ?
              AND EXISTS (
                  SELECT 1 FROM conversation_messages agent
                  WHERE agent.conversation_id = c.conversation_id
                    AND agent.role = 'agent'
                    AND NOT EXISTS (
                        SELECT 1 FROM conversation_messages customer
                        WHERE customer.conversation_id = c.conversation_id
                          AND customer.role = 'customer'
                          AND customer.id > agent.id
                    )
              )
            """,
            (tenant_id, conversation_id),
        ).fetchone() is not None

    def make_reminder_due(self, tenant_id: str, conversation_id: str) -> bool:
        now = _timestamp()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                conversation = self._conn.execute(
                    """
                    SELECT state, automation_paused, human_owner_id, waiting_generation
                    FROM conversations WHERE tenant_id = ? AND conversation_id = ?
                    """,
                    (tenant_id, conversation_id),
                ).fetchone()
                if conversation is None:
                    raise KeyError("conversation not found")
                if (
                    conversation["state"] not in WAITING_STATES
                    or conversation["automation_paused"]
                    or conversation["human_owner_id"]
                    or not self._has_current_agent_wait_locked(
                        tenant_id,
                        conversation_id,
                    )
                ):
                    self._conn.commit()
                    return False
                cycle_id = conversation["waiting_generation"]
                existing = self._conn.execute(
                    """
                    SELECT status FROM reminder_jobs
                    WHERE tenant_id = ? AND conversation_id = ? AND cycle_id = ?
                    """,
                    (tenant_id, conversation_id, cycle_id),
                ).fetchone()
                if existing and existing["status"] != "pending":
                    self._conn.commit()
                    return False
                if existing:
                    self._conn.execute(
                        """
                        UPDATE reminder_jobs SET due_at = ?, updated_at = ?
                        WHERE tenant_id = ? AND conversation_id = ? AND cycle_id = ?
                          AND status = 'pending'
                        """,
                        (now, now, tenant_id, conversation_id, cycle_id),
                    )
                else:
                    self._conn.execute(
                        """
                        INSERT INTO reminder_jobs (
                            job_id, tenant_id, conversation_id, cycle_id,
                            scheduled_at, due_at, status, reminder_count,
                            attempt_count, escalation_status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, 0,
                                  'not_scheduled', ?, ?)
                        """,
                        (
                            uuid.uuid4().hex,
                            tenant_id,
                            conversation_id,
                            cycle_id,
                            now,
                            now,
                            now,
                            now,
                        ),
                    )
                    self._audit(
                        tenant_id,
                        conversation_id,
                        "reminder_scheduled",
                        details={"cycle_id": cycle_id, "due_at": now},
                        created_at=now,
                    )
                self._conn.commit()
                return True
            except Exception:
                self._conn.rollback()
                raise

    def record_initial_delivery(
        self,
        tenant_id: str,
        conversation_id: str,
        text: str,
        adapter: MessagingAdapter,
    ) -> DeliveryStatus:
        now = _timestamp()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """
                    SELECT automation_paused, human_owner_id
                    FROM conversations WHERE tenant_id = ? AND conversation_id = ?
                    """,
                    (tenant_id, conversation_id),
                ).fetchone()
                if row is None:
                    raise KeyError("conversation not found")
                if row["automation_paused"] or row["human_owner_id"]:
                    self._conn.commit()
                    return DeliveryStatus.FAILED
                try:
                    result = adapter.send_initial(tenant_id, conversation_id, text)
                    status = _delivery_status(result)
                except Exception as exc:
                    status = DeliveryStatus.UNCERTAIN
                    error = type(exc).__name__
                else:
                    error = None
                provider_id = getattr(result, "provider_message_id", None) if "result" in locals() else None
                self._conn.execute(
                    """
                    INSERT INTO outbound_message_attempts (
                        tenant_id, conversation_id, kind, status,
                        provider_message_id, actor_id, created_at
                    ) VALUES (?, ?, 'initial', ?, ?, NULL, ?)
                    """,
                    (tenant_id, conversation_id, status.value, provider_id, now),
                )
                self._conn.execute(
                    """
                    UPDATE conversation_messages
                    SET delivery_status = ?
                    WHERE id = (
                        SELECT id FROM conversation_messages
                        WHERE conversation_id = ? AND role = 'agent'
                        ORDER BY id ASC LIMIT 1
                    )
                    """,
                    (status.value, conversation_id),
                )
                if status != DeliveryStatus.CONFIRMED:
                    self._audit(
                        tenant_id,
                        conversation_id,
                        "initial_message_not_confirmed",
                        details={"status": status.value, "error": error},
                        created_at=now,
                    )
                self._conn.commit()
                return status
            except Exception:
                self._conn.rollback()
                raise

    def create_escalation(
        self,
        tenant_id: str,
        conversation_id: str,
        reason: str,
        priority: str = "normal",
    ) -> OperationsCase:
        if reason not in VALID_ESCALATION_REASONS:
            raise ValueError("unsupported escalation reason")
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """
                    SELECT waiting_generation FROM conversations
                    WHERE tenant_id = ? AND conversation_id = ?
                    """,
                    (tenant_id, conversation_id),
                ).fetchone()
                if row is None:
                    raise KeyError("conversation not found")
                case = self._create_case_locked(
                    tenant_id,
                    conversation_id,
                    row["waiting_generation"],
                    reason,
                    priority,
                    now=_timestamp(),
                )
                self._conn.commit()
                return case
            except Exception:
                self._conn.rollback()
                raise

    def recover_escalations(self) -> int:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT c.tenant_id, c.conversation_id, c.waiting_generation,
                       c.escalation_reason
                FROM conversations c
                WHERE c.state = 'ESCALATED'
                  AND NOT EXISTS (
                      SELECT 1 FROM operations_cases q
                      WHERE q.tenant_id = c.tenant_id
                        AND q.conversation_id = c.conversation_id
                        AND q.status IN ('pending', 'assigned', 'in_progress')
                  )
                """
            ).fetchall()
        created = 0
        for row in rows:
            self.create_escalation(
                row["tenant_id"],
                row["conversation_id"],
                row["escalation_reason"] or "customer_requested_human",
            )
            created += 1
        return created

    def recover_expired_sends(self, now: datetime | None = None) -> int:
        current = now or _utc_now()
        timestamp = _timestamp(current)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    """
                    SELECT tenant_id, conversation_id, cycle_id
                    FROM reminder_jobs
                    WHERE status = 'sending' AND lease_until <= ?
                    """,
                    (timestamp,),
                ).fetchall()
                for row in rows:
                    self._conn.execute(
                        """
                        UPDATE reminder_jobs
                        SET status = 'uncertain', last_error = 'delivery_outcome_uncertain',
                            lease_until = NULL, updated_at = ?
                        WHERE tenant_id = ? AND conversation_id = ? AND cycle_id = ?
                        """,
                        (
                            timestamp,
                            row["tenant_id"],
                            row["conversation_id"],
                            row["cycle_id"],
                        ),
                    )
                    self._create_case_locked(
                        row["tenant_id"],
                        row["conversation_id"],
                        row["cycle_id"],
                        "reminder_delivery_uncertain",
                        "high",
                        now=timestamp,
                    )
                    self._audit(
                        row["tenant_id"],
                        row["conversation_id"],
                        "reminder_delivery_uncertain",
                        details={"cycle_id": row["cycle_id"]},
                        created_at=timestamp,
                    )
                self._conn.commit()
                return len(rows)
            except Exception:
                self._conn.rollback()
                raise

    def _eligible_job_locked(self, row: sqlite3.Row) -> bool:
        conversation = self._conn.execute(
            """
            SELECT state, automation_paused, human_owner_id, waiting_generation
            FROM conversations WHERE tenant_id = ? AND conversation_id = ?
            """,
            (row["tenant_id"], row["conversation_id"]),
        ).fetchone()
        return bool(
            conversation
            and conversation["state"] in WAITING_STATES
            and not conversation["automation_paused"]
            and not conversation["human_owner_id"]
            and conversation["waiting_generation"] == row["cycle_id"]
            and self._has_current_agent_wait_locked(
                row["tenant_id"],
                row["conversation_id"],
            )
        )

    def _claim_due_reminders(self, now: datetime, lease_seconds: float) -> list[str]:
        timestamp = _timestamp(now)
        lease_until = _timestamp(now + timedelta(seconds=lease_seconds))
        claimed: list[str] = []
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    """
                    SELECT * FROM reminder_jobs
                    WHERE status = 'pending' AND due_at <= ?
                    ORDER BY due_at, job_id
                    LIMIT 100
                    """,
                    (timestamp,),
                ).fetchall()
                for row in rows:
                    if not self._eligible_job_locked(row):
                        self._conn.execute(
                            """
                            UPDATE reminder_jobs
                            SET status = 'cancelled', escalation_status = 'cancelled',
                                updated_at = ?
                            WHERE job_id = ? AND status = 'pending'
                            """,
                            (timestamp, row["job_id"]),
                        )
                        continue
                    cursor = self._conn.execute(
                        """
                        UPDATE reminder_jobs
                        SET status = 'sending', attempt_count = attempt_count + 1,
                            lease_until = ?, updated_at = ?
                        WHERE job_id = ? AND status = 'pending'
                        """,
                        (lease_until, timestamp, row["job_id"]),
                    )
                    if cursor.rowcount == 1:
                        claimed.append(row["job_id"])
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return claimed

    def _deliver_reminder(
        self,
        job_id: str,
        adapter: MessagingAdapter,
        response_timeout_seconds: float,
        now: datetime,
    ) -> None:
        timestamp = _timestamp(now)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT * FROM reminder_jobs WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
                if row is None or row["status"] != "sending":
                    self._conn.commit()
                    return
                if not self._eligible_job_locked(row):
                    self._conn.execute(
                        """
                        UPDATE reminder_jobs
                        SET status = 'cancelled', escalation_status = 'cancelled',
                            lease_until = NULL, updated_at = ?
                        WHERE job_id = ?
                        """,
                        (timestamp, job_id),
                    )
                    self._conn.commit()
                    return
                conversation = self._conn.execute(
                    """
                    SELECT language FROM conversations
                    WHERE tenant_id = ? AND conversation_id = ?
                    """,
                    (row["tenant_id"], row["conversation_id"]),
                ).fetchone()
                from app.agent.prompts import reminder_message
                from app.models.conversation import Language

                try:
                    result = adapter.send_reminder(
                        row["tenant_id"],
                        row["conversation_id"],
                        reminder_message(Language(conversation["language"])),
                    )
                    status = _delivery_status(result)
                    error = None
                except Exception as exc:
                    status = DeliveryStatus.UNCERTAIN
                    error = type(exc).__name__
                    result = None
                text = reminder_message(Language(conversation["language"]))
                provider_id = getattr(result, "provider_message_id", None)
                next_status = {
                    DeliveryStatus.CONFIRMED: "sent",
                    DeliveryStatus.RECORDED: "recorded",
                    DeliveryStatus.FAILED: "failed",
                    DeliveryStatus.UNCERTAIN: "uncertain",
                }[status]
                escalation_at = (
                    _timestamp(now + timedelta(seconds=response_timeout_seconds))
                    if status == DeliveryStatus.CONFIRMED
                    else None
                )
                self._conn.execute(
                    """
                    UPDATE reminder_jobs
                    SET status = ?, reminder_count = ?, sent_at = ?,
                        escalation_due_at = ?, escalation_status = ?,
                        last_error = ?, lease_until = NULL, updated_at = ?
                    WHERE job_id = ?
                    """,
                    (
                        next_status,
                        1 if status == DeliveryStatus.CONFIRMED else 0,
                        timestamp if status == DeliveryStatus.CONFIRMED else None,
                        escalation_at,
                        "pending" if status == DeliveryStatus.CONFIRMED else "not_scheduled",
                        error,
                        timestamp,
                        job_id,
                    ),
                )
                self._conn.execute(
                    """
                    INSERT INTO outbound_message_attempts (
                        tenant_id, conversation_id, kind, status,
                        provider_message_id, actor_id, created_at
                    ) VALUES (?, ?, 'reminder', ?, ?, NULL, ?)
                    """,
                    (
                        row["tenant_id"],
                        row["conversation_id"],
                        status.value,
                        provider_id,
                        timestamp,
                    ),
                )
                if status == DeliveryStatus.CONFIRMED:
                    self._conn.execute(
                        """
                        UPDATE conversations SET reminder_sent = 1, updated_at = ?
                        WHERE tenant_id = ? AND conversation_id = ?
                        """,
                        (timestamp, row["tenant_id"], row["conversation_id"]),
                    )
                    self._conn.execute(
                        """
                        INSERT INTO conversation_messages (
                            conversation_id, role, text, created_at, delivery_status
                        ) VALUES (?, 'agent', ?, ?, 'confirmed')
                        """,
                        (row["conversation_id"], text, timestamp),
                    )
                    self._audit(
                        row["tenant_id"],
                        row["conversation_id"],
                        "reminder_delivery_confirmed",
                        details={"cycle_id": row["cycle_id"]},
                        created_at=timestamp,
                    )
                else:
                    failure_reason = (
                        "reminder_delivery_uncertain"
                        if status == DeliveryStatus.UNCERTAIN
                        else "reminder_delivery_failed"
                        if status == DeliveryStatus.FAILED
                        else "delivery_unavailable"
                    )
                    self._audit(
                        row["tenant_id"],
                        row["conversation_id"],
                        "reminder_delivery_uncertain"
                        if status == DeliveryStatus.UNCERTAIN
                        else "reminder_delivery_failed",
                        details={"cycle_id": row["cycle_id"], "status": status.value},
                        created_at=timestamp,
                    )
                    self._create_case_locked(
                        row["tenant_id"],
                        row["conversation_id"],
                        row["cycle_id"],
                        failure_reason,
                        "high",
                        now=timestamp,
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _escalate_due(self, now: datetime) -> int:
        timestamp = _timestamp(now)
        escalated = 0
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    """
                    SELECT * FROM reminder_jobs
                    WHERE status = 'sent' AND escalation_status = 'pending'
                      AND escalation_due_at <= ?
                    ORDER BY escalation_due_at
                    LIMIT 100
                    """,
                    (timestamp,),
                ).fetchall()
                for row in rows:
                    if self._eligible_job_locked(row):
                        self._create_case_locked(
                            row["tenant_id"],
                            row["conversation_id"],
                            row["cycle_id"],
                            "no_response",
                            "normal",
                            now=timestamp,
                        )
                        self._conn.execute(
                            """
                            UPDATE reminder_jobs
                            SET escalation_status = 'created', updated_at = ?
                            WHERE job_id = ?
                            """,
                            (timestamp, row["job_id"]),
                        )
                        escalated += 1
                    else:
                        self._conn.execute(
                            """
                            UPDATE reminder_jobs
                            SET escalation_status = 'cancelled', updated_at = ?
                            WHERE job_id = ?
                            """,
                            (timestamp, row["job_id"]),
                        )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return escalated

    def run_reminder_cycle(
        self,
        adapter: MessagingAdapter,
        *,
        initial_wait_seconds: float,
        response_timeout_seconds: float,
        lease_seconds: float = 300,
        now: datetime | None = None,
    ) -> dict[str, int]:
        current = now or _utc_now()
        self.recover_expired_sends(current)
        self.recover_escalations()
        recovered = self.recover_waiting(initial_wait_seconds)
        claimed = self._claim_due_reminders(current, lease_seconds)
        for job_id in claimed:
            self._deliver_reminder(
                job_id,
                adapter,
                response_timeout_seconds,
                current,
            )
        escalated = self._escalate_due(current)
        return {"recovered": recovered, "reminders": len(claimed), "escalated": escalated}

    def list_cases(
        self,
        tenant_id: str,
        *,
        statuses: tuple[str, ...] = ("pending", "assigned", "in_progress"),
        limit: int = 100,
        offset: int = 0,
        search: str | None = None,
    ) -> list[OperationsCase]:
        cases, _ = self.list_case_page(
            tenant_id,
            statuses=statuses,
            limit=limit,
            offset=offset,
            search=search,
        )
        return cases

    def list_case_page(
        self,
        tenant_id: str,
        *,
        statuses: tuple[str, ...] = ("pending", "assigned", "in_progress"),
        limit: int = 100,
        offset: int = 0,
        search: str | None = None,
    ) -> tuple[list[OperationsCase], int]:
        if not statuses or any(status not in VALID_CASE_STATUSES for status in statuses):
            raise ValueError("invalid case status filter")
        if not 1 <= limit <= 500:
            raise ValueError("limit must be from 1 to 500")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        normalized_search = search.strip() if search else ""
        if len(normalized_search) > 128:
            raise ValueError("search must not exceed 128 characters")
        placeholders = ",".join("?" for _ in statuses)
        search_clause = ""
        search_params: tuple[Any, ...] = ()
        if normalized_search:
            search_clause = """
                AND (awb LIKE ? ESCAPE '\\'
                     OR ndr_id LIKE ? ESCAPE '\\'
                     OR conversation_id LIKE ? ESCAPE '\\')
            """
            escaped = (
                normalized_search.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            search_params = (f"%{escaped}%",) * 3
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM operations_cases
                WHERE tenant_id = ? AND status IN ({placeholders})
                  {search_clause}
                ORDER BY CASE status WHEN 'pending' THEN 0
                                     WHEN 'assigned' THEN 1 ELSE 2 END,
                         created_at ASC
                LIMIT ?
                OFFSET ?
                """,
                (tenant_id, *statuses, *search_params, limit, offset),
            ).fetchall()
            count = self._conn.execute(
                f"""
                SELECT COUNT(*) FROM operations_cases
                WHERE tenant_id = ? AND status IN ({placeholders})
                  {search_clause}
                """,
                (tenant_id, *statuses, *search_params),
            ).fetchone()[0]
        return (
            [self._case(row) for row in rows if row is not None],  # type: ignore[misc]
            count,
        )

    def get_case(self, tenant_id: str, case_id: str) -> OperationsCase | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM operations_cases WHERE tenant_id = ? AND case_id = ?",
                (tenant_id, case_id),
            ).fetchone()
        return self._case(row)

    def claim_case(
        self,
        tenant_id: str,
        case_id: str,
        operator_id: str,
    ) -> OperationsCase:
        now = _timestamp()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """
                    SELECT * FROM operations_cases
                    WHERE tenant_id = ? AND case_id = ?
                    """,
                    (tenant_id, case_id),
                ).fetchone()
                if row is None:
                    raise KeyError("case not found")
                if row["status"] != "pending" or row["assigned_operator_id"]:
                    raise WorkflowConflictError("case is not available to claim")
                self._conn.execute(
                    """
                    UPDATE operations_cases
                    SET status = 'assigned', assigned_operator_id = ?,
                        claimed_at = ?, updated_at = ?
                    WHERE tenant_id = ? AND case_id = ? AND status = 'pending'
                    """,
                    (operator_id, now, now, tenant_id, case_id),
                )
                self._conn.execute(
                    """
                    UPDATE conversations
                    SET automation_paused = 1, human_owner_id = ?,
                        human_owned_at = COALESCE(human_owned_at, ?), updated_at = ?
                    WHERE tenant_id = ? AND conversation_id = ?
                    """,
                    (operator_id, now, now, tenant_id, row["conversation_id"]),
                )
                self._cancel_reminders_locked(tenant_id, row["conversation_id"], now)
                self._audit(
                    tenant_id,
                    row["conversation_id"],
                    "case_claimed",
                    case_id=case_id,
                    actor_id=operator_id,
                    created_at=now,
                )
                self._audit(
                    tenant_id,
                    row["conversation_id"],
                    "human_takeover",
                    case_id=case_id,
                    actor_id=operator_id,
                    created_at=now,
                )
                updated = self._conn.execute(
                    "SELECT * FROM operations_cases WHERE case_id = ?",
                    (case_id,),
                ).fetchone()
                self._conn.commit()
                return self._case(updated)  # type: ignore[return-value]
            except Exception:
                self._conn.rollback()
                raise

    def assign_case(
        self,
        tenant_id: str,
        case_id: str,
        actor_id: str,
        operator_id: str,
    ) -> OperationsCase:
        assignee = operator_id.strip()
        if not assignee or len(assignee) > 200:
            raise ValueError("operator id must contain 1 to 200 non-whitespace characters")
        now = _timestamp()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """
                    SELECT * FROM operations_cases
                    WHERE tenant_id = ? AND case_id = ?
                    """,
                    (tenant_id, case_id),
                ).fetchone()
                if row is None:
                    raise KeyError("case not found")
                if row["status"] != "pending" or row["assigned_operator_id"]:
                    raise WorkflowConflictError("only an unclaimed pending case can be assigned")
                self._conn.execute(
                    """
                    UPDATE operations_cases
                    SET status = 'assigned', assigned_operator_id = ?,
                        claimed_at = ?, updated_at = ?
                    WHERE tenant_id = ? AND case_id = ? AND status = 'pending'
                    """,
                    (assignee, now, now, tenant_id, case_id),
                )
                self._conn.execute(
                    """
                    UPDATE conversations
                    SET automation_paused = 1, human_owner_id = ?,
                        human_owned_at = COALESCE(human_owned_at, ?), updated_at = ?
                    WHERE tenant_id = ? AND conversation_id = ?
                    """,
                    (assignee, now, now, tenant_id, row["conversation_id"]),
                )
                self._cancel_reminders_locked(tenant_id, row["conversation_id"], now)
                self._audit(
                    tenant_id,
                    row["conversation_id"],
                    "case_assigned",
                    case_id=case_id,
                    actor_id=actor_id,
                    details={"assigned_operator_id": assignee},
                    created_at=now,
                )
                self._audit(
                    tenant_id,
                    row["conversation_id"],
                    "human_takeover",
                    case_id=case_id,
                    actor_id=actor_id,
                    details={"assigned_operator_id": assignee},
                    created_at=now,
                )
                updated = self._conn.execute(
                    "SELECT * FROM operations_cases WHERE tenant_id = ? AND case_id = ?",
                    (tenant_id, case_id),
                ).fetchone()
                self._conn.commit()
                return self._case(updated)  # type: ignore[return-value]
            except Exception:
                self._conn.rollback()
                raise

    def _cancel_reminders_locked(self, tenant_id: str, conversation_id: str, now: str) -> None:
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

    def release_case(
        self,
        tenant_id: str,
        case_id: str,
        operator_id: str,
        *,
        resume_automation: bool,
        reminder_delay_seconds: float,
    ) -> OperationsCase:
        now_dt = _utc_now()
        now = _timestamp(now_dt)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """
                    SELECT * FROM operations_cases
                    WHERE tenant_id = ? AND case_id = ?
                    """,
                    (tenant_id, case_id),
                ).fetchone()
                if row is None:
                    raise KeyError("case not found")
                if row["status"] not in {"assigned", "in_progress"}:
                    raise WorkflowConflictError("case cannot be released in its current state")
                if row["assigned_operator_id"] != operator_id:
                    raise WorkflowForbiddenError("case is assigned to another operator")
                if resume_automation:
                    if (
                        isinstance(reminder_delay_seconds, bool)
                        or not math.isfinite(reminder_delay_seconds)
                        or reminder_delay_seconds <= 0
                    ):
                        raise ValueError("reminder delay must be positive")
                    conversation_before = self._conn.execute(
                        """
                        SELECT resume_state FROM conversations
                        WHERE tenant_id = ? AND conversation_id = ?
                        """,
                        (tenant_id, row["conversation_id"]),
                    ).fetchone()
                    if (
                        conversation_before is None
                        or conversation_before["resume_state"] not in WAITING_STATES
                    ):
                        raise WorkflowConflictError(
                            "automation cannot safely resume from the prior state"
                        )
                    queue_status = "cancelled"
                    self._conn.execute(
                        """
                        UPDATE conversations
                        SET state = COALESCE(resume_state, 'AWAITING_CUSTOMER'),
                            resume_state = NULL, escalation_reason = NULL,
                            automation_paused = 0, human_owner_id = NULL,
                            waiting_generation = waiting_generation + 1,
                            updated_at = ?
                        WHERE tenant_id = ? AND conversation_id = ?
                        """,
                        (now, tenant_id, row["conversation_id"]),
                    )
                    conversation = self._conn.execute(
                        """
                        SELECT state, waiting_generation FROM conversations
                        WHERE tenant_id = ? AND conversation_id = ?
                        """,
                        (tenant_id, row["conversation_id"]),
                    ).fetchone()
                    if conversation["state"] in WAITING_STATES:
                        due_at = _timestamp(now_dt + timedelta(seconds=reminder_delay_seconds))
                        cycle_id = conversation["waiting_generation"]
                        self._conn.execute(
                            """
                            INSERT OR IGNORE INTO reminder_jobs (
                                job_id, tenant_id, conversation_id, cycle_id,
                                scheduled_at, due_at, status, reminder_count,
                                attempt_count, escalation_status, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, 0,
                                      'not_scheduled', ?, ?)
                            """,
                            (
                                uuid.uuid4().hex,
                                tenant_id,
                                row["conversation_id"],
                                cycle_id,
                                now,
                                due_at,
                                now,
                                now,
                            ),
                        )
                        self._audit(
                            tenant_id,
                            row["conversation_id"],
                            "reminder_scheduled",
                            details={"cycle_id": cycle_id, "due_at": due_at},
                            created_at=now,
                        )
                else:
                    queue_status = "pending"
                    self._conn.execute(
                        """
                        UPDATE conversations
                        SET human_owner_id = NULL, updated_at = ?
                        WHERE tenant_id = ? AND conversation_id = ?
                        """,
                        (now, tenant_id, row["conversation_id"]),
                    )
                self._conn.execute(
                    """
                    UPDATE operations_cases
                    SET status = ?, assigned_operator_id = NULL,
                        released_at = ?, updated_at = ?
                    WHERE tenant_id = ? AND case_id = ?
                    """,
                    (queue_status, now, now, tenant_id, case_id),
                )
                self._audit(
                    tenant_id,
                    row["conversation_id"],
                    "case_released",
                    case_id=case_id,
                    actor_id=operator_id,
                    details={"automation_resumed": resume_automation},
                    created_at=now,
                )
                if resume_automation:
                    self._audit(
                        tenant_id,
                        row["conversation_id"],
                        "case_cancelled",
                        case_id=case_id,
                        actor_id=operator_id,
                        details={"reason": "automation_resumed"},
                        created_at=now,
                    )
                updated = self._conn.execute(
                    "SELECT * FROM operations_cases WHERE case_id = ?",
                    (case_id,),
                ).fetchone()
                self._conn.commit()
                return self._case(updated)  # type: ignore[return-value]
            except Exception:
                self._conn.rollback()
                raise

    def update_case_status(
        self,
        tenant_id: str,
        case_id: str,
        operator_id: str,
        target: str,
        *,
        resolution_outcome: str | None = None,
    ) -> OperationsCase:
        if target not in {"in_progress", "resolved", "cancelled"}:
            raise ValueError("status must be in_progress, resolved, or cancelled")
        if target == "resolved":
            if resolution_outcome not in VALID_RESOLUTION_OUTCOMES:
                raise ValueError("a valid resolution outcome is required")
        elif resolution_outcome is not None:
            raise ValueError("resolution outcome is only valid when resolving a case")
        now = _timestamp()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """
                    SELECT * FROM operations_cases
                    WHERE tenant_id = ? AND case_id = ?
                    """,
                    (tenant_id, case_id),
                ).fetchone()
                if row is None:
                    raise KeyError("case not found")
                if target not in CASE_TRANSITIONS[row["status"]]:
                    raise WorkflowConflictError("case status transition is not allowed")
                if row["status"] != "pending" and row["assigned_operator_id"] != operator_id:
                    raise WorkflowForbiddenError("case is assigned to another operator")
                resolved_at = now if target == "resolved" else row["resolved_at"]
                self._conn.execute(
                    """
                    UPDATE operations_cases
                    SET status = ?, resolved_at = ?, updated_at = ?,
                        resolution_outcome = ?
                    WHERE tenant_id = ? AND case_id = ?
                    """,
                    (
                        target,
                        resolved_at,
                        now,
                        resolution_outcome if target == "resolved" else row["resolution_outcome"],
                        tenant_id,
                        case_id,
                    ),
                )
                if target == "resolved":
                    self._conn.execute(
                        """
                        UPDATE conversations
                        SET state = 'RESOLVED', automation_paused = 1, updated_at = ?
                        WHERE tenant_id = ? AND conversation_id = ?
                        """,
                        (now, tenant_id, row["conversation_id"]),
                    )
                    self._cancel_reminders_locked(tenant_id, row["conversation_id"], now)
                    event = "case_resolved"
                elif target == "cancelled":
                    self._conn.execute(
                        """
                        UPDATE conversations
                        SET state = CASE WHEN state = 'ESCALATED' THEN 'CLOSED' ELSE state END,
                            automation_paused = 1, updated_at = ?
                        WHERE tenant_id = ? AND conversation_id = ?
                        """,
                        (now, tenant_id, row["conversation_id"]),
                    )
                    self._cancel_reminders_locked(tenant_id, row["conversation_id"], now)
                    event = "case_cancelled"
                else:
                    event = "case_status_updated"
                self._audit(
                    tenant_id,
                    row["conversation_id"],
                    event,
                    case_id=case_id,
                    actor_id=operator_id,
                    details={
                        "status": target,
                        **(
                            {"resolution_outcome": resolution_outcome}
                            if resolution_outcome is not None
                            else {}
                        ),
                    },
                    created_at=now,
                )
                updated = self._conn.execute(
                    "SELECT * FROM operations_cases WHERE case_id = ?",
                    (case_id,),
                ).fetchone()
                self._conn.commit()
                return self._case(updated)  # type: ignore[return-value]
            except Exception:
                self._conn.rollback()
                raise

    def add_case_note(
        self,
        tenant_id: str,
        case_id: str,
        operator_id: str,
        text: str,
    ) -> dict[str, Any]:
        note = text.strip()
        if not note or len(note) > 2000:
            raise ValueError("operator note must contain 1 to 2000 non-whitespace characters")
        now = _timestamp()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """
                    SELECT * FROM operations_cases
                    WHERE tenant_id = ? AND case_id = ?
                    """,
                    (tenant_id, case_id),
                ).fetchone()
                if row is None:
                    raise KeyError("case not found")
                if (
                    row["status"] not in {"assigned", "in_progress"}
                    or row["assigned_operator_id"] != operator_id
                ):
                    raise WorkflowForbiddenError("operator does not own this case")
                self._audit(
                    tenant_id,
                    row["conversation_id"],
                    "operator_note_added",
                    case_id=case_id,
                    actor_id=operator_id,
                    details={"note": note},
                    created_at=now,
                )
                event = self._conn.execute(
                    """
                    SELECT tenant_id, conversation_id, case_id, event_type,
                           actor_id, details_json, created_at
                    FROM workflow_audit_events
                    WHERE tenant_id = ? AND case_id = ? AND event_type = ?
                    ORDER BY event_id DESC LIMIT 1
                    """,
                    (tenant_id, case_id, "operator_note_added"),
                ).fetchone()
                self._conn.commit()
                return dict(event)
            except Exception:
                self._conn.rollback()
                raise

    def record_operator_response(
        self,
        tenant_id: str,
        case_id: str,
        operator_id: str,
        text: str,
        adapter: MessagingAdapter,
    ) -> DeliveryStatus:
        now = _timestamp()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """
                    SELECT q.*, c.automation_paused, c.human_owner_id
                    FROM operations_cases q
                    JOIN conversations c
                      ON c.tenant_id = q.tenant_id
                     AND c.conversation_id = q.conversation_id
                    WHERE q.tenant_id = ? AND q.case_id = ?
                    """,
                    (tenant_id, case_id),
                ).fetchone()
                if row is None:
                    raise KeyError("case not found")
                if (
                    row["status"] not in {"assigned", "in_progress"}
                    or row["assigned_operator_id"] != operator_id
                    or row["human_owner_id"] != operator_id
                    or not row["automation_paused"]
                ):
                    raise WorkflowForbiddenError("operator does not own this conversation")
                try:
                    result = adapter.send_human_response(
                        tenant_id, row["conversation_id"], operator_id, text
                    )
                    status = _delivery_status(result)
                    error = None
                except Exception as exc:
                    status = DeliveryStatus.UNCERTAIN
                    error = type(exc).__name__
                    result = None
                provider_id = getattr(result, "provider_message_id", None)
                self._conn.execute(
                    """
                    INSERT INTO conversation_messages (
                        conversation_id, role, text, created_at, delivery_status
                    ) VALUES (?, 'operator', ?, ?, ?)
                    """,
                    (row["conversation_id"], text, now, status.value),
                )
                self._conn.execute(
                    """
                    INSERT INTO outbound_message_attempts (
                        tenant_id, conversation_id, case_id, kind, status,
                        provider_message_id, actor_id, created_at
                    ) VALUES (?, ?, ?, 'human_response', ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        row["conversation_id"],
                        case_id,
                        status.value,
                        provider_id,
                        operator_id,
                        now,
                    ),
                )
                if row["status"] == "assigned":
                    self._conn.execute(
                        """
                        UPDATE operations_cases
                        SET status = 'in_progress', updated_at = ?
                        WHERE case_id = ?
                        """,
                        (now, case_id),
                    )
                    self._audit(
                        tenant_id,
                        row["conversation_id"],
                        "case_status_updated",
                        case_id=case_id,
                        actor_id=operator_id,
                        details={
                            "status": "in_progress",
                            "trigger": "operator_response",
                        },
                        created_at=now,
                    )
                self._audit(
                    tenant_id,
                    row["conversation_id"],
                    "operator_response",
                    case_id=case_id,
                    actor_id=operator_id,
                    details={"delivery_status": status.value, "error": error},
                    created_at=now,
                )
                self._conn.commit()
                return status
            except Exception:
                self._conn.rollback()
                raise

    def get_conversation_messages(
        self,
        tenant_id: str,
        conversation_id: str,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT m.role, m.text, m.created_at, m.delivery_status,
                       c.awb, c.collected_data_json
                FROM conversation_messages m
                JOIN conversations c ON c.conversation_id = m.conversation_id
                WHERE c.tenant_id = ? AND c.conversation_id = ?
                ORDER BY m.id
                """,
                (tenant_id, conversation_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_audit_events(
        self,
        tenant_id: str,
        conversation_id: str | None = None,
        case_id: str | None = None,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT tenant_id, conversation_id, case_id, event_type,
                   actor_id, details_json, created_at
            FROM workflow_audit_events WHERE tenant_id = ?
        """
        params: tuple[Any, ...] = (tenant_id,)
        if conversation_id is not None:
            query += " AND conversation_id = ?"
            params += (conversation_id,)
        if case_id is not None:
            query += " AND case_id = ?"
            params += (case_id,)
        query += " ORDER BY event_id"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def dashboard_metrics(self, tenant_id: str) -> dict[str, Any]:
        if not tenant_id.strip():
            raise ValueError("tenant_id is required")
        with self._lock:
            intake_count = self._conn.execute(
                "SELECT COUNT(*) FROM ndr_intake_events WHERE tenant_id = ?",
                (tenant_id,),
            ).fetchone()[0]
            conversation_row = self._conn.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN state NOT IN
                           ('RESOLVED', 'REFUSED', 'OPTED_OUT', 'CLOSED')
                           THEN 1 ELSE 0 END) AS active
                FROM conversations WHERE tenant_id = ?
                """,
                (tenant_id,),
            ).fetchone()
            case_rows = self._conn.execute(
                """
                SELECT status, COUNT(*) AS count
                FROM operations_cases WHERE tenant_id = ?
                GROUP BY status
                """,
                (tenant_id,),
            ).fetchall()
            confirmed_contacts = self._conn.execute(
                """
                SELECT COUNT(DISTINCT conversation_id)
                FROM outbound_message_attempts
                WHERE tenant_id = ? AND status = 'confirmed'
                """,
                (tenant_id,),
            ).fetchone()[0]
            average_resolution = self._conn.execute(
                """
                SELECT AVG((julianday(resolved_at) - julianday(created_at)) * 86400.0)
                FROM operations_cases
                WHERE tenant_id = ? AND status = 'resolved'
                  AND resolved_at IS NOT NULL AND created_at IS NOT NULL
                  AND julianday(resolved_at) >= julianday(created_at)
                """,
                (tenant_id,),
            ).fetchone()[0]

        case_counts = {
            status: 0
            for status in ("pending", "assigned", "in_progress", "resolved", "cancelled")
        }
        case_counts.update({row["status"]: row["count"] for row in case_rows})
        return {
            "ndr_event_count": intake_count,
            "conversation_count": conversation_row["total"] or 0,
            "active_conversation_count": conversation_row["active"] or 0,
            "confirmed_contact_count": confirmed_contacts,
            "case_counts": case_counts,
            "average_case_resolution_seconds": average_resolution,
            "delivery_rescue_rate_percent": None,
            "delivery_rescue_rate_note": (
                "Unavailable: no verified delivered-after-reattempt outcome source is configured."
            ),
        }

    def list_reminder_jobs(
        self,
        tenant_id: str,
        conversation_id: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM reminder_jobs WHERE tenant_id = ?"
        params: tuple[Any, ...] = (tenant_id,)
        if conversation_id is not None:
            query += " AND conversation_id = ?"
            params += (conversation_id,)
        query += " ORDER BY cycle_id"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        if self._owns_connection:
            with self._lock:
                self._conn.close()


class ReminderScheduler:
    """Single-process scheduler; durable jobs are recovered from SQLite."""

    def __init__(
        self,
        store: WorkflowStore,
        adapter: MessagingAdapter,
        *,
        initial_wait_seconds: float,
        response_timeout_seconds: float,
        interval_seconds: float = 5,
        lease_seconds: float = 300,
    ) -> None:
        for name, value in (
            ("initial_wait_seconds", initial_wait_seconds),
            ("response_timeout_seconds", response_timeout_seconds),
            ("interval_seconds", interval_seconds),
            ("lease_seconds", lease_seconds),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{name} must be a positive finite number")
        self.store = store
        self.adapter = adapter
        self.initial_wait_seconds = float(initial_wait_seconds)
        self.response_timeout_seconds = float(response_timeout_seconds)
        self.interval_seconds = float(interval_seconds)
        self.lease_seconds = float(lease_seconds)
        self._run_lock = threading.Lock()
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None

    def run_once(self, now: datetime | None = None) -> dict[str, int]:
        if not self._run_lock.acquire(blocking=False):
            return {"recovered": 0, "reminders": 0, "escalated": 0}
        try:
            return self.store.run_reminder_cycle(
                self.adapter,
                initial_wait_seconds=self.initial_wait_seconds,
                response_timeout_seconds=self.response_timeout_seconds,
                lease_seconds=self.lease_seconds,
                now=now,
            )
        finally:
            self._run_lock.release()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await asyncio.to_thread(self.run_once)
            except Exception as exc:
                log.error("reminder_scheduler_iteration_failed error=%s", type(exc).__name__)
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.interval_seconds,
                )
            except asyncio.TimeoutError:
                pass

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            await self._task
            self._task = None
        self._stop_event = None
