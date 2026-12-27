"""NDR conversation orchestrator: coordinates intent, state machine, TMS, and WriteStore."""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime
from typing import Callable

from app.agent import prompts
from app.agent.intent import (
    extract_intent,
    extract_intent_deterministic,
    is_explicit_opt_out,
)
from app.agent.state_machine import (
    TERMINAL_STATES,
    ConversationStore,
    ConversationPausedError,
    transition,
)
from app.integrations.tms_client import IST, TMSClient, TMSError
from app.integrations.write_store import WriteStore
from app.models.conversation import (
    ConversationMessage,
    ConversationRecord,
    ConversationState,
    ExtractedIntent,
    IntentType,
)
from app.services.credentials import (
    CredentialError,
    InMemoryCredentialProvider,
    TMSCredentialProvider,
)
from app.services.brand_config import (
    BrandConfigProvider,
    BrandSettings,
    apply_brand_tone,
)
from app.services import resolution
from app.services.customer_workflow import WorkflowStore
from app.services.messaging import (
    MessagingAdapter,
    RecordingMessagingAdapter,
)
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
        credential_provider: TMSCredentialProvider | None = None,
        workflow_store: WorkflowStore | None = None,
        messaging_adapter: MessagingAdapter | None = None,
        brand_config_provider: BrandConfigProvider | None = None,
        reminder_initial_wait_seconds: float = 60,
        reminder_response_timeout_seconds: float = 120,
    ) -> None:
        self.conv_store = conv_store
        self.write_store = write_store
        if workflow_store is not None:
            self.workflow_store = workflow_store
        elif conv_store.database_path == ":memory:":
            self.workflow_store = WorkflowStore(
                conv_store.database_path,
                connection=conv_store._conn,
                lock=conv_store._lock,
            )
        else:
            self.workflow_store = WorkflowStore(conv_store.database_path)
        self.messaging_adapter = messaging_adapter or RecordingMessagingAdapter()
        self.brand_config_provider = brand_config_provider or BrandConfigProvider()
        self.reminder_initial_wait_seconds = reminder_initial_wait_seconds
        self.reminder_response_timeout_seconds = reminder_response_timeout_seconds
        self.credential_provider = credential_provider or InMemoryCredentialProvider()
        self._client_factory = client_factory or (
            lambda api_key: TMSClient(api_key=api_key, write_store=self.write_store)
        )
        self.simulated_mode = False
        self._today_fn = today_fn or (lambda: datetime.now(IST).date())

    def configure_client_factory(
        self,
        client_factory: Callable[[str], TMSClient],
        *,
        simulated: bool = False,
    ) -> None:
        self._client_factory = client_factory
        self.simulated_mode = simulated

    def _brand_settings(self, tenant_id: str, brand: str | None) -> BrandSettings:
        return self.brand_config_provider.get(tenant_id, brand)

    def _format_agent_message(self, text: str, record: ConversationRecord) -> str:
        settings = self._brand_settings(record.tenant_id, record.brand)
        text = apply_brand_tone(text, record.language, settings.tone)
        if not self.simulated_mode:
            return text
        return (
            "LOCAL DEMO SIMULATION: The local mock TMS is in use; no real TMS "
            f"system or shipment was contacted or changed. {text}"
        )

    def start_conversation(
        self,
        awb: str,
        tms_api_key: str | None,
        *,
        tenant_id: str = "evaluation",
        expected_ndr_id: str | None = None,
        expected_reason_code: str | None = None,
    ) -> tuple[ConversationRecord, list[str]]:
        awb_clean = awb.strip()
        if not awb_clean:
            raise ValueError("awb must not be empty")
        credential_ref = self.credential_provider.register(tenant_id, tms_api_key)
        tms_key = self.credential_provider.resolve(tenant_id, credential_ref)
        with self._client_factory(tms_key) as client:
            ctx = resolution.fetch_ndr_context(client, awb_clean)
        if expected_ndr_id is not None and ctx.ndr_id != expected_ndr_id:
            raise ValueError("TMS NDR identifier does not match intake event")
        if expected_reason_code is not None and ctx.reason_code != expected_reason_code:
            raise ValueError("TMS reason code does not match intake event")

        brand_settings = self._brand_settings(tenant_id, ctx.brand)
        brand_name = brand_settings.brand_name or ctx.brand
        active_lang = ctx.preferred_language or brand_settings.default_language
        if active_lang not in brand_settings.supported_languages:
            active_lang = brand_settings.default_language
        now = _utc_now()
        conv_id = uuid.uuid4().hex
        record = ConversationRecord(
            conversation_id=conv_id,
            awb=ctx.awb,
            tenant_id=tenant_id,
            tms_credential_ref=credential_ref,
            ndr_id=ctx.ndr_id,
            reason_code=ctx.reason_code,
            brand=ctx.brand,
            city=ctx.city,
            payment_mode=ctx.payment_mode,
            cod_amount=ctx.cod_amount,
            preferred_language=ctx.preferred_language,
            language=active_lang,
            state=ConversationState.INITIATED,
            collected_data={
                key: value
                for key, value in {
                    "customer_name": ctx.customer_name,
                    "existing_address_line1": ctx.existing_address_line1,
                }.items()
                if value
            },
            created_at=now,
            updated_at=now,
        )
        record.state = transition(record.state, ConversationState.CONTACTED)
        required_actions = self._required_actions_for_reason(ctx.reason_code)
        blocked_by_brand = not required_actions.issubset(brand_settings.allowed_actions)
        if blocked_by_brand:
            record.state = transition(record.state, ConversationState.ESCALATED)
            record.escalation_reason = "brand_policy_restriction"
            opening_text = prompts.escalation_message(active_lang)
        else:
            opening_text = prompts.opening_message(
                active_lang, ctx.reason_code, brand_name, ctx.awb
            )
        opening = self._format_agent_message(opening_text, record)
        record.messages.append(ConversationMessage(role="agent", text=opening, created_at=now))
        if not blocked_by_brand:
            record.state = transition(record.state, ConversationState.AWAITING_CUSTOMER)

        stored_record = self.conv_store.create(record, credential_ref=credential_ref)
        if stored_record.conversation_id != record.conversation_id:
            opening_messages = [
                message.text for message in stored_record.messages if message.role == "agent"
            ][:1]
            return stored_record, opening_messages
        if blocked_by_brand:
            self.workflow_store.create_escalation(
                tenant_id,
                record.conversation_id,
                "brand_policy_restriction",
                "normal",
            )
        else:
            self.workflow_store.schedule_waiting(
                tenant_id,
                record.conversation_id,
                self.reminder_initial_wait_seconds,
            )
        self.workflow_store.record_initial_delivery(
            tenant_id,
            record.conversation_id,
            opening,
            self.messaging_adapter,
        )
        log.info("conversation_started %s", safe_log_fields(conversation_id=conv_id, reason_code=ctx.reason_code))
        return record, [opening]

    def _reply(self, record: ConversationRecord, text: str) -> list[str]:
        text = self._format_agent_message(text, record)
        try:
            self.conv_store.save(record)
        except ConversationPausedError:
            return []
        if record.state == ConversationState.ESCALATED:
            self.workflow_store.create_escalation(
                record.tenant_id,
                record.conversation_id,
                record.escalation_reason or "ai_uncertainty",
                "high"
                if record.escalation_reason
                in {"partial_tms_write", "tms_error", "tms_uncertain"}
                else "normal",
            )
            msg = self.conv_store.append_message(
                record.conversation_id,
                "agent",
                text,
                tenant_id=record.tenant_id,
            )
        else:
            msg = self.conv_store.append_automated_message(
                record.conversation_id,
                text,
                tenant_id=record.tenant_id,
            )
            if msg is None:
                return []
        record.messages.append(msg)
        if record.state in {
            ConversationState.AWAITING_CUSTOMER,
            ConversationState.COLLECTING_INFORMATION,
            ConversationState.AWAITING_CONFIRMATION,
        }:
            self.workflow_store.schedule_waiting(
                record.tenant_id,
                record.conversation_id,
                self.reminder_initial_wait_seconds,
            )
        return [text]

    @staticmethod
    def _write_status(result: resolution.WritebackResult) -> str:
        if result.simulated and result.status in {"succeeded", "already_applied"}:
            return "simulated_succeeded"
        return result.status

    def _write_address_and_reattempt(
        self,
        record: ConversationRecord,
        api_key: str,
    ) -> list[str]:
        self._move(record, ConversationState.READY_FOR_WRITEBACK)
        actions: dict[str, str] = {}
        record.collected_data["write_actions"] = actions
        record.collected_data.pop("operator_instruction", None)
        try:
            with self._client_factory(api_key) as client:
                address_result = resolution.execute_writeback(client, record, "address")
                actions["address"] = self._write_status(address_result)
                if address_result.status not in {"succeeded", "already_applied"}:
                    record.write_status = address_result.status
                    record.last_error = address_result.error
                    uncertain = address_result.status == "uncertain"
                    record.collected_data["operator_instruction"] = (
                        "Do not submit a delivery re-attempt. Verify the address update outcome "
                        "before any retry."
                        if uncertain
                        else "The address update failed and no delivery re-attempt was submitted. "
                        "Resolve the address issue before proceeding."
                    )
                    self._move(
                        record,
                        ConversationState.ESCALATED,
                        escalation_reason=(
                            "tms_uncertain" if uncertain else "tms_error"
                        ),
                    )
                    return self._reply(
                        record,
                        prompts.partial_writeback_message(
                            record.language,
                            address_succeeded=False,
                            address_uncertain=uncertain,
                            reattempt_uncertain=False,
                        ),
                    )

                reattempt_result = resolution.execute_writeback(
                    client,
                    record,
                    "reattempt",
                    today=self._today_fn(),
                )
                actions["reattempt"] = self._write_status(reattempt_result)
        except TMSError as exc:
            record.write_status = "failed"
            record.last_error = type(exc).__name__
            record.collected_data["operator_instruction"] = (
                "The TMS client failed before the combined resolution completed. "
                "Verify both action outcomes before retrying."
            )
            self._move(record, ConversationState.ESCALATED, escalation_reason="tms_error")
            return self._reply(
                record,
                prompts.partial_writeback_message(
                    record.language,
                    address_succeeded=False,
                    address_uncertain=False,
                    reattempt_uncertain=False,
                ),
            )

        if reattempt_result.status in {"succeeded", "already_applied"}:
            record.write_status = (
                "simulated_succeeded"
                if address_result.simulated or reattempt_result.simulated
                else "succeeded"
            )
            record.last_error = None
            self._move(record, ConversationState.RESOLVED)
            return self._reply(
                record,
                prompts.writeback_success_message(
                    record.language,
                    "address_and_reattempt",
                ),
            )

        uncertain = reattempt_result.status == "uncertain"
        record.write_status = "partial"
        record.last_error = reattempt_result.error
        record.collected_data["operator_instruction"] = (
            "The address update succeeded. Verify the re-attempt outcome before retrying; "
            "do not submit the address update again."
            if uncertain
            else "The address update succeeded but the re-attempt failed. Do not submit "
            "the address update again. Verify both TMS actions before scheduling a re-attempt."
        )
        self._move(
            record,
            ConversationState.ESCALATED,
            escalation_reason="partial_tms_write",
        )
        return self._reply(
            record,
            prompts.partial_writeback_message(
                record.language,
                address_succeeded=True,
                address_uncertain=False,
                reattempt_uncertain=uncertain,
            ),
        )

    def _move(
        self,
        record: ConversationRecord,
        target: ConversationState,
        *,
        escalation_reason: str | None = None,
    ) -> None:
        if record.state != target:
            if target == ConversationState.ESCALATED:
                record.resume_state = record.state
                record.escalation_reason = escalation_reason or "ai_uncertainty"
            record.state = transition(record.state, target)

    @staticmethod
    def _required_actions_for_reason(reason_code: str) -> frozenset[str]:
        if reason_code == "ADDRESS_ISSUE":
            return frozenset({"address_update", "reattempt"})
        if reason_code in {"CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED"}:
            return frozenset({"reattempt"})
        if reason_code == "CUSTOMER_REFUSED":
            return frozenset({"rto"})
        if reason_code == "COD_NOT_READY":
            return frozenset({"prepaid"})
        return frozenset()

    @staticmethod
    def _required_actions_for_message(
        record: ConversationRecord,
        extracted: ExtractedIntent,
    ) -> frozenset[str]:
        if (
            record.state == ConversationState.AWAITING_CONFIRMATION
            and extracted.sub_signal == "confirmed_yes"
            and record.pending_action
        ):
            if record.pending_action == "address_and_reattempt":
                return frozenset({"address_update", "reattempt"})
            if record.pending_action == "address":
                return frozenset({"address_update"})
            if record.pending_action == "reattempt":
                return frozenset({"reattempt"})
            if record.pending_action == "rto":
                return frozenset({"rto"})
            if record.pending_action == "payment-mode":
                return frozenset({"prepaid"})
        if extracted.intent in {IntentType.CORRECT_ADDRESS, IntentType.ADD_LANDMARK}:
            return frozenset({"address_update", "reattempt"})
        if extracted.intent == IntentType.SCHEDULE_REATTEMPT:
            return frozenset({"reattempt"})
        if extracted.intent == IntentType.REFUSE_ORDER:
            return frozenset({"rto"})
        if extracted.intent == IntentType.SWITCH_TO_PREPAID:
            return frozenset({"prepaid"})
        return frozenset()

    def handle_customer_message(
        self,
        conversation_id: str,
        text: str,
        *,
        tenant_id: str = "evaluation",
    ) -> list[str]:
        loaded = self.conv_store.get(conversation_id, tenant_id=tenant_id)
        if loaded is None:
            raise KeyError(f"conversation not found: {conversation_id}")
        record, _ = loaded
        self.conv_store.append_message(
            conversation_id,
            "customer",
            text,
            tenant_id=record.tenant_id,
        )
        refreshed = self.conv_store.get(conversation_id, tenant_id=record.tenant_id)
        if refreshed is None:
            raise KeyError(f"conversation not found: {conversation_id}")
        record, credential_ref = refreshed
        if record.automation_paused or record.human_owner_id:
            return []
        try:
            api_key = (
                self.credential_provider.resolve(record.tenant_id, credential_ref)
                if credential_ref
                else None
            )
        except CredentialError:
            api_key = None

        if record.state in {ConversationState.OPTED_OUT, ConversationState.CLOSED}:
            return []
        if record.state in TERMINAL_STATES:
            if record.state in {ConversationState.RESOLVED, ConversationState.REFUSED}:
                return self._reply(record, prompts.completed_conversation_message(record.language))
            if record.state == ConversationState.ESCALATED:
                return self._reply(record, prompts.escalation_message(record.language))
            return []

        fallback_lang = record.language if record.turn_count > 1 else record.preferred_language
        extracted = extract_intent(
            text,
            reason_code=record.reason_code,
            active_language=fallback_lang,
            pending_action=record.pending_action,
            today=self._today_fn(),
        )
        if extracted.intent == IntentType.OPT_OUT and not is_explicit_opt_out(text):
            extracted = extract_intent_deterministic(
                text,
                reason_code=record.reason_code,
                active_language=fallback_lang,
                pending_action=record.pending_action,
                today=self._today_fn(),
            )
        brand_settings = self._brand_settings(record.tenant_id, record.brand)
        if extracted.language not in brand_settings.supported_languages:
            extracted.language = brand_settings.default_language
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

        required_actions = self._required_actions_for_message(record, extracted)
        if not required_actions.issubset(brand_settings.allowed_actions):
            self._move(
                record,
                ConversationState.ESCALATED,
                escalation_reason="brand_policy_restriction",
            )
            return self._reply(record, prompts.escalation_message(record.language))

        # 2. Abusive / discount demand / off-topic
        if extracted.intent == IntentType.ABUSIVE_OR_OFF_TOPIC:
            if extracted.sub_signal == "abusive":
                self._move(record, ConversationState.CLOSED)
                return self._reply(record, prompts.polite_close_abusive(record.language))
            if extracted.sub_signal == "discount_or_refund_request":
                return self._reply(record, prompts.no_promise_message(record.language))
            if extracted.sub_signal == "off_topic":
                self._move(
                    record,
                    ConversationState.ESCALATED,
                    escalation_reason="unsupported_request",
                )
                return self._reply(record, prompts.redirect_message(record.language))
            return self._reply(record, prompts.redirect_message(record.language))

        # 3. Human escalation / disputed order
        if extracted.intent == IntentType.REQUEST_HUMAN:
            self._move(
                record,
                ConversationState.ESCALATED,
                escalation_reason="customer_requested_human",
            )
            disputed = extracted.sub_signal == "disputed_order"
            return self._reply(record, prompts.escalation_message(record.language, disputed=disputed))

        # 4. Confirmation step before any TMS write-back
        if record.state == ConversationState.AWAITING_CONFIRMATION and record.pending_action:
            if extracted.sub_signal == "confirmed_yes":
                if not api_key:
                    self._move(record, ConversationState.READY_FOR_WRITEBACK)
                    record.last_error = "missing_tms_credential"
                    self._move(record, ConversationState.ESCALATED, escalation_reason="tms_error")
                    return self._reply(record, prompts.escalation_message(record.language))
                if record.pending_action == "address_and_reattempt":
                    return self._write_address_and_reattempt(record, api_key)
                self._move(record, ConversationState.READY_FOR_WRITEBACK)
                with self._client_factory(api_key) as client:
                    res = resolution.execute_writeback(
                        client,
                        record,
                        record.pending_action,
                        today=self._today_fn(),
                    )
                record.write_status = res.status
                record.last_error = res.error
                if res.status in {"succeeded", "already_applied"}:
                    target = ConversationState.REFUSED if record.pending_action == "rto" else ConversationState.RESOLVED
                    self._move(record, target)
                    return self._reply(record, prompts.writeback_success_message(record.language, record.pending_action))
                self._move(
                    record,
                    ConversationState.ESCALATED,
                    escalation_reason=(
                        "tms_uncertain" if res.status == "uncertain" else "tms_error"
                    ),
                )
                return self._reply(record, prompts.escalation_message(record.language))

            if extracted.sub_signal == "rejected_no":
                if record.pending_action == "address_and_reattempt":
                    record.collected_data.pop("date", None)
                    record.collected_data.pop("slot", None)
                    self._move(record, ConversationState.COLLECTING_INFORMATION)
                    return self._reply(
                        record,
                        prompts.ask_missing_reattempt(
                            record.language,
                            need_date=True,
                            need_slot=True,
                        ),
                    )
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
            if record.pending_action != "address_and_reattempt":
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
                    record.last_error = "missing_tms_credential"
                    self._move(record, ConversationState.ESCALATED, escalation_reason="tms_error")
                    return self._reply(record, prompts.escalation_message(record.language))
                try:
                    with self._client_factory(api_key) as client:
                        ok, reason = resolution.validate_and_check_pincode(client, pin)
                except TMSError as exc:
                    record.last_error = type(exc).__name__
                    self._move(record, ConversationState.ESCALATED, escalation_reason="tms_error")
                    return self._reply(record, prompts.escalation_message(record.language))
                if ok is None:
                    record.last_error = reason
                    self._move(record, ConversationState.ESCALATED, escalation_reason="tms_error")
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

            record.pending_action = "address_and_reattempt"
            need_date = not record.collected_data.get("date")
            need_slot = not record.collected_data.get("slot")
            if need_date or need_slot:
                self._move(record, ConversationState.COLLECTING_INFORMATION)
                return self._reply(
                    record,
                    prompts.ask_missing_reattempt(
                        record.language,
                        need_date,
                        need_slot,
                    ),
                )
            self._move(record, ConversationState.AWAITING_CONFIRMATION)
            return self._reply(
                record,
                prompts.confirmation_prompt(
                    record.language,
                    "address_and_reattempt",
                    record.collected_data,
                ),
            )

        # 8. Re-attempt scheduling
        if extracted.intent == IntentType.SCHEDULE_REATTEMPT:
            if record.pending_action != "address_and_reattempt":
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
            return self._reply(
                record,
                prompts.confirmation_prompt(
                    record.language,
                    record.pending_action,
                    record.collected_data,
                ),
            )

        # 9. Unclear fallback
        if record.state == ConversationState.AWAITING_CONFIRMATION and record.pending_action:
            return self._reply(record, prompts.confirmation_prompt(record.language, record.pending_action, record.collected_data))
        return self._reply(record, prompts.redirect_message(record.language))

    def send_reminder(
        self,
        conversation_id: str,
        *,
        tenant_id: str = "evaluation",
    ) -> list[str]:
        """Run one durable reminder attempt immediately for legacy callers."""
        loaded = self.conv_store.get(conversation_id, tenant_id=tenant_id)
        if loaded is None:
            raise KeyError(f"conversation not found: {conversation_id}")
        record, _ = loaded
        if (
            record.turn_count > 0
            or record.state
            not in {
                ConversationState.AWAITING_CUSTOMER,
                ConversationState.COLLECTING_INFORMATION,
                ConversationState.AWAITING_CONFIRMATION,
            }
            or record.automation_paused
            or record.human_owner_id
        ):
            return []
        if not self.workflow_store.make_reminder_due(tenant_id, conversation_id):
            return []
        self.workflow_store.run_reminder_cycle(
            self.messaging_adapter,
            initial_wait_seconds=self.reminder_initial_wait_seconds,
            response_timeout_seconds=self.reminder_response_timeout_seconds,
        )
        return [prompts.reminder_message(record.language)]
