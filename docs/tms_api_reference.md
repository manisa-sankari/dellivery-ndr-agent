# Dellivery TMS sandbox API

Source: https://d2fx6o52qv8n2b.cloudfront.net/ (a stored copy retrieved 2026-12-21).
**No API requests have been made. Nothing below is verified against the live service.**

Auth: `Authorization: Bearer <key>`. Limit: 30 requests/minute per key (429 + Retry-After).
The docs say the service is flaky and to retry 5xx.

| Purpose | Request | Body / query |
|---|---|---|
| Create tenant (returns key) | POST /v1/sandbox/tenants | `{"name"}` |
| List NDRs | GET /v1/ndr | `status=open\|closed&page=1&per_page=50`; `next_page` null at end |
| One NDR | GET /v1/ndr | `?awb=` |
| Shipment, status, timeline | GET /v1/shipments/{awb} | |
| Re-attempt | POST /v1/shipments/{awb}/reattempt | `{"date","slot":"morning\|afternoon\|evening","note"}` |
| Address | POST /v1/shipments/{awb}/address | `{"line1","landmark","city","pincode"}` |
| Payment mode | POST /v1/shipments/{awb}/payment-mode | `{"mode":"prepaid"}` |
| Confirm RTO | POST /v1/shipments/{awb}/rto | `{"reason"}` |
| Opt-out | POST /v1/shipments/{awb}/opt-out | `{}` |
| Serviceability | GET /v1/pincodes/{pincode} | |
| Webhook (ndr.created) | POST /v1/webhooks | `{"url"}` |
| Test NDR | POST /v1/sandbox/ndr | `{"reason_code","language","customer_name"}` |

Re-attempt dates: today to 3 days ahead (IST), not Sunday.
Idempotency: writes accept an `Idempotency-Key` header.

## Not documented (open questions)
1. Response schemas, including the API key field and the NDR items field.
2. Error body format and which 4xx codes are used.
3. Idempotency semantics: retention time, replay response, same key with a different body.
4. Whether Retry-After is in seconds or a date, and whether tenant creation is limited.
5. Maximum per_page; whether pages shift while NDRs close.
6. How a shipment shows that a write was applied.
7. Valid `reason_code` and `language` values.
8. Webhook signing, retries and ordering.
9. Is payment-mode only COD to prepaid, and what confirms that payment happened?

## Client choices
The client shares a sliding-window limiter across all TMS client instances in a
process and admits at most 28 requests per minute (the sandbox limit is 30 per
minute per key). This is process-local, not shared across worker processes or
replicas. Use a single worker or a distributed limiter when deploying multiple
workers with the same key.

Reads retry transient transport errors, 429, and 5xx responses with bounded
exponential backoff and jitter. The default is three retries (four total
attempts); `TMS_MAX_RETRIES` accepts 0-10, `TMS_BACKOFF_JITTER` accepts 0-1,
and `TMS_MAX_RETRY_AFTER_SECONDS` defaults to 120 and is capped at 600.
`Retry-After` is honored when present and within the configured cap.

Keyed writes retry only explicit 429 rejections, reusing the same idempotency
key. A write timeout or 5xx response is treated as uncertain and is never
automatically resubmitted. The SQLite outbox preserves the uncertain status
across restarts and blocks another POST; read-based reconciliation is only
available when a caller supplies a verified `applied` predicate. No such
predicate is used by the application because the API's applied-write markers
are undocumented. Uncertain operations therefore require safe external
reconciliation or operator review. Webhook and test-NDR calls are not
implemented.

## Automated NDR intake
The application poller uses only the documented `GET /v1/ndr?status=open`
list endpoint and follows `next_page`. It performs a complete scan from page 1
each polling interval; no incremental cursor or time filter is documented.
The SQLite checkpoint is advanced only after the full pagination sequence
completes. Events are deduplicated by tenant plus NDR ID, with a durable
processing lease and retry/failure status. Conversation creation uses the same
tenant/NDR identity to recover safely if the process stops between creating a
conversation and completing its intake record.

The poller is disabled by default and starts only with
`NDR_POLLING_ENABLED=true`; `NDR_POLLING_INTERVAL_SECONDS` defaults to 60.
Polling and its in-memory request limiter are process-local. Do not run
multiple poller processes against the same tenant until shared coordination
and rate limiting are deployed. `GET /api/ops/ndr-intake` is available only in
production and is tenant-authenticated. Since NDR response fields are not
verified against the live API, records without a stable NDR ID, AWB, or
supported reason code are persisted as invalid rather than creating a
conversation.
