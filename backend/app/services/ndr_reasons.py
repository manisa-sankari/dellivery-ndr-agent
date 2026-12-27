"""Canonical NDR reason-code handling shared by intake and TMS context loading."""
from __future__ import annotations

SUPPORTED_REASON_CODES = frozenset({
    "CUSTOMER_NOT_REACHABLE",
    "ADDRESS_ISSUE",
    "FUTURE_DELIVERY_REQUESTED",
    "CUSTOMER_REFUSED",
    "COD_NOT_READY",
})

REASON_CODE_ALIASES = {
    "CUSTOMER_UNAVAILABLE": "CUSTOMER_NOT_REACHABLE",
}


def normalize_reason_code(value: str) -> str:
    normalized = value.strip().upper()
    return REASON_CODE_ALIASES.get(normalized, normalized)
