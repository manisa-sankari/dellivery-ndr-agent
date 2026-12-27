# Conversation Flows & Safety Rules

## Supported Intents
1. `schedule_reattempt`
2. `correct_address`
3. `add_landmark`
4. `switch_to_prepaid`
5. `refuse_order`
6. `request_human`
7. `opt_out`
8. `abusive_or_off_topic`
9. `unclear`

## Failure-Specific Flows
- **`CUSTOMER_NOT_REACHABLE` / `FUTURE_DELIVERY_REQUESTED`:** Collects delivery date and slot (`morning` | `afternoon` | `evening`), validates IST range (`today` to `+3` days, excluding Sunday), asks explicit confirmation (`AWAITING_CONFIRMATION`), then calls `POST /v1/shipments/{awb}/reattempt`.
- **`ADDRESS_ISSUE`:** Collects `line1`, `landmark`, and a valid 6-digit `pincode`; checks serviceability; collects and validates a preferred date and delivery slot; then presents the full address and re-attempt details for explicit confirmation. After confirmation, it writes the address first and schedules the re-attempt second. An address failure prevents scheduling. A scheduling failure or uncertain result leaves the conversation unresolved, records both action statuses, and escalates with operator instructions; a successful address write is not blindly repeated.
- **`COD_NOT_READY`:** Offers online prepaid switch without promising discounts/refunds, requires explicit confirmation, then calls `POST /v1/shipments/{awb}/payment-mode` (`{"mode": "prepaid"}`).
- **`CUSTOMER_REFUSED`:** Clarifies politely without pressure; requires explicit confirmation before `POST /v1/shipments/{awb}/rto`; escalates disputed/unrecognized or wrong-order reports to `ESCALATED` without writing RTO.

## Local-demo TMS behavior

In `local_demo`, conversation reads and writes use a dataset-backed in-memory
mock adapter, not the external TMS HTTP client. Writes and resulting messages
are labeled simulated. Caller-supplied TMS credentials are rejected. The mock
supports deterministic failure and uncertain-write simulation for tests; it is
separate from the offline ingestion adapter, which is read-only.

## Safety & Guardrails
- **`STOP` / Opt-Out:** Immediate `POST /v1/shipments/{awb}/opt-out` in `en`, `hi`, `hinglish`, or `ta`, transitions to `OPTED_OUT`, and suppresses all future automated messages/reminders.
- **Reminders:** At most **1** reminder for eligible `no_reply` conversations (`turn_count == 0`, `AWAITING_CUSTOMER` / `COLLECTING_INFORMATION`); zero reminders after `OPTED_OUT`, `REFUSED`, `RESOLVED`, `ESCALATED`, or `CLOSED`.
- **Abuse / No-Promise:** Abusive messages trigger polite closure (`CLOSED`, no write-back). Discount/refund demands are refused without promises.
- **PII Protection:** Customer phones, emails, names, addresses, and AWBs are masked via `mask_pii()` before any external LLM call and excluded from logs.
