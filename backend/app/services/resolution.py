"""TMS resolution & validation service (bridges ConversationEngine -> TMSClient/WriteStore)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.integrations.tms_client import IST, SLOTS, TMSClient, TMSError, UncertainWriteError, _pincode
from app.models.conversation import ConversationRecord, Language


@dataclass(frozen=True)
class NDRContext:
    awb: str
    ndr_id: str | None
    reason_code: str
    brand: str | None
    city: str | None
    payment_mode: str
    cod_amount: int | None
    preferred_language: Language | None
    customer_name: str | None
    existing_address_line1: str | None


@dataclass(frozen=True)
class WritebackResult:
    status: str  # "succeeded" | "already_applied" | "uncertain" | "failed"
    error: str | None = None
    response: dict[str, Any] | None = None


def _parse_language(value: Any) -> Language | None:
    if not value or not isinstance(value, str):
        return None
    norm = value.strip().lower()
    for lang in Language:
        if lang.value == norm:
            return lang
    return None


def _extract_ndr_item(ndr_resp: dict[str, Any], awb: str) -> dict[str, Any]:
    if "awb" in ndr_resp or "reason_code" in ndr_resp:
        return ndr_resp
    for val in ndr_resp.values():
        if isinstance(val, list) and val:
            for item in val:
                if isinstance(item, dict) and item.get("awb") == awb:
                    return item
            if isinstance(val[0], dict):
                return val[0]
        if isinstance(val, dict) and ("reason_code" in val or "awb" in val):
            return val
    return {}


def fetch_ndr_context(client: TMSClient, awb: str) -> NDRContext:
    """Fetch NDR and shipment details from TMS without fabricating missing fields."""
    ndr_data: dict[str, Any] = {}
    shipment_data: dict[str, Any] = {}
    try:
        ndr_data = client.get_ndr(awb)
    except TMSError:
        ndr_data = {}
    try:
        shipment_data = client.get_shipment(awb)
    except TMSError:
        shipment_data = {}

    if not ndr_data and not shipment_data:
        raise TMSError(f"unable to fetch NDR or shipment for AWB")

    ndr_item = _extract_ndr_item(ndr_data, awb)
    if not ndr_item and not shipment_data:
        raise TMSError("NDR or shipment not found for AWB", status=404)
    merged: dict[str, Any] = {**shipment_data, **ndr_item}
    customer = merged.get("customer") if isinstance(merged.get("customer"), dict) else {}
    address = merged.get("address") if isinstance(merged.get("address"), dict) else {}

    return NDRContext(
        awb=awb,
        ndr_id=merged.get("ndr_id"),
        reason_code=str(merged.get("reason_code") or "CUSTOMER_NOT_REACHABLE"),
        brand=merged.get("brand"),
        city=address.get("city") or merged.get("city"),
        payment_mode=str(merged.get("payment_mode") or "COD"),
        cod_amount=merged.get("cod_amount"),
        preferred_language=_parse_language(customer.get("preferred_language") or merged.get("preferred_language")),
        customer_name=customer.get("name"),
        existing_address_line1=address.get("line1"),
    )


def validate_reattempt_date(day: date, today: date | None = None) -> tuple[bool, str | None]:
    today = today or datetime.now(IST).date()
    delta = (day - today).days
    if delta < 0 or delta > 3:
        return False, "date_out_of_range"
    if day.weekday() == 6:
        return False, "sunday_not_allowed"
    return True, None


def validate_and_check_pincode(client: TMSClient, pincode: str) -> tuple[bool | None, str | None]:
    try:
        clean = _pincode(pincode)
    except ValueError:
        return False, "invalid_format"
    resp = client.check_pincode(clean)
    # Only explicit, recognized TMS results count as serviceability decisions.
    for key in ("serviceable", "is_serviceable", "available"):
        if isinstance(resp.get(key), bool):
            return (resp[key], None if resp[key] else "unserviceable")
    if "status" in resp and isinstance(resp["status"], str):
        status = resp["status"].lower()
        if status in {"ok", "serviceable", "active", "available"}:
            return True, None
        if status in {"unserviceable", "unavailable", "inactive", "not_serviceable"}:
            return False, "unserviceable"
    return None, "serviceability_unknown"


def execute_writeback(client: TMSClient, record: ConversationRecord, action: str) -> WritebackResult:
    """Execute an allowed TMS write action using persistent intent_id & WriteStore."""
    intent_id = f"{record.conversation_id}:{action}"
    data = record.collected_data
    try:
        if action == "reattempt":
            day = date.fromisoformat(data["date"])
            slot = data["slot"]
            if slot not in SLOTS:
                return WritebackResult(status="failed", error="invalid_slot")
            res = client.schedule_reattempt(
                record.awb,
                day,
                slot,
                note="Customer confirmed via NDR chat",
                intent_id=intent_id,
            )
        elif action == "address":
            city = data.get("city") or record.city
            if not city:
                return WritebackResult(status="failed", error="missing_city")
            res = client.update_address(
                record.awb,
                data["line1"],
                data.get("landmark", ""),
                city,
                data["pincode"],
                intent_id=intent_id,
            )
        elif action == "payment-mode":
            res = client.set_prepaid(record.awb, intent_id=intent_id)
        elif action == "rto":
            reason = data.get("reason") or "Customer confirmed refusal"
            res = client.confirm_rto(record.awb, reason, intent_id=intent_id)
        elif action == "opt-out":
            res = client.opt_out(record.awb, intent_id=intent_id)
        else:
            return WritebackResult(status="failed", error=f"unsupported_action:{action}")

        if res.get("already_applied"):
            return WritebackResult(status="already_applied", response=res)
        return WritebackResult(status="succeeded", response=res)
    except UncertainWriteError as exc:
        return WritebackResult(status="uncertain", error=type(exc).__name__)
    except (TMSError, ValueError) as exc:
        return WritebackResult(status="failed", error=type(exc).__name__)
