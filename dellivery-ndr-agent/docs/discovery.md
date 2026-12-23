# Dellivery NDR Rescue Agent — Discovery Document

> **Sources:** `data/client_brief.md` (Ritu Malhotra, Head of Last-Mile Operations), `data/kickoff_transcript.md` (Ritu, Karan — TMS Engineer, Fatima — NDR Desk Lead), `data/ndr_events.jsonl` (2,000 records), `data/sample_conversations.jsonl` (300 records), and the Dellivery TMS Sandbox API (`https://d2fx6o52qv8n2b.cloudfront.net/`). All figures below are directly observed from the pilot pack unless marked as an assumption.

## 1. Problem Statement & Business Context
- **Baseline Failure & Cost:** ~18% of Dellivery's COD shipments fail on the first attempt. Each Return-to-Origin (RTO) costs brands **INR 150–200** in two-way freight, causing brand churn.
- **Current Manual Bottleneck:** A 40-person NDR desk in Gurugram calls customers from spreadsheets, reaching only **~35%** of customers — often after the courier has already marked the shipment for return.
- **Pilot Objective:** Contact every NDR customer via chat within **30 minutes** of the failed attempt in their language, resolve recoverable issues, write the outcome back to the TMS for the courier's next run, and give the ops desk full visibility with human takeover.

## 2. Users and Personas
- **End Customer (Consignee):** Receives chat outreach after a failed COD attempt. Observed language mix across 300 sample conversations: English (31.3%), Romanized Hinglish (29.3%), Hindi/Devanagari (23.0%), Tamil (16.3%).
- **NDR Desk Specialist / Lead (Fatima's 40-person team):** Needs live visibility into all conversations, ability to jump in / take over, and automatic handoff after 1 unanswered reminder (`no_reply`, 7.0% of sample) or policy/abusive escalations.
- **Operations Head (Ritu):** Tracks RTO reduction, rescue count, and cost per rescued shipment (target: **<= INR 10 per rescued shipment**).
- **TMS & Platform Engineering (Karan / FDE):** Operates against a flaky, 30 req/min rate-limited TMS API with dropped webhooks (requiring polling fallback) and strict `Idempotency-Key` enforcement.

## 3. Existing NDR Resolution Process
1. **Detection:** Poll `GET /v1/ndr` (50/page) — webhooks (`ndr.created`) exist but drop events occasionally.
2. **Lookup & Triage:** Inspect shipment/timeline (`GET /v1/shipments/{awb}`) and validate pincodes (`GET /v1/pincodes/{pincode}`) before address writes.
3. **Outreach & Resolution:** Message customer in preferred/detected language; if silent, send **one reminder** then hand off to ops (no spam).
4. **TMS Write-Back (with `Idempotency-Key`):**
   - `reattempt`: Today to +3 days (IST), no Sundays, slot in `{morning, afternoon, evening}`.
   - `address`: Requires `line1` (house/flat), `landmark`, `city`, and serviceable 6-digit `pincode`.
   - `payment-mode`: Switch COD to `prepaid` (TMS sends payment link).
   - `rto`: Confirm return with `reason` when customer refuses / insists they never ordered.
   - `opt-out`: Immediate suppression on `STOP` — never message again.

## 4. Main Operational Pain Points
- **Flaky & Rate-Limited TMS:** Frequent `5xx` errors, strict **30 req/min/key** limit, and courier penalties if a re-attempt is double-booked (hence `Idempotency-Key` is mandatory).
- **Missing Language Metadata:** `customer.preferred_language` is `None` in **613 / 2,000 (30.7%)** NDR events, requiring language detection from customer replies (and Hinglish Roman-script handling).
- **Invalid Customer Pincodes:** Customers frequently provide 5-digit or unserviceable pincodes (`11 / 55` address-update conversations required a 3-turn retry after rejecting a 5-digit pincode).
- **Policy & Legal Guardrails:** Never send customer phone numbers or addresses to third-party AI logs; never promise refunds, discounts, or free delivery; never argue with abusive customers.

## 5. Success Metrics (4-Week Pilot Targets)
- **RTO Rate (pilot brands):** Reduce from **31%** to **< 24%**.
- **Re-attempt Success Rate:** **> 70%**.
- **Median Time to Resolve:** **< 2 hours** (initial outreach **< 30 minutes**).
- **Unit Economics:** Cost per rescued shipment **<= INR 10**.
- **Reliability & Compliance:** 0 duplicate re-attempt bookings; 0 PII leaks in AI logs; 100% STOP opt-out compliance.

## 6. Scope and Non-Scope
- **In Scope:** Polling + webhook NDR ingestion, multilingual chat triage (EN/HI/Hinglish/TA), pincode pre-check, idempotent TMS write-backs, 1-reminder `no_reply` handoff, ops dashboard with live conversation view & human takeover, rescue & cost tracking.
- **Non-Scope:** Offering discounts/refunds/free delivery; spamming after 1 reminder or `STOP`; sending raw phone/address PII to external LLM logs; bulk unguarded live TMS writes.

## 7. Risks & Remaining Unknowns
- **Assumptions vs. Observed:** All 2,000 seeded NDR events are `COD` (`100%`) with clean 10-digit phones and 6-digit pincodes; real production feeds may contain dirtier data.
- **Live TMS Schema Unknowns:** Exact response field names (`items` list key, `next_page` type, `204` vs `200`, payment-link trigger behavior) remain unverified until `scripts/probe_tms.py read` is run with a sandbox key.
