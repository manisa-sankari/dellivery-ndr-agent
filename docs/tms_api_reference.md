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
28 requests/minute per process; 3 retries with 1, 2, 4 s backoff; Retry-After over 120 s fails.
Retries: transport errors, 429, 5xx. Writes reuse one key; unresolved writes raise
`UncertainWriteError`. Webhook and test-NDR calls are not implemented.
