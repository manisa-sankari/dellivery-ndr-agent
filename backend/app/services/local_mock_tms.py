"""In-memory mock TMS for interactive local demonstrations; never opens a socket."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from app.integrations.tms_client import TMSClient, TMSError, TransientError, UncertainWriteError
from app.integrations.write_store import WriteStore
from app.services.credentials import CredentialError

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_FIXTURE_PATH = ROOT / "data" / "ndr_events.jsonl"
DEFAULT_DEMO_FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "demo_ndr_events.jsonl"
LOCAL_MOCK_CREDENTIAL = "local-demo-mock"


class LocalMockCredentialProvider:
    """Reject caller credentials and issue only an inert local-demo marker."""

    def __init__(self, tenant_id: str) -> None:
        self.tenant_id = tenant_id

    @property
    def tenant_ids(self) -> tuple[str, ...]:
        return (self.tenant_id,)

    def register(self, tenant_id: str, supplied_key: str | None) -> str:
        if tenant_id != self.tenant_id:
            raise CredentialError("local mock credentials are restricted to the demo tenant")
        if supplied_key is not None and supplied_key != LOCAL_MOCK_CREDENTIAL:
            raise CredentialError("client-supplied TMS credentials are not accepted in local-demo mode")
        return LOCAL_MOCK_CREDENTIAL

    def resolve(self, tenant_id: str, credential_ref: str) -> str:
        if tenant_id != self.tenant_id or not credential_ref:
            raise CredentialError("local mock credential is unavailable")
        return LOCAL_MOCK_CREDENTIAL


class LocalMockTMSAdapter(TMSClient):
    """Dataset-backed TMS behavior with in-memory writes and injectable outcomes."""

    is_simulated = True
    _WRITE_ACTIONS = frozenset({
        "address",
        "reattempt",
        "rto",
        "opt-out",
        "payment-mode",
    })
    _READ_ACTIONS = frozenset({
        "get_ndr",
        "get_shipment",
        "check_pincode",
    })
    _SUPPORTED_ACTIONS = _WRITE_ACTIONS | _READ_ACTIONS

    def __init__(
        self,
        records: tuple[dict[str, Any], ...] | list[dict[str, Any]],
        *,
        write_store: WriteStore | None = None,
        allow_empty: bool = False,
    ) -> None:
        self.write_store = write_store
        self._lock = threading.RLock()
        self._records: dict[str, dict[str, Any]] = {}
        self._shipments: dict[str, dict[str, Any]] = {}
        self._operations: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {}
        self._operation_log: list[dict[str, Any]] = []
        self._failures: dict[str, tuple[str, bool]] = {}
        self._serviceability: dict[str, bool] = {}
        for record in records:
            awb = record.get("awb")
            if not isinstance(awb, str) or not awb.strip():
                continue
            if awb in self._records:
                raise ValueError(f"duplicate AWB in local mock TMS fixture: {awb}")
            self._records[awb] = copy.deepcopy(record)
            self._shipments[awb] = {
                "awb": awb,
                "payment_mode": record.get("payment_mode"),
                "cod_amount": record.get("cod_amount"),
                "brand": record.get("brand"),
                "customer": copy.deepcopy(record.get("customer", {})),
                "address": copy.deepcopy(record.get("address", {})),
            }
        if not self._records and not allow_empty:
            raise ValueError("local mock TMS requires at least one fixture record with an AWB")

    @classmethod
    def empty(cls, *, write_store: WriteStore | None = None) -> LocalMockTMSAdapter:
        """Return an empty mock TMS adapter when no fixture dataset is present."""
        return cls((), write_store=write_store, allow_empty=True)

    @classmethod
    def from_jsonl(cls, path: str | Path = DEFAULT_FIXTURE_PATH) -> LocalMockTMSAdapter:
        records = []
        source = Path(path)
        with source.open("r", encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, start=1):
                if not line.strip():
                    continue
                try:
                    value = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"invalid local mock TMS fixture at line {line_number}") from exc
                if not isinstance(value, dict):
                    raise ValueError(f"local mock TMS fixture line {line_number} is not an object")
                records.append(value)
        return cls(records)

    @property
    def operation_log(self) -> tuple[dict[str, Any], ...]:
        with self._lock:
            return tuple(copy.deepcopy(self._operation_log))

    def fail_next(self, action: str, *, outcome: str = "failed", apply: bool = False) -> None:
        if action not in self._SUPPORTED_ACTIONS:
            raise ValueError("unsupported local mock TMS action")
        if outcome not in {"failed", "uncertain"}:
            raise ValueError("outcome must be failed or uncertain")
        if apply and outcome != "uncertain":
            raise ValueError("apply is only valid for an uncertain outcome")
        with self._lock:
            self._failures[action] = (outcome, apply)

    def set_pincode_serviceability(self, pincode: str, serviceable: bool) -> None:
        if not re.fullmatch(r"[1-9]\d{5}", pincode):
            raise ValueError("pincode must be a valid six-digit Indian pincode")
        if not isinstance(serviceable, bool):
            raise ValueError("serviceability must be boolean")
        with self._lock:
            self._serviceability[pincode] = serviceable

    def __enter__(self) -> LocalMockTMSAdapter:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        return None

    def _consume_failure(self, action: str) -> tuple[str, bool] | None:
        return self._failures.pop(action, None)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        key: str | None = None,
        on_retry: Any = None,
    ) -> dict[str, Any]:
        del on_retry
        params = params or {}
        body = body or {}
        if method == "GET" and path == "/v1/ndr":
            if "awb" not in params and ("page" in params or "per_page" in params):
                status = str(params.get("status", "open"))
                page = int(params.get("page", 1))
                per_page = int(params.get("per_page", 50))
                with self._lock:
                    if status != "open":
                        return {"data": [], "page": page, "per_page": per_page, "total": 0, "next_page": None}
                    all_records = list(self._records.values())
                    start = (page - 1) * per_page
                    end = start + per_page
                    items = copy.deepcopy(all_records[start:end])
                    return {
                        "data": items,
                        "page": page,
                        "per_page": per_page,
                        "total": len(all_records),
                        "next_page": page + 1 if end < len(all_records) else None,
                    }
            awb = params.get("awb")
            if not isinstance(awb, str):
                raise TMSError("local mock TMS requires an AWB lookup", 400)
            with self._lock:
                failure = self._consume_failure("get_ndr")
                if failure:
                    raise TransientError("simulated local mock NDR read failure", 503)
                record = self._records.get(awb)
                if record is None:
                    raise TMSError("shipment is not in the local mock fixture", 404)
                return copy.deepcopy(record)

        if method == "GET" and path.startswith("/v1/shipments/"):
            awb = unquote(path.rsplit("/", 1)[-1])
            with self._lock:
                failure = self._consume_failure("get_shipment")
                if failure:
                    raise TransientError("simulated local mock shipment read failure", 503)
                shipment = self._shipments.get(awb)
                if shipment is None:
                    raise TMSError("shipment is not in the local mock fixture", 404)
                return copy.deepcopy(shipment)

        if method == "GET" and path.startswith("/v1/pincodes/"):
            pincode = path.rsplit("/", 1)[-1]
            with self._lock:
                failure = self._consume_failure("check_pincode")
                if failure:
                    raise TransientError("simulated local mock pincode lookup failure", 503)
                serviceable = self._serviceability.get(pincode, True)
                return {"serviceable": serviceable, "simulated": True}

        if method == "POST" and path.startswith("/v1/shipments/"):
            parts = path.split("/")
            if len(parts) != 5:
                raise TMSError("unsupported local mock TMS route", 404)
            awb = unquote(parts[3])
            action = parts[4]
            if action not in self._WRITE_ACTIONS:
                raise TMSError("unsupported local mock TMS operation", 404)
            with self._lock:
                prior = self._operations.get(key or "")
                if prior is not None:
                    if prior[0] != action or prior[1] != body:
                        raise TMSError("local mock idempotency key payload conflict", 409)
                    return {**prior[2], "already_applied": True}

                failure = self._consume_failure(action)
                if failure and failure[0] == "failed":
                    self._operation_log.append({
                        "awb": awb,
                        "action": action,
                        "status": "failed",
                        "simulated": True,
                    })
                    raise TMSError("simulated local mock TMS rejection", 422)

                should_apply = failure is None or failure[1]
                result = {
                    "ok": should_apply,
                    "simulated": True,
                    "action": action,
                    "operation_id": hashlib.sha256((key or "").encode()).hexdigest()[:16],
                }
                if should_apply:
                    self._apply_operation(awb, action, body)
                    self._operations[key or ""] = (action, copy.deepcopy(body), result)
                status = "uncertain" if failure else "succeeded"
                self._operation_log.append({
                    "awb": awb,
                    "action": action,
                    "status": status,
                    "simulated": True,
                })
                if failure and failure[0] == "uncertain":
                    raise UncertainWriteError(
                        "simulated local mock TMS response was lost",
                        key or "",
                    )
                return result

        raise TMSError("network access is disabled for the local mock TMS adapter", 403)

    def _apply_operation(self, awb: str, action: str, body: dict[str, Any]) -> None:
        shipment = self._shipments.get(awb)
        if shipment is None:
            raise TMSError("shipment is not in the local mock fixture", 404)
        if action == "address":
            shipment["address"] = {
                "line1": body["line1"],
                "landmark": body.get("landmark", ""),
                "city": body["city"],
                "pincode": body["pincode"],
            }
            self._records[awb]["address"] = copy.deepcopy(shipment["address"])
        elif action == "reattempt":
            shipment["reattempt"] = {
                "date": body["date"],
                "slot": body["slot"],
                "note": body.get("note", ""),
            }
        elif action == "payment-mode":
            shipment["payment_mode"] = "prepaid"
        elif action == "rto":
            shipment["rto_reason"] = body.get("reason")
        elif action == "opt-out":
            shipment["opted_out"] = True
