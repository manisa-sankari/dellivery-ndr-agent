"""Provider-neutral outbound messaging boundary."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class DeliveryStatus(str, Enum):
    CONFIRMED = "confirmed"
    RECORDED = "recorded"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class DeliveryResult:
    status: DeliveryStatus
    provider_message_id: str | None = None


@dataclass(frozen=True)
class RecordedOutboundMessage:
    tenant_id: str
    conversation_id: str
    kind: str
    text: str


class MessagingAdapter(Protocol):
    def send_initial(
        self, tenant_id: str, conversation_id: str, text: str
    ) -> DeliveryResult: ...

    def send_reminder(
        self, tenant_id: str, conversation_id: str, text: str
    ) -> DeliveryResult: ...

    def send_human_response(
        self,
        tenant_id: str,
        conversation_id: str,
        operator_id: str,
        text: str,
    ) -> DeliveryResult: ...


class RecordingMessagingAdapter:
    """Local adapter: records attempted messages but never claims delivery."""

    def __init__(self) -> None:
        self._messages: list[RecordedOutboundMessage] = []
        self._lock = threading.Lock()

    @property
    def messages(self) -> tuple[RecordedOutboundMessage, ...]:
        with self._lock:
            return tuple(self._messages)

    def _record(
        self,
        tenant_id: str,
        conversation_id: str,
        kind: str,
        text: str,
    ) -> DeliveryResult:
        with self._lock:
            self._messages.append(
                RecordedOutboundMessage(tenant_id, conversation_id, kind, text)
            )
        return DeliveryResult(DeliveryStatus.RECORDED)

    def send_initial(
        self, tenant_id: str, conversation_id: str, text: str
    ) -> DeliveryResult:
        return self._record(tenant_id, conversation_id, "initial", text)

    def send_reminder(
        self, tenant_id: str, conversation_id: str, text: str
    ) -> DeliveryResult:
        return self._record(tenant_id, conversation_id, "reminder", text)

    def send_human_response(
        self,
        tenant_id: str,
        conversation_id: str,
        operator_id: str,
        text: str,
    ) -> DeliveryResult:
        del operator_id
        return self._record(tenant_id, conversation_id, "human_response", text)
