"""Pydantic models and enums for the Dellivery NDR conversation engine."""
from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class Language(str, Enum):
    EN = "en"
    HI = "hi"
    HINGLISH = "hinglish"
    TA = "ta"


class IntentType(str, Enum):
    SCHEDULE_REATTEMPT = "schedule_reattempt"
    CORRECT_ADDRESS = "correct_address"
    ADD_LANDMARK = "add_landmark"
    SWITCH_TO_PREPAID = "switch_to_prepaid"
    REFUSE_ORDER = "refuse_order"
    REQUEST_HUMAN = "request_human"
    OPT_OUT = "opt_out"
    ABUSIVE_OR_OFF_TOPIC = "abusive_or_off_topic"
    UNCLEAR = "unclear"


class ConversationState(str, Enum):
    INITIATED = "INITIATED"
    CONTACTED = "CONTACTED"
    AWAITING_CUSTOMER = "AWAITING_CUSTOMER"
    COLLECTING_INFORMATION = "COLLECTING_INFORMATION"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    VALIDATING = "VALIDATING"
    READY_FOR_WRITEBACK = "READY_FOR_WRITEBACK"
    RESOLVED = "RESOLVED"
    REFUSED = "REFUSED"
    ESCALATED = "ESCALATED"
    OPTED_OUT = "OPTED_OUT"
    CLOSED = "CLOSED"


class AddressFields(BaseModel):
    line1: str | None = None
    landmark: str | None = None
    city: str | None = None
    pincode: str | None = None


class ExtractedIntent(BaseModel):
    intent: IntentType
    language: Language
    confidence: float = Field(ge=0.0, le=1.0)
    extracted_date: date | None = None
    extracted_slot: Literal["morning", "afternoon", "evening"] | None = None
    address_fields: AddressFields = Field(default_factory=AddressFields)
    pincode: str | None = None
    landmark: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    requires_confirmation: bool = True
    sub_signal: str | None = None
    extractor_source: Literal["deterministic", "llm"] = "deterministic"


class ConversationMessage(BaseModel):
    role: Literal["agent", "customer", "system"]
    text: str
    created_at: str


class ConversationRecord(BaseModel):
    conversation_id: str
    awb: str
    ndr_id: str | None = None
    reason_code: str
    brand: str | None = None
    city: str | None = None
    payment_mode: str = "COD"
    cod_amount: int | None = None
    preferred_language: Language | None = None
    language: Language = Language.EN
    state: ConversationState = ConversationState.INITIATED
    pending_action: str | None = None
    collected_data: dict[str, Any] = Field(default_factory=dict)
    reminder_sent: bool = False
    turn_count: int = 0
    write_status: str | None = None
    last_error: str | None = None
    messages: list[ConversationMessage] = Field(default_factory=list)
    created_at: str
    updated_at: str


class EvalCreateConversationRequest(BaseModel):
    awb: str = Field(min_length=1)
    tms_api_key: str = Field(min_length=1)


class EvalMessageText(BaseModel):
    text: str


class EvalCreateConversationResponse(BaseModel):
    conversation_id: str
    messages: list[EvalMessageText]


class EvalSendMessageRequest(BaseModel):
    text: str


class EvalSendMessageResponse(BaseModel):
    messages: list[EvalMessageText]
