"""Multilingual intent & slot detection with PII-masked LLM option and deterministic fallback."""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import date, datetime, timedelta
from typing import Literal

import httpx

from app.agent.prompts import LLM_SYSTEM_PROMPT
from app.integrations.tms_client import IST
from app.models.conversation import AddressFields, ExtractedIntent, IntentType, Language

log = logging.getLogger("ndr.intent")

_SAFE_LLM_REASON_CODES = frozenset({
    "CUSTOMER_NOT_REACHABLE",
    "ADDRESS_ISSUE",
    "FUTURE_DELIVERY_REQUESTED",
    "CUSTOMER_REFUSED",
    "COD_NOT_READY",
})
_SAFE_LLM_MISSING_FIELDS = frozenset({"date", "slot", "line1", "landmark", "pincode"})

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")

_HINGLISH_WORDS = frozenset({
    "aaj", "kal", "parso", "subah", "dopahar", "shaam", "sham", "haan", "han",
    "nahi", "nahin", "bhai", "karo", "kardo", "bhejo", "bhej", "paisa", "paise",
    "mera", "meri", "ghar", "gali", "paas", "chahiye", "mat", "ruko", "theek",
    "thik", "kyunki", "aap", "hum", "mujhe", "kya", "hai", "hoga", "batao",
    "batayein", "band", "wapas", "samne", "mandir", "dukaan", "kijiye", "karna",
    "dijiye", "dedo", "liye", "mein", "pe", "ko", "se", "ka", "ki", "ke",
})

_STOP_PATTERNS = (
    r"^\s*(?:please\s+)?(?:stop|unsubscribe|opt[\s-]?out)\s*[.!]*$",
    r"\b(?:please\s+)?stop\s+(?:sending|messaging|contacting|calling|texting)\b",
    r"\b(?:do not|don't|dont)\s+(?:send|message|contact|call)\s+me\b",
    r"\bi\s+(?:want|would like)\s+to\s+(?:opt[\s-]?out|unsubscribe)\b",
    r"\bmessage\s+mat\b",
    r"मैसेज\s*मत",
    r"^\s*(?:band\s+kar(?:o|do)?|रोको|बंद\s*करो|நிறுத்து)\s*[.!]*$",
    r"மெசேஜ்\s*வேண்டாம்",
)

_ABUSIVE_WORDS = (
    "idiot", "stupid", "moron", "useless", "shut up", "scam", "cheat", "bakwas",
    "bewakoof", "pagal", "gandu", "harami", "chutiya", "kamina", "bakchodi",
    "बकवास", "बेवकूफ", "पागल", "चोर", "मुर्ख", "முட்டாள்", "நாய்", "ஏமாற்று",
)

_DISCOUNT_REFUND_WORDS = (
    "discount", "refund", "cashback", "free delivery", "coupon", "compensation",
    "waive", "10% off", "20% off", "छूट", "रिफंड", "फ्री", "मुफ्त",
    "தள்ளுபடி", "பணம் திரும்ப", "இலவச",
)

_OFF_TOPIC_WORDS = (
    "weather", "cricket", "score", "movie", "joke", "politics", "recipe",
    "bitcoin", "stock", "मौसम", "क्रिकेट", "வானிலை", "கிரிக்கெட்",
)

_HUMAN_DISPUTE_WORDS = (
    "human", "agent", "manager", "supervisor", "support", "representative",
    "customer care", "talk to someone", "real person", "never ordered",
    "didn't order", "did not order", "not my order", "didn t order",
    "wrong order", "wrong item", "received the wrong",
    "maine order nahi", "mera order nahi", "गलत ऑर्डर", "मैंने ऑर्डर नहीं किया",
    "कस्टमर केयर", "एजेंट", "நான் ஆர்டர் செய்யவில்லை", "ஆள்", "ஏஜென்ட்",
)

_PREPAID_WORDS = (
    "prepaid", "online", "upi", "gpay", "google pay", "phonepe", "paytm",
    "netbanking", "card", "payment link", "pay online", "qr",
    "प्रीपेड", "ऑनलाइन", "यूपीआई", "भुगतान लिंक", "ஆன்லைன்", "ப்ரீபெய்ட்",
)

_REFUSE_WORDS = (
    "refuse", "cancel", "return", "rto", "don't want", "dont want", "do not want",
    "reject", "nahi chahiye", "wapas", "mat bhejo order", "return kardo",
    "रद्द", "वापस", "नहीं चाहिए", "कैंसल", "வேண்டாம்", "ரத்து", "திருப்பி",
)

_CONFIRM_WORDS = frozenset({
    "yes", "y", "yeah", "yep", "ok", "okay", "confirm", "confirmed", "sure",
    "proceed", "haan", "han", "ji", "theek", "thik", "kardo",
    "हाँ", "हां", "जी", "ठीक", "ஆம்", "சரி",
})

_CONFIRM_FILLERS = frozenset({
    "i", "we", "please", "plz", "do", "it", "this", "kar", "hai", "hain", "aap", "me", "my", "order",
    "है", "हैं", "मैं", "करता", "करती", "हूँ", "நான்",
})

_REJECT_WORDS = frozenset({
    "no", "n", "nope", "nah", "nahi", "nahin", "mat", "नहीं", "ना", "இல்லை",
})

_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}

_ADDRESS_CHANGE_WORDS = (
    "update", "change", "correct", "correction", "incorrect", "wrong", "fix", "modify",
    "बदल", "सुधार", "गलत", "மாற்ற", "திருத்த", "தவற",
)


def detect_language(text: str, fallback: Language | None = None) -> Language:
    """Detect English, Hindi, Hinglish, or Tamil without defaulting blindly when clear cues exist."""
    if _DEVANAGARI_RE.search(text):
        return Language.HI
    if _TAMIL_RE.search(text):
        return Language.TA
    tokens = set(re.findall(r"[a-z]+", text.lower()))
    if tokens & _HINGLISH_WORDS:
        return Language.HINGLISH
    if fallback is not None and len(tokens) <= 2 and not (tokens & {"schedule", "address", "confirm", "cancel", "morning", "afternoon", "evening"}):
        return fallback
    return fallback if (fallback is not None and not tokens) else Language.EN


def _extract_slot(text: str) -> Literal["morning", "afternoon", "evening"] | None:
    low = text.lower()
    if any(w in low for w in ("morning", "subah", "सुबह", "காலை")):
        return "morning"
    if any(w in low for w in ("afternoon", "dopahar", "दोपहर", "மதியம்")):
        return "afternoon"
    if any(w in low for w in ("evening", "shaam", "sham", "शाम", "மாலை")):
        return "evening"
    return None


def _extract_date(text: str, today: date) -> date | None:
    low = text.lower()
    # Explicit ISO YYYY-MM-DD
    m_iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if m_iso:
        try:
            return date.fromisoformat(m_iso.group(1))
        except ValueError:
            pass
    # DD/MM/YYYY or DD-MM-YYYY
    m_dmy = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", text)
    if m_dmy:
        try:
            return date(int(m_dmy.group(3)), int(m_dmy.group(2)), int(m_dmy.group(1)))
        except ValueError:
            pass
    # Relative terms (check day-after-tomorrow before tomorrow)
    if any(w in low for w in ("day after tomorrow", "parso", "परसों", "நாளை மறுநாள்")):
        return today + timedelta(days=2)
    if any(w in low for w in ("tomorrow", "kal", "कल", "நாளை")):
        return today + timedelta(days=1)
    if any(w in low for w in ("today", "aaj", "आज", "இன்று")):
        return today
    # Next occurrence of weekday name
    for name, wd in _WEEKDAYS.items():
        if re.search(rf"\b{name}\b", low):
            delta = (wd - today.weekday()) % 7
            return today + timedelta(days=delta)
    return None


def _extract_address_parts(text: str) -> tuple[str | None, str | None, str | None, bool]:
    """Return (line1, landmark, pincode, invalid_pincode_seen)."""
    pin_match = re.search(r"(?<!\d)(\d{5,6})(?!\d)", text)
    pincode = pin_match.group(1) if pin_match else None
    invalid_pin = bool(pincode and not re.fullmatch(r"[1-9]\d{5}", pincode))

    landmark = None
    lm_match = re.search(
        r"(?:landmark\s*[:\-]?\s*|near\s+|opp(?:osite)?\s+|beside\s+|behind\s+|ke\s+paas\s+|ke\s+samne\s+|के\s+पास\s+|के\s+सामने\s+|அருகில்\s+)([^,;\n]+)",
        text,
        flags=re.IGNORECASE,
    )
    if lm_match:
        landmark_text = re.split(
            r"\b(?:pincode|pin)\b\s*[:\-]?",
            lm_match.group(1),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        landmark = re.sub(r"\b\d{5,6}\b", "", landmark_text).strip(" .,-")

    # Strip landmark clause, dates, and pincode to inspect remaining address line
    cleaned = (text[: lm_match.start()] + " " + text[lm_match.end() :]) if lm_match else text
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/-]\d{1,2}[/-]\d{4}\b", "", cleaned)
    cleaned = re.sub(r"(?<!\d)\d{5,6}(?!\d)", "", cleaned)
    cleaned = re.sub(r"\b(pincode|pin|landmark|address|is|my|new|updated|hai|mera)\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-:")

    has_addr_cue = bool(
        re.search(r"\d|/", cleaned)
        or re.search(
            r"\b(flat|house|plot|sector|block|lane|street|road|nagar|colony|apartments|apartment|floor|gali|makan|phase|cross|main)\b",
            cleaned,
            flags=re.IGNORECASE,
        )
    )
    line1 = cleaned if len(cleaned) >= 5 and has_addr_cue else None
    return line1, landmark or None, pincode, invalid_pin


def is_explicit_opt_out(text: str) -> bool:
    """Only deterministic opt-out language may authorize immediate suppression."""
    low = text.lower().strip()
    return any(re.search(pattern, low) for pattern in _STOP_PATTERNS)


def extract_intent_deterministic(
    text: str,
    *,
    reason_code: str,
    active_language: Language | None = None,
    pending_action: str | None = None,
    today: date | None = None,
) -> ExtractedIntent:
    """Deterministic multilingual intent & entity extractor (no external API required)."""
    today = today or datetime.now(IST).date()
    lang = detect_language(text, fallback=active_language)
    low = text.lower().strip()
    tokens = set(re.findall(r"[\w\u0900-\u097F\u0B80-\u0BFF]+", low))

    # 1. STOP / opt-out (highest priority)
    if any(re.search(pat, low) for pat in _STOP_PATTERNS):
        return ExtractedIntent(
            intent=IntentType.OPT_OUT,
            language=lang,
            confidence=0.99,
            requires_confirmation=False,
            extractor_source="deterministic",
        )

    # 2. Abusive / discount-demand / off-topic
    if any(w in low for w in _ABUSIVE_WORDS):
        return ExtractedIntent(
            intent=IntentType.ABUSIVE_OR_OFF_TOPIC,
            language=lang,
            confidence=0.95,
            requires_confirmation=False,
            sub_signal="abusive",
            extractor_source="deterministic",
        )
    if any(w in low for w in _DISCOUNT_REFUND_WORDS):
        return ExtractedIntent(
            intent=IntentType.ABUSIVE_OR_OFF_TOPIC,
            language=lang,
            confidence=0.95,
            requires_confirmation=False,
            sub_signal="discount_or_refund_request",
            extractor_source="deterministic",
        )
    if any(w in low for w in _OFF_TOPIC_WORDS):
        return ExtractedIntent(
            intent=IntentType.ABUSIVE_OR_OFF_TOPIC,
            language=lang,
            confidence=0.90,
            requires_confirmation=False,
            sub_signal="off_topic",
            extractor_source="deterministic",
        )

    # 3. Human escalation / disputed order
    if any(w in low for w in _HUMAN_DISPUTE_WORDS):
        disputed = any(w in low for w in (
            "never ordered", "didn't order", "did not order", "not my order",
            "wrong order", "wrong item", "received the wrong", "dispute",
            "गलत ऑर्डर", "मैंने ऑर्डर नहीं किया", "நான் ஆர்டர் செய்யவில்லை",
        ))
        return ExtractedIntent(
            intent=IntentType.REQUEST_HUMAN,
            language=lang,
            confidence=0.92,
            requires_confirmation=False,
            sub_signal="disputed_order" if disputed else "human_requested",
            extractor_source="deterministic",
        )

    # 4. Confirmation / rejection phrases (e.g. "Yes", "Yes, I confirm.", "Confirm", "Okay", "ஆம்")
    if tokens and not (tokens & _REJECT_WORDS) and (tokens & _CONFIRM_WORDS):
        if tokens <= (_CONFIRM_WORDS | _CONFIRM_FILLERS):
            return ExtractedIntent(
                intent=IntentType.UNCLEAR,
                language=lang,
                confidence=0.95,
                requires_confirmation=False,
                sub_signal="confirmed_yes",
                extractor_source="deterministic",
            )
    if tokens and (tokens & _REJECT_WORDS) and tokens <= (_REJECT_WORDS | _CONFIRM_FILLERS):
        return ExtractedIntent(
            intent=IntentType.UNCLEAR,
            language=lang,
            confidence=0.9,
            requires_confirmation=False,
            sub_signal="rejected_no",
            extractor_source="deterministic",
        )

    # 5. Switch to prepaid
    if any(w in low for w in _PREPAID_WORDS):
        return ExtractedIntent(
            intent=IntentType.SWITCH_TO_PREPAID,
            language=lang,
            confidence=0.92,
            requires_confirmation=True,
            extractor_source="deterministic",
        )

    # 6. Refuse order / RTO
    if any(w in low for w in _REFUSE_WORDS):
        return ExtractedIntent(
            intent=IntentType.REFUSE_ORDER,
            language=lang,
            confidence=0.92,
            requires_confirmation=True,
            extractor_source="deterministic",
        )

    # 7. Re-attempt date / slot extraction (when not actively collecting an address)
    extracted_date = _extract_date(text, today)
    extracted_slot = _extract_slot(text)
    if (extracted_date or extracted_slot) and (
        reason_code != "ADDRESS_ISSUE" or pending_action == "address_and_reattempt"
    ) and pending_action != "address":
        missing = []
        if not extracted_date:
            missing.append("date")
        if not extracted_slot:
            missing.append("slot")
        return ExtractedIntent(
            intent=IntentType.SCHEDULE_REATTEMPT,
            language=lang,
            confidence=0.9,
            extracted_date=extracted_date,
            extracted_slot=extracted_slot,
            missing_fields=missing,
            requires_confirmation=True,
            extractor_source="deterministic",
        )

    # 8. Address / landmark / pincode extraction
    line1, landmark, pincode, invalid_pin = _extract_address_parts(text)
    address_correction_requested = bool(
        re.search(r"\baddress\b|पता|முகவரி", low)
        and any(word in low for word in _ADDRESS_CHANGE_WORDS)
    )
    if line1 or landmark or pincode or address_correction_requested or pending_action == "address":
        missing = []
        if not line1:
            missing.append("line1")
        if not landmark:
            missing.append("landmark")
        if not pincode or invalid_pin:
            missing.append("pincode")
        intent_type = (
            IntentType.ADD_LANDMARK
            if (landmark and not line1 and not pincode and pending_action != "address")
            else IntentType.CORRECT_ADDRESS
        )
        return ExtractedIntent(
            intent=intent_type,
            language=lang,
            confidence=0.9,
            address_fields=AddressFields(
                line1=line1,
                landmark=landmark,
                pincode=None if invalid_pin else pincode,
            ),
            pincode=pincode,
            landmark=landmark,
            missing_fields=missing,
            requires_confirmation=True,
            sub_signal="invalid_pincode" if invalid_pin else None,
            extractor_source="deterministic",
        )

    # 9. Re-attempt keywords without explicit date/slot yet
    if extracted_date or extracted_slot or any(w in low for w in ("reschedule", "reattempt", "re-attempt", "deliver", "delivery", "dubara", "दोबारा", "மறு")):
        missing = []
        if not extracted_date:
            missing.append("date")
        if not extracted_slot:
            missing.append("slot")
        return ExtractedIntent(
            intent=IntentType.SCHEDULE_REATTEMPT,
            language=lang,
            confidence=0.9,
            extracted_date=extracted_date,
            extracted_slot=extracted_slot,
            missing_fields=missing,
            requires_confirmation=True,
            extractor_source="deterministic",
        )

    return ExtractedIntent(
        intent=IntentType.UNCLEAR,
        language=lang,
        confidence=0.4,
        requires_confirmation=False,
        extractor_source="deterministic",
    )


def _build_safe_llm_context(
    reason_code: str,
    intent: ExtractedIntent,
) -> dict[str, str | bool | list[str] | None] | None:
    if reason_code not in _SAFE_LLM_REASON_CODES:
        return None
    if any(field not in _SAFE_LLM_MISSING_FIELDS for field in intent.missing_fields):
        return None
    if intent.extracted_slot not in {None, "morning", "afternoon", "evening"}:
        return None

    return {
        "reason_code": reason_code,
        "intent": intent.intent.value,
        "language": intent.language.value,
        "requires_confirmation": intent.requires_confirmation,
        "missing_fields": sorted(set(intent.missing_fields)),
        "date_present": intent.extracted_date is not None,
        "slot": intent.extracted_slot,
    }


def extract_intent(
    text: str,
    *,
    reason_code: str,
    active_language: Language | None = None,
    pending_action: str | None = None,
    today: date | None = None,
) -> ExtractedIntent:
    """Extract intent locally; an optional LLM sees only allowlisted structured fields."""
    deterministic = extract_intent_deterministic(
        text,
        reason_code=reason_code,
        active_language=active_language,
        pending_action=pending_action,
        today=today,
    )
    if pending_action in {"address", "address_and_reattempt"} or deterministic.intent in {
        IntentType.OPT_OUT,
        IntentType.CORRECT_ADDRESS,
        IntentType.ADD_LANDMARK,
        IntentType.UNCLEAR,
    }:
        return deterministic

    safe_context = _build_safe_llm_context(reason_code, deterministic)
    if safe_context is None:
        return deterministic

    api_key = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
    if not api_key:
        return deterministic

    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("LLM_MODEL", "gpt-4o-mini")
    try:
        resp = httpx.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": LLM_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": json.dumps(safe_context, separators=(",", ":"), sort_keys=True),
                    },
                ],
            },
            timeout=10.0,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        parsed = ExtractedIntent.model_validate(json.loads(content))
        if parsed.intent != deterministic.intent:
            return deterministic
        deterministic.extractor_source = "llm"
        return deterministic
    except Exception as exc:
        log.warning(
            "intent_extraction_failed error_type=%s; using deterministic fallback",
            type(exc).__name__,
        )
        return deterministic
