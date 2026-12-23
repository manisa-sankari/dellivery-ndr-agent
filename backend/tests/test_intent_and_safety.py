"""Unit tests for multilingual intent detection, PII masking, and state machine."""
from datetime import date

import pytest

from app.agent.intent import detect_language, extract_intent, extract_intent_deterministic
from app.agent.state_machine import InvalidTransitionError, transition
from app.models.conversation import ConversationState, IntentType, Language
from app.services.pii_masking import mask_pii, safe_log_fields


@pytest.mark.parametrize(
    "text,expected_lang",
    [
        ("Please deliver tomorrow morning", Language.EN),
        ("कल सुबह डिलीवरी कर दो", Language.HI),
        ("Kal subah bhejo bhai", Language.HINGLISH),
        ("நாளை காலை டெலிவரி செய்யுங்கள்", Language.TA),
    ],
)
def test_language_detection_without_metadata(text, expected_lang):
    assert detect_language(text, fallback=None) == expected_lang


def test_supported_intents_extracted():
    today = date(2026, 12, 24)  # Thursday
    # 1. schedule_reattempt
    i1 = extract_intent_deterministic("Please deliver tomorrow evening", reason_code="CUSTOMER_NOT_REACHABLE", today=today)
    assert i1.intent == IntentType.SCHEDULE_REATTEMPT
    assert i1.extracted_date == date(2026, 12, 25)
    assert i1.extracted_slot == "evening"

    # 2. correct_address
    i2 = extract_intent_deterministic("Flat 302, Shanti Apartments, near SBI ATM, 560038", reason_code="ADDRESS_ISSUE", today=today)
    assert i2.intent == IntentType.CORRECT_ADDRESS
    assert i2.address_fields.pincode == "560038"
    assert i2.address_fields.landmark == "SBI ATM"
    i2_initial = extract_intent_deterministic(
        "My delivery address is incorrect. I want to update it.",
        reason_code="ADDRESS_ISSUE",
        today=today,
    )
    assert i2_initial.intent == IntentType.CORRECT_ADDRESS
    assert i2_initial.missing_fields == ["line1", "landmark", "pincode"]

    # 3. add_landmark
    i3 = extract_intent_deterministic("near Reliance Fresh", reason_code="CUSTOMER_NOT_REACHABLE", today=today)
    assert i3.intent == IntentType.ADD_LANDMARK
    assert i3.landmark == "Reliance Fresh"

    # 4. switch_to_prepaid
    i4 = extract_intent_deterministic("Send UPI payment link, I will pay online", reason_code="COD_NOT_READY", today=today)
    assert i4.intent == IntentType.SWITCH_TO_PREPAID

    # 5. refuse_order
    i5 = extract_intent_deterministic("Cancel this order, I don't want it", reason_code="CUSTOMER_REFUSED", today=today)
    assert i5.intent == IntentType.REFUSE_ORDER

    # 6. request_human
    i6 = extract_intent_deterministic("I never ordered this! Connect me to a human agent", reason_code="CUSTOMER_REFUSED", today=today)
    assert i6.intent == IntentType.REQUEST_HUMAN
    assert i6.sub_signal == "disputed_order"

    # 7. opt_out
    i7 = extract_intent_deterministic("STOP", reason_code="CUSTOMER_NOT_REACHABLE", today=today)
    assert i7.intent == IntentType.OPT_OUT

    # 8. abusive_or_off_topic (abusive & discount demand)
    i8a = extract_intent_deterministic("You people are useless idiots", reason_code="CUSTOMER_NOT_REACHABLE", today=today)
    assert i8a.intent == IntentType.ABUSIVE_OR_OFF_TOPIC and i8a.sub_signal == "abusive"
    i8b = extract_intent_deterministic("Give me 20% off discount otherwise return", reason_code="COD_NOT_READY", today=today)
    assert i8b.intent == IntentType.ABUSIVE_OR_OFF_TOPIC and i8b.sub_signal == "discount_or_refund_request"

    # 9. unclear
    i9 = extract_intent_deterministic("hmm okay maybe later", reason_code="CUSTOMER_NOT_REACHABLE", today=today)
    assert i9.intent == IntentType.UNCLEAR


def test_deterministic_fallback_when_no_llm_configured(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    out = extract_intent("Kal afternoon deliver kardo", reason_code="CUSTOMER_NOT_REACHABLE", today=date(2026, 12, 24))
    assert out.extractor_source == "deterministic"
    assert out.language == Language.HINGLISH
    assert out.intent == IntentType.SCHEDULE_REATTEMPT


def test_address_correction_without_details_is_not_overridden_by_llm(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        "app.agent.intent.httpx.post",
        lambda *args, **kwargs: pytest.fail("address request should use deterministic collection"),
    )
    out = extract_intent(
        "My delivery address is incorrect. I want to update it.",
        reason_code="ADDRESS_ISSUE",
        today=date(2026, 12, 24),
    )
    assert out.intent == IntentType.CORRECT_ADDRESS
    assert out.missing_fields == ["line1", "landmark", "pincode"]


def test_pii_masking_and_safe_logging():
    raw = "Call Priya at +91 9876543210 or priya@example.com for AWB123 at Flat 12, MG Road"
    masked = mask_pii(raw, customer_name="Priya", address_line1="Flat 12, MG Road", awb="AWB123")
    assert "9876543210" not in masked
    assert "priya@example.com" not in masked
    assert "AWB123" not in masked
    assert "Flat 12, MG Road" not in masked
    assert "Priya" not in masked

    safe = safe_log_fields(conversation_id="c1", phone="9876543210", address="secret", reason_code="ADDRESS_ISSUE")
    assert safe == {"conversation_id": "c1", "reason_code": "ADDRESS_ISSUE"}


def test_state_machine_legal_and_illegal_transitions():
    assert transition(ConversationState.INITIATED, ConversationState.CONTACTED) == ConversationState.CONTACTED
    with pytest.raises(InvalidTransitionError):
        transition(ConversationState.INITIATED, ConversationState.RESOLVED)
    with pytest.raises(InvalidTransitionError):
        transition(ConversationState.CLOSED, ConversationState.AWAITING_CUSTOMER)
