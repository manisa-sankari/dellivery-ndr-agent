# Conversation Taxonomy

> **Status: BLOCKED ON PILOT PACK.** No pilot conversation logs are present in the repository. Below is the **provisional taxonomy framework** derived from the documented Dellivery TMS API actions; all empirical distributions are marked **`[PENDING PILOT PACK]`** and have not been fabricated.

## 1. Customer Intent Distribution
`[PENDING PILOT PACK]` — Empirical counts and percentages will be populated once pilot conversations are inspected.

Provisional intent categories mapped to TMS capabilities and safety guardrails:

| Intent Category | Description | Mapped TMS Action | Guardrails / Notes |
|---|---|---|---|
| **Reschedule Delivery** | Customer requests delivery on a specific future date/slot | `POST /v1/shipments/{awb}/reattempt` | Date must be today to +3 days (IST), not Sunday; slot in `{morning, afternoon, evening}` |
| **Correct / Update Address** | Customer provides missing landmark, house/flat number, or corrected pincode | `POST /v1/shipments/{awb}/address` | Validate 6-digit Indian pincode (`[1-9][0-9]{5}`) and check serviceability (`GET /v1/pincodes/{pincode}`) |
| **Switch Payment Mode (COD → Prepaid)** | Customer asks to pay online or claims they already paid | `POST /v1/shipments/{awb}/payment-mode` | **Never switch on customer claim alone**; requires verified payment confirmation |
| **Refuse / Cancel / Confirm RTO** | Customer explicitly refuses delivery or cancels order | `POST /v1/shipments/{awb}/rto` | Require clear confirmation + non-empty `reason` |
| **Opt-Out of Outreach** | Customer requests no further messages/calls | `POST /v1/shipments/{awb}/opt-out` | Apply immediately; suppress future outreach |
| **Status Inquiry / Escalation / Unclear** | Customer asks where order is, disputes delivery attempt, or gives ambiguous reply | Read-only (`GET /v1/shipments/{awb}`) or human handoff | Do not trigger a write without clear intent |

## 2. Language Distribution
`[PENDING PILOT PACK]`
- Expected to include English and Indian regional languages / code-mixed text (per `POST /v1/sandbox/ndr` accepting a `language` parameter and IST delivery rules), but exact language list and percentages are **not yet available**.

## 3. Common Successful Resolutions
`[PENDING PILOT PACK]`
- Top resolution paths by `reason_code` (e.g., `customer_unavailable` -> `reattempt`, `incomplete_address` -> `address` + `reattempt`): _Not yet available_.
- Multi-turn vs. single-turn resolution rates: _Not yet available_.

## 4. RTO Reduction Opportunities
`[PENDING PILOT PACK]` (Hypotheses to validate against pilot data):
1. **Same-day / Next-day Slot Rescue:** Capturing `morning | afternoon | evening` preferences early for `customer_unavailable` NDRs before attempt limits expire.
2. **Structured Address & Landmark Enrichment:** Detecting missing house/landmark/pincode details and verifying serviceability (`GET /v1/pincodes/{pincode}`) before scheduling a re-attempt.
3. **Proactive Multilingual Outreach:** Matching customer language to reduce non-response and accidental RTOs.
4. **Safe Escalation for Payment Disputes:** Routing unverified COD-to-prepaid claims to human/payment verification rather than letting the shipment stall into RTO.
