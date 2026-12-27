"""Dellivery TMS client.

The published docs give endpoints and request bodies but NOT response schemas.
Every response-shape assumption is marked ASSUMPTION; verify with scripts/probe_tms.py.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import random
import re
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterator
from urllib.parse import quote

import httpx

from app.integrations.write_store import WriteStore

log = logging.getLogger("tms")
# httpx logs full URLs, which contain AWBs and pincodes.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)
DEFAULT_BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"
IST = timezone(timedelta(hours=5, minutes=30))
SLOTS = {"morning", "afternoon", "evening"}
NDR_STATUSES = {"open", "closed"}
MAX_REQUESTS_PER_MINUTE = 30
SAFE_REQUESTS_PER_MINUTE = 28
DEFAULT_MAX_RETRIES = 3
MAX_CONFIGURED_RETRIES = 10
DEFAULT_MAX_RETRY_AFTER = 120.0
MAX_CONFIGURED_RETRY_AFTER = 600.0


class TMSError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class AuthError(TMSError):
    """The TMS rejected the configured credentials."""


class PermissionDeniedError(TMSError):
    """The configured TMS credentials lack permission for the operation."""


class NotFoundError(TMSError):
    def __init__(self, resource: str, status: int = 404):
        super().__init__(f"{resource} not found", status)
        self.resource = resource


class RateLimitError(TMSError):
    """The TMS rate limit was reached."""


class TransientError(TMSError):
    """A read failed due to a retryable transport or upstream server error."""


class MalformedResponseError(TMSError):
    """The TMS response did not match the supported response shape."""


class UncertainWriteError(TMSError):
    """A write may have been applied. Reconcile; do not submit it blindly again."""

    def __init__(self, message: str, key: str, status: int | None = None):
        super().__init__(message, status)
        self.key = key


class RateLimiter:
    """Sliding-window limiter. Every request attempt, including retries, takes a slot."""

    def __init__(self, limit=SAFE_REQUESTS_PER_MINUTE, window=60.0,
                 clock=time.monotonic, sleep=time.sleep):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_REQUESTS_PER_MINUTE:
            raise ValueError(f"limit must be an integer from 1 to {MAX_REQUESTS_PER_MINUTE}")
        if isinstance(window, bool) or not isinstance(window, (int, float)) or not math.isfinite(window) or window <= 0:
            raise ValueError("window must be a positive finite number")
        self.limit, self.window, self.clock, self.sleep = limit, window, clock, sleep
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            wait = 0.0
            with self._lock:
                now = self.clock()
                while self._calls and now - self._calls[0] >= self.window:
                    self._calls.popleft()
                if len(self._calls) < self.limit:
                    self._calls.append(now)
                    return
                wait = max(0.0, self.window - (now - self._calls[0]))
            # Sleep outside the lock so concurrent callers are not serialized on I/O waits.
            self.sleep(wait)


_PROCESS_RATE_LIMITER = RateLimiter()


def _configured_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _configured_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        result = float(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _normalize_for_key(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return {str(k).strip(): _normalize_for_key(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_for_key(v) for v in value]
    return value


def _require_non_empty(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _require_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def idempotency_key(awb: str, operation: str, body: dict, intent_id: str) -> str:
    """Same intent gives the same key, across restarts.

    intent_id identifies the business decision (e.g. NDR event id or chat turn id),
    so a genuine later repeat of the same body is not swallowed as a duplicate.
    """
    payload = [
        _normalize_for_key(awb),
        _normalize_for_key(operation),
        _normalize_for_key(body),
        _normalize_for_key(intent_id),
    ]
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else None
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _not_found_resource(method: str, path: str, params: dict | None) -> str:
    if method == "GET" and path == "/v1/ndr" and params and params.get("awb"):
        return "NDR"
    if method == "GET" and path.startswith("/v1/shipments/"):
        return "shipment"
    if method == "GET" and path.startswith("/v1/pincodes/"):
        return "pincode"
    return "TMS resource"


class TMSClient:
    def __init__(self, api_key: str | None = None, base_url: str | None = None, *,
                 timeout=10.0, max_retries: int | None = None,
                 max_retry_after: float | None = None,
                 backoff_jitter: float | None = None,
                 rng: Callable[[float, float], float] = random.uniform,
                 limiter: RateLimiter | None = None, sleep=time.sleep,
                 transport: httpx.BaseTransport | None = None,
                 write_store: WriteStore | None = None):
        api_key = api_key or os.getenv("TMS_API_KEY")
        if not api_key:
            raise AuthError("TMS_API_KEY is not set")
        retries = _configured_int("TMS_MAX_RETRIES", DEFAULT_MAX_RETRIES) if max_retries is None else max_retries
        retry_after_cap = (
            _configured_float("TMS_MAX_RETRY_AFTER_SECONDS", DEFAULT_MAX_RETRY_AFTER)
            if max_retry_after is None
            else max_retry_after
        )
        jitter = _configured_float("TMS_BACKOFF_JITTER", 0.2) if backoff_jitter is None else backoff_jitter
        if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= MAX_CONFIGURED_RETRIES:
            raise ValueError(f"max_retries must be an integer from 0 to {MAX_CONFIGURED_RETRIES}")
        if (
            isinstance(retry_after_cap, bool)
            or not isinstance(retry_after_cap, (int, float))
            or not math.isfinite(retry_after_cap)
            or not 0 <= retry_after_cap <= MAX_CONFIGURED_RETRY_AFTER
        ):
            raise ValueError(f"max_retry_after must be between 0 and {MAX_CONFIGURED_RETRY_AFTER}")
        if (
            isinstance(jitter, bool)
            or not isinstance(jitter, (int, float))
            or not math.isfinite(jitter)
            or not 0 <= jitter <= 1
        ):
            raise ValueError("backoff_jitter must be between 0 and 1")
        self.max_retries = retries
        self.max_retry_after = retry_after_cap
        self.backoff_jitter = jitter
        self._rng = rng
        self.sleep = sleep
        self.limiter = limiter if limiter is not None else _PROCESS_RATE_LIMITER
        self.write_store = write_store
        self._http = httpx.Client(
            base_url=base_url or os.getenv("TMS_BASE_URL") or DEFAULT_BASE_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout, transport=transport)

    def close(self) -> None:
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _request(self, method: str, path: str, *, params=None, body=None,
                 key: str | None = None,
                 on_retry: Callable[[str], None] | None = None) -> Any:
        headers = {"Idempotency-Key": key} if key else {}
        is_read = method == "GET"
        route = re.sub(r"(/(shipments|pincodes)/)[^/]+", r"\1{id}", path)
        error: TMSError | None = None
        for attempt in range(self.max_retries + 1):
            self.limiter.acquire()
            delay, status = None, None
            try:
                response = self._http.request(method, path, params=params,
                                              json=body, headers=headers)
                status = response.status_code
            except httpx.TransportError as exc:
                if not is_read:
                    raise UncertainWriteError("write outcome unknown after transport failure", key or "") from exc
                error = TransientError(type(exc).__name__)
                retryable = True
            else:
                log.info("tms method=%s route=%s status=%s attempt=%s",
                         method, route, status, attempt + 1)
                if 200 <= status < 300:
                    if status == 204:
                        return {}
                    try:
                        data = response.json()
                        if not isinstance(data, dict):  # ASSUMPTION: JSON objects
                            raise ValueError
                        return data
                    except ValueError:
                        if key:
                            raise UncertainWriteError("unreadable success response", key)
                        raise MalformedResponseError("expected a JSON object", status)
                if status == 429:
                    error = RateLimitError("rate limited", status)
                    delay = _retry_after(response.headers.get("Retry-After"))
                    retryable = is_read or key is not None
                elif status >= 500:
                    error = TransientError("server error", status)
                    if not is_read:
                        raise UncertainWriteError("write outcome unknown after server error", key or "", status)
                    delay = _retry_after(response.headers.get("Retry-After"))
                    retryable = True
                else:
                    if status == 401:
                        raise AuthError("TMS credentials rejected", status)
                    if status == 403:
                        raise PermissionDeniedError("TMS permission denied", status)
                    if status == 404:
                        resource = _not_found_resource(method, path, params)
                        raise NotFoundError(resource, status)
                    # Response bodies are not included: they may carry PII.
                    raise TMSError(f"HTTP {status}", status)

            too_long = delay is not None and delay > self.max_retry_after
            if not retryable or attempt == self.max_retries or too_long:
                break
            if on_retry is not None:
                on_retry(type(error).__name__)
            if delay is not None:
                wait = delay
            else:
                base = min(2.0 ** attempt, 30.0)
                jitter_cap = base * self.backoff_jitter
                jitter = self._rng(0.0, jitter_cap) if jitter_cap > 0 else 0.0
                jitter = min(max(jitter, 0.0), jitter_cap)
                wait = min(base + jitter, 60.0)
            log.warning("tms retry route=%s status=%s wait=%.1f", route, status, wait)
            self.sleep(wait)
        if error is None:
            raise RuntimeError("TMS request ended without a response or transport error")
        raise error

    # Reads
    def list_ndr(self, status="open", page=1, per_page=50) -> dict:
        if status not in NDR_STATUSES:
            raise ValueError("status must be 'open' or 'closed'")
        page = _require_positive_int(page, "page")
        per_page = _require_positive_int(per_page, "per_page")
        return self._request("GET", "/v1/ndr",
                             params={"status": status, "page": page, "per_page": per_page})

    def get_ndr(self, awb: str) -> dict:
        awb = _require_non_empty(awb, "awb")
        return self._request("GET", "/v1/ndr", params={"awb": awb})

    def iter_ndr(self, status="open", per_page=50, max_pages=1000,
                 items_field: str | None = None) -> Iterator[dict]:
        if status not in NDR_STATUSES:
            raise ValueError("status must be 'open' or 'closed'")
        per_page = _require_positive_int(per_page, "per_page")
        max_pages = _require_positive_int(max_pages, "max_pages")
        if items_field is not None:
            items_field = _require_non_empty(items_field, "items_field")

        page, seen_pages, seen_items, page_fingerprints = 1, set(), set(), set()
        while page is not None:
            if page in seen_pages or len(seen_pages) >= max_pages:
                raise MalformedResponseError("pagination loop or page cap reached")
            seen_pages.add(page)
            data = self.list_ndr(status, page, per_page)
            if "next_page" not in data:
                raise MalformedResponseError("next_page missing")
            next_page = data["next_page"]
            if next_page is not None and (
                isinstance(next_page, bool) or not isinstance(next_page, int) or next_page < 1
            ):
                raise MalformedResponseError("next_page is not a positive integer")
            # ASSUMPTION: items are in the only list-valued field (name undocumented).
            lists = [k for k, v in data.items() if isinstance(v, list)]
            field = items_field or (lists[0] if len(lists) == 1 else None)
            if field is None or not isinstance(data.get(field), list):
                raise MalformedResponseError("cannot identify the items list")
            items = data[field]
            if items:
                try:
                    fingerprint = json.dumps(items, sort_keys=True, ensure_ascii=False)
                except (TypeError, ValueError) as exc:
                    raise MalformedResponseError("items are not valid JSON values") from exc
                if fingerprint in page_fingerprints:
                    raise MalformedResponseError("repeated page contents")
                page_fingerprints.add(fingerprint)
            for item in items:
                if not isinstance(item, dict):
                    raise MalformedResponseError("NDR item must be an object")
                identity = next(
                    (f"{key}:{item[key]}" for key in ("ndr_id", "id", "awb")
                     if item.get(key) not in (None, "")),
                    json.dumps(item, sort_keys=True, ensure_ascii=False),
                )
                if identity not in seen_items:
                    seen_items.add(identity)
                    yield item
            page = next_page

    def get_shipment(self, awb: str) -> dict:
        awb = _require_non_empty(awb, "awb")
        return self._request("GET", f"/v1/shipments/{quote(awb, safe='')}")

    def check_pincode(self, pincode: str) -> dict:
        return self._request("GET", f"/v1/pincodes/{_pincode(pincode)}")

    # Writes
    def _verify_by_read(self, awb: str, applied: Callable[[dict], bool] | None) -> dict | None:
        if not applied:
            return None
        try:
            shipment = self.get_shipment(awb)
            if applied(shipment):
                return {"verified_by_read": True, "shipment": shipment}
        except Exception:
            pass
        return None

    def _write(self, awb: str, operation: str, body: dict, intent_id: str,
               applied: Callable[[dict], bool] | None) -> dict:
        awb = _require_non_empty(awb, "awb")
        intent_id = _require_non_empty(intent_id, "intent_id")
        normalized_body = _normalize_for_key(body)
        key = idempotency_key(awb, operation, normalized_body, intent_id)

        if self.write_store is not None:
            record = self.write_store.record_pending(intent_id, awb, operation, key)
            key = record.idempotency_key
            if record.write_status == "succeeded":
                return {"already_applied": True, "idempotency_key": key}
            if record.write_status == "uncertain" or (
                record.write_status == "pending" and not record.created_now
            ):
                verified = self._verify_by_read(awb, applied)
                if verified is not None:
                    self.write_store.mark_succeeded(key)
                    return verified
                if record.write_status == "pending":
                    self.write_store.mark_uncertain(key, "pending_write_recovered_after_restart")
                raise UncertainWriteError("prior write outcome uncertain", key)

        on_retry: Callable[[str], None] | None = None
        if self.write_store is not None:
            write_store = self.write_store

            def mark_retrying(err_name: str) -> None:
                write_store.mark_retrying(key, err_name)

            on_retry = mark_retrying

        try:
            result = self._request(
                "POST",
                f"/v1/shipments/{quote(awb, safe='')}/{operation}",
                body=normalized_body,
                key=key,
                on_retry=on_retry,
            )
            if self.write_store is not None:
                self.write_store.mark_succeeded(key)
            return result
        except UncertainWriteError as exc:
            # `applied` inspects GET shipment. Only a positive match counts;
            # any callback or read error must preserve UncertainWriteError.
            verified = self._verify_by_read(awb, applied)
            if verified is not None:
                if self.write_store is not None:
                    self.write_store.mark_succeeded(key)
                return verified
            if self.write_store is not None:
                self.write_store.mark_uncertain(key, type(exc).__name__)
            raise
        except TMSError as exc:
            if self.write_store is not None:
                self.write_store.mark_failed(key, f"{type(exc).__name__}:{exc.status}")
            raise

    def schedule_reattempt(self, awb, day: date, slot: str, note="", *, intent_id,
                           applied=None, today: date | None = None):
        if isinstance(day, datetime) or not isinstance(day, date):
            raise ValueError("day must be a date")
        today = today or datetime.now(IST).date()
        if slot not in SLOTS:
            raise ValueError("invalid slot")
        if not 0 <= (day - today).days <= 3 or day.weekday() == 6:
            raise ValueError("date must be today to +3 days (IST), not Sunday")
        clean_note = "" if note is None else str(note).strip()
        return self._write(awb, "reattempt",
                           {"date": day.isoformat(), "slot": slot, "note": clean_note},
                           intent_id, applied)

    def update_address(self, awb, line1, landmark, city, pincode, *, intent_id, applied=None):
        line1 = _require_non_empty(line1, "line1")
        city = _require_non_empty(city, "city")
        clean_landmark = "" if landmark is None else str(landmark).strip()
        body = {"line1": line1, "landmark": clean_landmark, "city": city,
                "pincode": _pincode(pincode)}
        return self._write(awb, "address", body, intent_id, applied)

    def set_prepaid(self, awb, *, intent_id, applied=None):
        return self._write(awb, "payment-mode", {"mode": "prepaid"}, intent_id, applied)

    def confirm_rto(self, awb, reason, *, intent_id, applied=None):
        reason = _require_non_empty(reason, "reason")
        return self._write(awb, "rto", {"reason": reason}, intent_id, applied)

    def opt_out(self, awb, *, intent_id, applied=None):
        return self._write(awb, "opt-out", {}, intent_id, applied)


def _pincode(value: str) -> str:
    clean = str(value).strip() if value is not None else ""
    if not re.fullmatch(r"[1-9][0-9]{5}", clean):
        raise ValueError("pincode must be 6 digits")
    return clean
