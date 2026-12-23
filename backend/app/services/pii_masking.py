"""PII masking utilities for external LLM calls and safe logging."""
from __future__ import annotations

import re

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PINCODE_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")


def mask_pii(
    text: str,
    *,
    customer_name: str | None = None,
    address_line1: str | None = None,
    awb: str | None = None,
    mask_pincodes: bool = False,
) -> str:
    """Mask phone numbers, emails, and known customer PII before external LLM calls."""
    masked = text
    if awb and awb.strip():
        masked = masked.replace(awb.strip(), "[AWB]")
    if customer_name and len(customer_name.strip()) >= 2:
        masked = re.sub(re.escape(customer_name.strip()), "[NAME]", masked, flags=re.IGNORECASE)
    if address_line1 and len(address_line1.strip()) >= 5:
        masked = re.sub(re.escape(address_line1.strip()), "[ADDRESS]", masked, flags=re.IGNORECASE)
    masked = _PHONE_RE.sub("[PHONE]", masked)
    masked = _EMAIL_RE.sub("[EMAIL]", masked)
    if mask_pincodes:
        masked = _PINCODE_RE.sub("[PINCODE]", masked)
    return masked


def safe_log_fields(**kwargs: object) -> dict[str, object]:
    """Strip known PII keys so structured logs never expose phone/address/name."""
    blocked = {"phone", "mobile", "address", "line1", "landmark", "customer_name", "name", "text"}
    return {k: v for k, v in kwargs.items() if k.lower() not in blocked}
