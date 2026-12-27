"""Best-effort PII masking utilities for safe logging and local display."""
from __future__ import annotations

import re

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PINCODE_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
_ADDRESS_SPAN_RE = re.compile(
    r"(?:[\w'-]+[\s,]+){0,3}\b(?:door|unit|building|bldg|flat|house|plot|sector|block|lane|street|road|"
    r"nagar|colony|apartments?|floor|gali|makan|phase|cross|main|layout|extension|"
    r"extn|village|district|locality|township|ward|avenue|highway|bypass)\b[^;\n]*?"
    r"(?=\s*(?:,?\s*(?:landmark|near|nearby|opp(?:osite)?|beside|behind|next\s+to|"
    r"adjacent\s+to|close\s+to|pincode|pin)\b|[.;\n]|$))",
    re.IGNORECASE,
)
_LANDMARK_SPAN_RE = re.compile(
    r"\b(?:landmark|near(?:by)?|opposite|opp|beside|behind|next\s+to|"
    r"adjacent\s+to|close\s+to)\b\s*[:\-]?\s*[^;\n]*?"
    r"(?=\s*(?:,?\s*(?:pincode|pin)\b|[,;\n]|$))",
    re.IGNORECASE,
)


def mask_pii(
    text: str,
    *,
    customer_name: str | None = None,
    address_line1: str | None = None,
    landmark: str | None = None,
    pincode: str | None = None,
    awb: str | None = None,
    mask_pincodes: bool = True,
    mask_spans: bool = True,
) -> str:
    """Mask known PII patterns; this is not the external LLM privacy boundary."""
    masked = text
    if address_line1 and address_line1.strip():
        masked = re.sub(re.escape(address_line1.strip()), "[ADDRESS]", masked, flags=re.IGNORECASE)
    if mask_spans:
        masked = _ADDRESS_SPAN_RE.sub("[ADDRESS]", masked)
        masked = _LANDMARK_SPAN_RE.sub("[LANDMARK]", masked)
    if landmark and landmark.strip():
        masked = re.sub(re.escape(landmark.strip()), "[LANDMARK]", masked, flags=re.IGNORECASE)
    masked = _PHONE_RE.sub("[PHONE]", masked)
    masked = _EMAIL_RE.sub("[EMAIL]", masked)
    if awb and awb.strip():
        masked = masked.replace(awb.strip(), "[AWB]")
    if customer_name and customer_name.strip():
        masked = re.sub(re.escape(customer_name.strip()), "[NAME]", masked, flags=re.IGNORECASE)
    if pincode and pincode.strip():
        masked = re.sub(re.escape(pincode.strip()), "[PINCODE]", masked)
    if mask_pincodes:
        masked = _PINCODE_RE.sub("[PINCODE]", masked)
    return masked


def safe_log_fields(**kwargs: object) -> dict[str, object]:
    """Strip known PII keys so structured logs never expose phone/address/name."""
    blocked = {"phone", "mobile", "address", "line1", "landmark", "customer_name", "name", "text"}
    return {k: v for k, v in kwargs.items() if k.lower() not in blocked}
