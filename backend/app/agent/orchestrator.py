"""NDR conversation orchestrator: coordinates intent, state machine, TMS, and WriteStore."""
from __future__ import annotations

import logging
import os
import uuid
from datetime import date, datetime
from typing import Callable

from app.agent import prompts
from app.agent.intent import extract_intent
from app.agent.state_machine import (
    TERMINAL_STATES,
    ConversationStore,
    transition,
)
from app.integrations.tms_client import IST, TMSClient
from app.integrations.write_store import WriteStore
from app.models.conversation import (
    ConversationMessage,
    ConversationRecord,
    ConversationState,
    IntentType,
    Language,
)
from app.services import resolution
from app.services.pii_masking import safe_log_fields

log = logging.getLogger("ndr.orchestrator")


def _utc_now() -> str:
    return datetime.now(IST).isoformat()


class NDROrchestrator:
    """Persistent, PII-safe orchestrator for multilingual NDR resolution."""

    def __init__(
        self,
        conv_store: ConversationStore,
        write_store: WriteStore,
        *,
        client_factory: Callable[[str], TMSClient] | None = None,
        today_fn: Callable[[], date] | None = None,
    ) -> None:
        self.conv_store = conv_store
        self.write_store = write_store
        self._client_factory = client_factory or (
            lambda api_key: TMSClient(api_key=api_key, write_store=self.write_store)
        )
        self._today_fn = today_fn or (lambda: datetime.now(IST).date())

    def start_conversation(self, awb: str, tms_api_key: str) -> tuple[ConversationRecord, list[str]]:
        awb_clean = awb.strip()
        if not awb_clean:
            raise ValueError("awb must not be empty")
        with self._client_factory(tms_api_key) as client:
            ctx = resolution.fetch_ndr_context(client, awb_clean)

        active_lang = ctx.preferred_language or Language.EN
        now = _utc_now()
        conv_id = uuid.uuid4().hex
        record = ConversationRecord(
            conversation_id=conv_id,
            awb=ctx.awb,
            ndr_id=ctx.ndr_id,
            reason_code=ctx.reason_code,
            brand=ctx.brand,
            city=ctx.city,
            payment_mode=ctx.payment_mode,
            cod_amount=ctx.cod_amount,
            preferred_language=ctx.preferred_language,
            language=active_lang,
            state=ConversationState.INITIATED,
            collected_data={"customer_name": ctx.customer_name} if ctx.customer_name else {},
            created_at=now,
            updated_at=now,
        )
        record.state = transition(record.state, ConversationState.CONTACTED)
        opening = prompts.opening_message(active_lang, ctx.reason_code, ctx.brand, ctx.awb)
        record.messages.append(ConversationMessage(role="agent", text=opening, created_at=now))
        record.state = transition(record.state, ConversationState.AWAITING_CUSTOMER)

        self.conv_store.create(record, tms_api_key=tms_api_key)
        log.info("conversation_started %s", safe_log_fields(conversation_id=conv_id, reason_code=ctx.reason_code))
        return record, [opening]

    def _reply(self, record: ConversationRecord, text: str) -> list[str]:
        msg = self.conv_store.append_message(record.conversation_id, "agent", text)
        record.messages.append(msg)
        self.conv_store.save(record)
        return [text]

    def _move(self, record: ConversationRecord, target: ConversationState) -> None:
        if record.state != target:
            record.state = transition(record.state, target)

    def handle_customer_message(self, conversation_id: str, text: str) -> list[str]:
        loaded = self.conv_store.get(conversation_id)
        if loaded is None:
            raise KeyError(f"conversation not found: {conversation_id}")
        record, stored_key = loaded
        api_key = stored_key or os.getenv("TMS_API_KEY")

        customer_msg = self.conv_store.append_message(conversation_id, "customer", text)
        record.messages.append(customer_msg)
        record.turn_count += 1

        if record.state in {ConversationState.OPTED_OUT, ConversationState.CLOSED}:
            self.conv_store.save(record)
            return []
        if record.state in TERMINAL_STATES:
            if record.state == ConversationState.ESCALATED:
                return self._reply(record, prompts.escalation_message(record.language))
            if record.state in {ConversationState.RESOLVED, ConversationState.REFUSED}:
                return self._reply(record, prompts.completed_conversation_message(record.language))
            self.conv_store.save(record)
            return []

        fallback_lang = record.language if record.turn_count > 1 else record.preferred_language
        extracted = extract_intent(
            text,
            reason_code=record.reason_code,
            active_language=fallback_lang,
            pending_action=record.pending_action,
            today=self._today_fn(),
            customer_name=record.collected_data.get("customer_name"),
            awb=record.awb,
        )
        record.language = extracted.language

        # 1. Immediate STOP / opt-out
        if extracted.intent == IntentType.OPT_OUT:
            self._move(record, ConversationState.READY_FOR_WRITEBACK)
            if api_key:
                with self._client_factory(api_key) as client:
                    res = resolution.execute_writeback(client, record, "opt-out")
                    record.write_status = res.status
                    record.last_error = res.error
            self._move(record, ConversationState.OPTED_OUT)
            return self._reply(record, prompts.opt_out_message(record.language))

        # 2. Abusive / discount demand / off-topic
        if extracted.intent == IntentType.ABUSIVE_OR_OFF_TOPIC:
            if extracted.sub_signal == "abusive":
                self._move(record, ConversationState.CLOSED)
                return self._reply(record, prompts.polite_close_abusive(record.language))
            if extracted.sub_signal == "discount_or_refund_request":
                return self._reply(record, prompts.no_promise_message(record.language))
            return self._reply(record, prompts.redirect_message(record.language))

        # 3. Human escalation / disputed order
        if extracted.intent == IntentType.REQUEST_HUMAN:
            self._move(record, ConversationState.ESCALATED)
            disputed = extracted.sub_signal == "disputed_order"
            return self._reply(record, prompts.escalation_message(record.language, disputed=disputed))

        # 4. Confirmation step before any TMS write-back
        if record.state == ConversationState.AWAITING_CONFIRMATION and record.pending_action:
            if extracted.sub_signal == "confirmed_yes":
                self._move(record, ConversationState.READY_FOR_WRITEBACK)
                if not api_key:
                    record.last_error = "missing_tms_api_key"
                    self._move(record, ConversationState.ESCALATED)
                    return self._reply(record, prompts.escalation_message(record.language))
                with self._client_factory(api_key) as client:
                    res = resolution.execute_writeback(client, record, record.pending_action)
                record.write_status = res.status
                record.last_error = res.error
                if res.status in {"succeeded", "already_applied"}:
                    target = ConversationState.REFUSED if record.pending_action == "rto" else ConversationState.RESOLVED
                    self._move(record, target)
                    return self._reply(record, prompts.writeback_success_message(record.language, record.pending_action))
                self._move(record, ConversationState.ESCALATED)
                return self._reply(record, prompts.escalation_message(record.language))

            if extracted.sub_signal == "rejected_no":
                record.pending_action = None
                self._move(record, ConversationState.COLLECTING_INFORMATION)
                if record.reason_code == "CUSTOMER_REFUSED":
                    return self._reply(record, prompts.opening_message(record.language, "CUSTOMER_NOT_REACHABLE", record.brand, record.awb))
                return self._reply(record, prompts.redirect_message(record.language))

        # 5. Refusal / RTO confirmation
        if extracted.intent == IntentType.REFUSE_ORDER:
            record.pending_action = "rto"
            record.collected_data["reason"] = "Customer confirmed refusal"
            self._move(record, ConversationState.AWAITING_CONFIRMATION)
            return self._reply(record, prompts.confirmation_prompt(record.language, "rto", record.collected_data))

        # 6. COD -> Prepaid conversion
        if extracted.intent == IntentType.SWITCH_TO_PREPAID:
            record.pending_action = "payment-mode"
            self._move(record, ConversationState.AWAITING_CONFIRMATION)
            return self._reply(record, prompts.confirmation_prompt(record.language, "payment-mode", record.collected_data))

        # 7. Address / landmark update
        if extracted.intent in {IntentType.CORRECT_ADDRESS, IntentType.ADD_LANDMARK}:
            record.pending_action = "address"
            if extracted.address_fields.line1:
                record.collected_data["line1"] = extracted.address_fields.line1
            if extracted.landmark or extracted.address_fields.landmark:
                record.collected_data["landmark"] = extracted.landmark or extracted.address_fields.landmark

            if extracted.sub_signal == "invalid_pincode":
                self._move(record, ConversationState.COLLECTING_INFORMATION)
                return self._reply(record, prompts.invalid_pincode_message(record.language))

            if extracted.address_fields.pincode:
                pin = extracted.address_fields.pincode
                self._move(record, ConversationState.VALIDATING)
                if not api_key:
                    record.last_error = "missing_tms_api_key"
                    self._move(record, ConversationState.ESCALATED)
                    return self._reply(record, prompts.escalation_message(record.language))
                with self._client_factory(api_key) as client:
                    ok, reason = resolution.validate_and_check_pincode(client, pin)
                if ok is None:
                    record.last_error = reason
                    self._move(record, ConversationState.ESCALATED)
                    return self._reply(record, prompts.escalation_message(record.language))
                if not ok:
                    self._move(record, ConversationState.COLLECTING_INFORMATION)
                    if reason == "invalid_format":
                        return self._reply(record, prompts.invalid_pincode_message(record.language))
                    return self._reply(record, prompts.unserviceable_pincode_message(record.language, pin))
                record.collected_data["pincode"] = pin

            missing = [
                f for f in ("line1", "landmark", "pincode")
                if not record.collected_data.get(f)
            ]
            if missing:
                self._move(record, ConversationState.COLLECTING_INFORMATION)
                return self._reply(record, prompts.ask_missing_address(record.language, missing))

            self._move(record, ConversationState.AWAITING_CONFIRMATION)
            return self._reply(record, prompts.confirmation_prompt(record.language, "address", record.collected_data))

        # 8. Re-attempt scheduling
        if extracted.intent == IntentType.SCHEDULE_REATTEMPT:
            record.pending_action = "reattempt"
            if extracted.extracted_date is not None:
                self._move(record, ConversationState.VALIDATING)
                ok, _ = resolution.validate_reattempt_date(extracted.extracted_date, today=self._today_fn())
                if not ok:
                    self._move(record, ConversationState.COLLECTING_INFORMATION)
                    return self._reply(record, prompts.invalid_date_message(record.language))
                record.collected_data["date"] = extracted.extracted_date.isoformat()

            if extracted.extracted_slot is not None:
                record.collected_data["slot"] = extracted.extracted_slot

            need_date = not record.collected_data.get("date")
            need_slot = not record.collected_data.get("slot")
            if need_date or need_slot:
                self._move(record, ConversationState.COLLECTING_INFORMATION)
                return self._reply(record, prompts.ask_missing_reattempt(record.language, need_date, need_slot))

            self._move(record, ConversationState.AWAITING_CONFIRMATION)
            return self._reply(record, prompts.confirmation_prompt(record.language, "reattempt", record.collected_data))

        # 9. Unclear fallback
        if record.state == ConversationState.AWAITING_CONFIRMATION and record.pending_action:
            return self._reply(record, prompts.confirmation_prompt(record.language, record.pending_action, record.collected_data))
        return self._reply(record, prompts.redirect_message(record.language))

    def send_reminder(self, conversation_id: str) -> list[str]:
        """Send at most one reminder to eligible silent conversations."""
        loaded = self.conv_store.get(conversation_id)
        if loaded is None:
            raise KeyError(f"conversation not found: {conversation_id}")
        record, _ = loaded
        if (
            record.reminder_sent
            or record.turn_count > 0
            or record.state not in {ConversationState.AWAITING_CUSTOMER, ConversationState.COLLECTING_INFORMATION}
        ):
            return []
        record.reminder_sent = True
        return self._reply(record, prompts.reminder_message(record.language))
