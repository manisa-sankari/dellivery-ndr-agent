"""TMS resolution & validation service (bridges ConversationEngine -> TMSClient/WriteStore)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.integrations.tms_client import (
    IST,
    SLOTS,
    MalformedResponseError,
    NotFoundError,
    TMSClient,
    TMSError,
    UncertainWriteError,
    _pincode,
)
from app.models.conversation import ConversationRecord, Language
from app.services.ndr_reasons import SUPPORTED_REASON_CODES, normalize_reason_code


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
    simulated: bool = False


def _parse_language(value: Any) -> Language | None:
    if not value or not isinstance(value, str):
        return None
    norm = value.strip().lower()
    for lang in Language:
        if lang.value == norm:
            return lang
    return None


def _extract_ndr_item(ndr_resp: dict[str, Any], awb: str) -> dict[str, Any]:
    if not isinstance(ndr_resp, dict):
        raise MalformedResponseError("NDR response must be an object")
    if not ndr_resp:
        raise NotFoundError("NDR")

    candidates: list[dict[str, Any]] = []
    for value in ndr_resp.values():
        if isinstance(value, list):
            if not value:
                continue
            if any(not isinstance(item, dict) for item in value):
                raise MalformedResponseError("NDR items must be objects")
            candidates.extend(value)
        elif isinstance(value, dict) and ("reason_code" in value or "awb" in value):
            candidates.append(value)

    if "reason_code" in ndr_resp or "awb" in ndr_resp:
        candidates.insert(0, ndr_resp)
    if not candidates:
        raise NotFoundError("NDR")

    matching = [item for item in candidates if item.get("awb") == awb]
    item = matching[0] if matching else candidates[0] if len(candidates) == 1 and not candidates[0].get("awb") else None
    if item is None:
        raise NotFoundError("NDR")
    if item.get("awb") not in (None, awb):
        raise MalformedResponseError("NDR response AWB does not match request")
    return item


def fetch_ndr_context(client: TMSClient, awb: str) -> NDRContext:
    """Fetch required NDR and shipment details; propagate failures without defaults."""
    ndr_data = client.get_ndr(awb)
    ndr_item = _extract_ndr_item(ndr_data, awb)
    shipment_data = client.get_shipment(awb)
    if not isinstance(shipment_data, dict):
        raise MalformedResponseError("shipment response must be an object")
    if not shipment_data:
        raise NotFoundError("shipment")
    if shipment_data.get("awb") not in (None, awb):
        raise MalformedResponseError("shipment response AWB does not match request")

    merged: dict[str, Any] = {**shipment_data, **ndr_item}
    customer = merged.get("customer", {})
    address = merged.get("address", {})
    if not isinstance(customer, dict) or not isinstance(address, dict):
        raise MalformedResponseError("customer and address fields must be objects")

    reason_code = merged.get("reason_code")
    payment_mode = merged.get("payment_mode")
    if not isinstance(reason_code, str) or not reason_code.strip():
        raise MalformedResponseError("NDR reason_code is missing")
    if not isinstance(payment_mode, str) or not payment_mode.strip():
        raise MalformedResponseError("shipment payment_mode is missing")

    brand = merged.get("brand")
    city = address.get("city") or merged.get("city")
    customer_name = customer.get("name")
    address_line1 = address.get("line1")
    ndr_id = merged.get("ndr_id")
    cod_amount = merged.get("cod_amount")
    for value, name in (
        (brand, "brand"),
        (city, "city"),
        (customer_name, "customer.name"),
        (address_line1, "address.line1"),
        (ndr_id, "ndr_id"),
    ):
        if value is not None and not isinstance(value, str):
            raise MalformedResponseError(f"{name} must be a string")
    if cod_amount is not None and (isinstance(cod_amount, bool) or not isinstance(cod_amount, int)):
        raise MalformedResponseError("cod_amount must be an integer")

    normalized_reason_code = normalize_reason_code(reason_code)
    if normalized_reason_code not in SUPPORTED_REASON_CODES:
        raise MalformedResponseError("NDR reason_code is unsupported")

    return NDRContext(
        awb=awb,
        ndr_id=ndr_id,
        reason_code=normalized_reason_code,
        brand=brand,
        city=city,
        payment_mode=payment_mode.strip(),
        cod_amount=cod_amount,
        preferred_language=_parse_language(customer.get("preferred_language") or merged.get("preferred_language")),
        customer_name=customer_name,
        existing_address_line1=address_line1,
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


def execute_writeback(
    client: TMSClient,
    record: ConversationRecord,
    action: str,
    *,
    today: date | None = None,
) -> WritebackResult:
    """Execute an allowed TMS write action using persistent intent_id & WriteStore."""
    intent_id = f"{record.conversation_id}:{action}"
    simulated = bool(getattr(client, "is_simulated", False))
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
                today=today,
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
            return WritebackResult(status="already_applied", response=res, simulated=simulated)
        if simulated and res.get("simulated") is not True:
            return WritebackResult(
                status="failed",
                error="mock_response_not_confirmed",
                response=res,
                simulated=True,
            )
        return WritebackResult(status="succeeded", response=res, simulated=simulated)
    except UncertainWriteError as exc:
        return WritebackResult(status="uncertain", error=type(exc).__name__, simulated=simulated)
    except (TMSError, ValueError) as exc:
        return WritebackResult(status="failed", error=type(exc).__name__, simulated=simulated)
