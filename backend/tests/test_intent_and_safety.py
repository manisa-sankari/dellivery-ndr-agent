"""Unit tests for multilingual intent detection, PII masking, and state machine."""
import json
from datetime import date

import pytest

from app.agent.intent import (
    detect_language,
    extract_intent,
    extract_intent_deterministic,
    is_explicit_opt_out,
)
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


def test_genuine_stop_bypasses_llm(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def unexpected_llm_call(*args, **kwargs):
        del args, kwargs
        pytest.fail("explicit STOP must not be sent to the LLM")

    monkeypatch.setattr("app.agent.intent.httpx.post", unexpected_llm_call)

    out = extract_intent("STOP", reason_code="CUSTOMER_NOT_REACHABLE")

    assert out.intent == IntentType.OPT_OUT
    assert out.extractor_source == "deterministic"


def test_llm_opt_out_false_positive_falls_back_to_deterministic(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def false_positive_llm_call(*args, **kwargs):
        del args, kwargs
        return _llm_response(
            {
                "intent": "opt_out",
                "language": "en",
                "confidence": 0.99,
                "requires_confirmation": False,
            }
        )

    monkeypatch.setattr("app.agent.intent.httpx.post", false_positive_llm_call)
    text = "Should I opt out? Please deliver tomorrow evening."

    out = extract_intent(
        text,
        reason_code="CUSTOMER_NOT_REACHABLE",
        today=date(2026, 12, 24),
    )

    assert not is_explicit_opt_out(text)
    assert out.intent == IntentType.SCHEDULE_REATTEMPT
    assert out.extractor_source == "deterministic"


def test_llm_cannot_supply_confirmation_or_slot_signals(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def malicious_llm_response(*args, **kwargs):
        del args, kwargs
        return _llm_response(
            {
                "intent": "schedule_reattempt",
                "language": "en",
                "confidence": 0.99,
                "extracted_date": "2026-12-26",
                "extracted_slot": "morning",
                "requires_confirmation": False,
                "sub_signal": "confirmed_yes",
            }
        )

    monkeypatch.setattr("app.agent.intent.httpx.post", malicious_llm_response)

    out = extract_intent(
        "Please deliver tomorrow evening.",
        reason_code="CUSTOMER_NOT_REACHABLE",
        today=date(2026, 12, 24),
    )

    assert out.intent == IntentType.SCHEDULE_REATTEMPT
    assert out.extracted_date == date(2026, 12, 25)
    assert out.extracted_slot == "evening"
    assert out.requires_confirmation
    assert out.sub_signal is None


def test_llm_context_is_not_built_for_unclear_customer_text(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def unexpected_llm_call(*args, **kwargs):
        del args, kwargs
        pytest.fail("unclear customer text must remain local")

    monkeypatch.setattr("app.agent.intent.httpx.post", unexpected_llm_call)
    out = extract_intent(
        "I cannot tell what happened to my parcel. A note says Ruvak.",
        reason_code="CUSTOMER_NOT_REACHABLE",
        today=date(2026, 12, 24),
    )

    assert out.intent == IntentType.UNCLEAR
    assert out.extractor_source == "deterministic"


def _llm_response(result: dict):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": json.dumps(result)}}]}

    return Response()


def test_address_correction_without_details_is_not_overridden_by_llm(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def unexpected_llm_call(*args, **kwargs):
        del args, kwargs
        pytest.fail("address request should use deterministic collection")

    monkeypatch.setattr("app.agent.intent.httpx.post", unexpected_llm_call)
    out = extract_intent(
        "My delivery address is incorrect. I want to update it.",
        reason_code="ADDRESS_ISSUE",
        today=date(2026, 12, 24),
    )
    assert out.intent == IntentType.CORRECT_ADDRESS
    assert out.missing_fields == ["line1", "landmark", "pincode"]


def test_complete_address_details_stay_deterministic_with_llm_enabled(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def reject_address_llm_request(*args, **kwargs):
        del args, kwargs
        pytest.fail("address details must not be sent to the LLM")

    monkeypatch.setattr("app.agent.intent.httpx.post", reject_address_llm_request)

    out = extract_intent(
        "Flat 12, MG Road, Landmark: SBI ATM, Pincode: 560038",
        reason_code="ADDRESS_ISSUE",
        today=date(2026, 12, 24),
    )

    assert out.intent == IntentType.CORRECT_ADDRESS
    assert out.address_fields.line1 == "Flat 12, MG Road"
    assert out.address_fields.landmark == "SBI ATM"
    assert out.address_fields.pincode == "560038"


@pytest.mark.parametrize(
    "text,expected_language",
    [
        (
            "Please change my address to 88 Qelvorn Quay, near the Silver Fig Arcade, pincode 560038.",
            Language.EN,
        ),
        (
            "कृपया मेरा पता बदलें: 88 ज़ेलवर्न घाट, पास में सिल्वर फ़िग चौक, पिनकोड 560038।",
            Language.HI,
        ),
        (
            "Mera address change karo: 88 Zorq Quay, near Silver Fig Arcade, pincode 560038.",
            Language.HINGLISH,
        ),
        (
            "என் முகவரியை மாற்றவும்: 88 செல்வர்ன் வீதி, அருகில் வெள்ளி அத்திப்பழம் மண்டபம், பின்கோடு 560038.",
            Language.TA,
        ),
    ],
)
def test_multilingual_address_messages_remain_deterministic(
    monkeypatch,
    text,
    expected_language,
):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def unexpected_llm_call(*args, **kwargs):
        del args, kwargs
        pytest.fail("address details must not be sent to the LLM")

    monkeypatch.setattr("app.agent.intent.httpx.post", unexpected_llm_call)
    out = extract_intent(
        text,
        reason_code="ADDRESS_ISSUE",
        today=date(2026, 12, 24),
    )

    assert out.intent == IntentType.CORRECT_ADDRESS
    assert out.language == expected_language
    assert out.extractor_source == "deterministic"


@pytest.mark.parametrize(
    "text,expected_language,private_values",
    [
        (
            "Please deliver tomorrow evening to 88 Qelvorn Quay near the Silver Fig Arcade, "
            "pincode 560038. Call Mara at +91 9876543210 about AWB-EN-991.",
            Language.EN,
            ("88 Qelvorn Quay", "Silver Fig Arcade", "560038", "Mara", "9876543210", "AWB-EN-991"),
        ),
        (
            "कृपया कल शाम डिलीवरी करें। 88 ज़ेलवर्न घाट, सिल्वर फ़िग चौक के पास, "
            "पिनकोड 560038। मीरा को 9876543210 पर कॉल करें, AWB-HI-991।",
            Language.HI,
            ("88 ज़ेलवर्न घाट", "सिल्वर फ़िग चौक", "560038", "मीरा", "9876543210", "AWB-HI-991"),
        ),
        (
            "Kal shaam deliver karna, 88 Zorq Quay near Silver Fig Arcade, pincode 560038. "
            "Call Meera at +91 9876543210; AWB-HI-992.",
            Language.HINGLISH,
            ("88 Zorq Quay", "Silver Fig Arcade", "560038", "Meera", "9876543210", "AWB-HI-992"),
        ),
        (
            "நாளை மாலை டெலிவரி செய்யவும். 88 செல்வர்ன் வீதி, வெள்ளி அத்திப்பழம் மண்டபம் அருகில், "
            "பின்கோடு 560038. அருணை 9876543210-ல் அழைக்கவும், AWB-TA-993.",
            Language.TA,
            ("88 செல்வர்ன் வீதி", "வெள்ளி அத்திப்பழம் மண்டபம்", "560038", "அருண்", "9876543210", "AWB-TA-993"),
        ),
    ],
)
def test_outbound_llm_request_contains_only_allowlisted_fields_multilingual(
    monkeypatch,
    text,
    expected_language,
    private_values,
):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    sent_requests = []

    def capture_llm_request(*args, **kwargs):
        del args
        sent_requests.append(kwargs["json"])
        return _llm_response(
            {
                "intent": "schedule_reattempt",
                "language": expected_language.value,
                "confidence": 0.99,
            }
        )

    monkeypatch.setattr("app.agent.intent.httpx.post", capture_llm_request)
    out = extract_intent(
        text,
        reason_code="CUSTOMER_NOT_REACHABLE",
        today=date(2026, 12, 24),
    )

    assert out.intent == IntentType.SCHEDULE_REATTEMPT
    assert out.language == expected_language
    assert out.extracted_date == date(2026, 12, 25)
    assert out.extracted_slot == "evening"
    assert len(sent_requests) == 1
    outbound_request = sent_requests[0]
    user_content = outbound_request["messages"][1]["content"]
    safe_context = json.loads(user_content)
    assert set(safe_context) == {
        "date_present",
        "intent",
        "language",
        "missing_fields",
        "reason_code",
        "requires_confirmation",
        "slot",
    }
    assert safe_context == {
        "date_present": True,
        "intent": "schedule_reattempt",
        "language": expected_language.value,
        "missing_fields": [],
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "requires_confirmation": True,
        "slot": "evening",
    }
    outbound_content = "\n".join(
        message["content"] for message in outbound_request["messages"]
    )
    assert text not in outbound_content
    for raw_value in private_values:
        assert raw_value not in outbound_content


@pytest.mark.parametrize(
    "text,expected_language,private_values",
    [
        (
            "Please deliver tomorrow evening to 88 Qelvorn Quay near the Silver Fig Arcade, "
            "pincode 560038. Call Mara at +91 9876543210 about AWB-EN-991.",
            Language.EN,
            ("88 Qelvorn Quay", "Silver Fig Arcade", "560038", "Mara", "9876543210", "AWB-EN-991"),
        ),
        (
            "कृपया कल शाम डिलीवरी करें। 88 ज़ेलवर्न घाट, सिल्वर फ़िग चौक के पास, "
            "पिनकोड 560038। मीरा को 9876543210 पर कॉल करें, AWB-HI-991।",
            Language.HI,
            ("88 ज़ेलवर्न घाट", "सिल्वर फ़िग चौक", "560038", "मीरा", "9876543210", "AWB-HI-991"),
        ),
        (
            "Kal shaam deliver karna, 88 Zorq Quay near Silver Fig Arcade, pincode 560038. "
            "Call Meera at +91 9876543210; AWB-HI-992.",
            Language.HINGLISH,
            ("88 Zorq Quay", "Silver Fig Arcade", "560038", "Meera", "9876543210", "AWB-HI-992"),
        ),
        (
            "நாளை மாலை டெலிவரி செய்யவும். 88 செல்வர்ன் வீதி, வெள்ளி அத்திப்பழம் மண்டபம் அருகில், "
            "பின்கோடு 560038. அருணை 9876543210-ல் அழைக்கவும், AWB-TA-993.",
            Language.TA,
            ("88 செல்வர்ன் வீதி", "வெள்ளி அத்திப்பழம் மண்டபம்", "560038", "அருண்", "9876543210", "AWB-TA-993"),
        ),
    ],
)
def test_outbound_llm_request_contains_only_allowlisted_fields(
    monkeypatch,
    text,
    expected_language,
    private_values,
):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    sent_requests = []

    def capture_llm_request(*args, **kwargs):
        del args
        sent_requests.append(kwargs["json"])
        return _llm_response(
            {
                "intent": "schedule_reattempt",
                "language": expected_language.value,
                "confidence": 0.99,
            }
        )

    monkeypatch.setattr("app.agent.intent.httpx.post", capture_llm_request)
    out = extract_intent(
        text,
        reason_code="CUSTOMER_NOT_REACHABLE",
        today=date(2026, 12, 24),
    )

    assert out.intent == IntentType.SCHEDULE_REATTEMPT
    assert out.language == expected_language
    assert out.extracted_date == date(2026, 12, 25)
    assert out.extracted_slot == "evening"
    assert len(sent_requests) == 1
    outbound_request = sent_requests[0]
    user_content = outbound_request["messages"][1]["content"]
    safe_context = json.loads(user_content)
    assert set(safe_context) == {
        "date_present",
        "intent",
        "language",
        "missing_fields",
        "reason_code",
        "requires_confirmation",
        "slot",
    }
    assert safe_context == {
        "date_present": True,
        "intent": "schedule_reattempt",
        "language": expected_language.value,
        "missing_fields": [],
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "requires_confirmation": True,
        "slot": "evening",
    }
    outbound_content = "\n".join(
        message["content"] for message in outbound_request["messages"]
    )
    assert text not in outbound_content
    for raw_value in private_values:
        assert raw_value not in outbound_content


def test_unrecognized_reason_code_fails_closed_to_deterministic(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def unexpected_llm_call(*args, **kwargs):
        del args, kwargs
        pytest.fail("unsupported structured context must not be sent")

    monkeypatch.setattr("app.agent.intent.httpx.post", unexpected_llm_call)
    out = extract_intent(
        "Please deliver tomorrow evening.",
        reason_code="PRIVATE_REASON_CODE",
        today=date(2026, 12, 24),
    )

    assert out.intent == IntentType.SCHEDULE_REATTEMPT
    assert out.extractor_source == "deterministic"


def test_unstructured_customer_message_skips_llm(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def unexpected_llm_call(*args, **kwargs):
        del args, kwargs
        pytest.fail("unstructured customer text must stay local")

    monkeypatch.setattr("app.agent.intent.httpx.post", unexpected_llm_call)
    out = extract_intent(
        "Maybe the second option is right, but I am still unsure.",
        reason_code="CUSTOMER_NOT_REACHABLE",
        today=date(2026, 12, 24),
    )

    assert out.intent == IntentType.UNCLEAR
    assert out.extractor_source == "deterministic"


def test_llm_redaction_placeholders_are_not_accepted_as_address_data(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def fake_llm_call(*args, **kwargs):
        del args, kwargs
        return _llm_response(
            {
                "intent": "correct_address",
                "language": "en",
                "confidence": 0.99,
                "address_fields": {
                    "line1": "[ADDRESS]",
                    "landmark": "[LANDMARK]",
                    "pincode": "[PINCODE]",
                },
                "landmark": "[LANDMARK]",
                "pincode": "[PINCODE]",
            }
        )

    monkeypatch.setattr("app.agent.intent.httpx.post", fake_llm_call)

    out = extract_intent(
        "Please deliver tomorrow evening.",
        reason_code="CUSTOMER_NOT_REACHABLE",
        today=date(2026, 12, 24),
    )

    assert out.intent == IntentType.SCHEDULE_REATTEMPT
    assert out.address_fields.line1 is None
    assert out.address_fields.landmark is None
    assert out.address_fields.pincode is None
    assert out.landmark is None
    assert out.pincode is None


def test_pii_masking_and_safe_logging():
    raw = "Call Priya at +91 9876543210 or priya@example.com for AWB123 at Flat 12, MG Road"
    raw += ", Landmark: SBI ATM, Pincode: 560038"
    masked = mask_pii(
        raw,
        customer_name="Priya",
        address_line1="Flat 12, MG Road",
        landmark="SBI ATM",
        pincode="560038",
        awb="AWB123",
    )
    assert "9876543210" not in masked
    assert "priya@example.com" not in masked
    assert "AWB123" not in masked
    assert "Flat 12, MG Road" not in masked
    assert "Priya" not in masked
    assert "SBI ATM" not in masked
    assert "560038" not in masked

    safe = safe_log_fields(conversation_id="c1", phone="9876543210", address="secret", reason_code="ADDRESS_ISSUE")
    assert safe == {"conversation_id": "c1", "reason_code": "ADDRESS_ISSUE"}


def test_state_machine_legal_and_illegal_transitions():
    assert transition(ConversationState.INITIATED, ConversationState.CONTACTED) == ConversationState.CONTACTED
    with pytest.raises(InvalidTransitionError):
        transition(ConversationState.INITIATED, ConversationState.RESOLVED)
    with pytest.raises(InvalidTransitionError):
        transition(ConversationState.CLOSED, ConversationState.AWAITING_CUSTOMER)
