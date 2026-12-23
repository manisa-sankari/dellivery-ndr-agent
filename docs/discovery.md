# Dellivery NDR Rescue Agent — Discovery Document

> **Status:** Draft Day 1 Discovery. The client brief, kick-off transcript, and pilot dataset/conversations are **not yet present** in the repository (`data/` contains only `.gitkeep`). Facts below are grounded in the published Dellivery TMS Sandbox API (`https://d2fx6o52qv8n2b.cloudfront.net/`) and repository artifacts; operational figures and distributions are marked **`[PENDING PILOT PACK]`**.

## 1. Problem Statement & Goal
Non-Delivery Reports (NDRs) occur when courier delivery attempts fail (e.g., customer unavailable, incomplete/incorrect address, COD readiness, or refusal). Left unresolved or handled slowly by manual ops, shipments age into Return-to-Origin (RTO), driving reverse-logistics cost and lost revenue. The goal is to build an NDR Rescue Agent that resolves open NDRs accurately, safely, and idempotently via the Dellivery TMS API while minimizing unnecessary RTOs.

## 2. Users and Personas
- **End Customer (Consignee):** Receives delivery updates / outreach; wants convenient re-delivery, address correction, COD-to-prepaid clarity, or clean cancellation/opt-out. Speaks diverse regional languages (`[PENDING PILOT PACK]` for exact language mix).
- **NDR Operations Specialist / Support Agent:** Monitors open NDR queues, handles escalated or ambiguous cases (e.g., disputed payments, repeated failures), and audits write-backs.
- **Engineering / Platform Operator:** Manages TMS API credentials, rate-limit budgets (30 req/min/key), webhook ingestion, and uncertain-write reconciliation.

## 3. Existing NDR Resolution Process (Baseline)
1. **Detection:** Delivery fails and an NDR event (`ndr.created` / `GET /v1/ndr?status=open`) is created in the TMS.
2. **Context Lookup:** Shipment status, timeline, and serviceability are checked (`GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}`).
3. **Customer Outreach & Triage:** Customer is contacted to determine intent (`[PENDING CLIENT BRIEF]` for current channels, SLA, and attempt cadence).
4. **TMS Write-Back:** One of five actions is applied in the TMS:
   - Schedule re-attempt (`POST /v1/shipments/{awb}/reattempt` — today to +3 days IST, excluding Sunday; `morning | afternoon | evening`)
   - Update delivery address (`POST /v1/shipments/{awb}/address`)
   - Switch payment mode to prepaid (`POST /v1/shipments/{awb}/payment-mode`)
   - Confirm RTO (`POST /v1/shipments/{awb}/rto`)
   - Record customer opt-out (`POST /v1/shipments/{awb}/opt-out`)

## 4. Main Operational Pain Points
- **API Flakiness & Ambiguous Writes:** TMS sandbox docs warn the service is flaky (5xx/timeouts). Retrying without strict `Idempotency-Key` persistence risks duplicate updates.
- **Strict Rate Limit (30 req/min/key):** At 28 req/min client budget, 2,000 single-call writes take ~72 minutes; retries and read-after-write checks further reduce throughput.
- **Pagination Drift:** Polling `GET /v1/ndr?status=open` while NDRs close shifts page boundaries and can skip records.
- **Payment Verification Risk:** Switching COD to prepaid must not rely on an unverified customer claim of payment.
- **Operational & Language Bottlenecks:** `[PENDING PILOT PACK / CLIENT BRIEF]` — exact manual resolution time, agent workload, and language coverage gaps to be quantified once data arrives.

## 5. Success Metrics
- **Technical / Reliability (Day 1–2):**
  - 0 duplicate shipment mutations under timeouts/5xx (enforced via persistent `intent_id` + `Idempotency-Key` outbox).
  - 0 customer PII leaks in application/HTTP logs.
  - 100% adherence to 30 req/min rate limit and re-attempt date/slot rules.
- **Business / Operational (`[PENDING CLIENT BRIEF]` for baseline & targets):**
  - RTO reduction rate (% of open NDRs rescued vs. baseline RTO rate).
  - First-contact resolution rate and median time-to-resolution.
  - Escalation / human-handoff accuracy.

## 6. Scope and Non-Scope
- **In Scope (Day 1–2+):**
  - Reliable TMS API integration (reads, idempotent writes, rate limiting, retries, persistent write tracking).
  - Pilot dataset & conversation analysis (`scripts/inspect_pilot_pack.py`).
  - Webhook ingestion (`ndr.created`) and NDR triage/resolution workflow.
- **Non-Scope (for now):**
  - Unverified COD-to-prepaid payment confirmation (no payment gateway integration documented yet).
  - Bulk live TMS writes against production/sandbox without explicit approval.
  - Frontend UI implementation (deferred until backend contracts are verified).

## 7. Key Risks and Assumptions
- **Undocumented Response Schemas:** Live sandbox responses (`items` field, `next_page` type, `204` vs `200`, error bodies, shipment `applied` markers) are unverified until `scripts/probe_tms.py` is run with a valid API key.
- **Single-Process Rate Limiter:** Current `RateLimiter` is per-process; multi-worker deployments sharing one API key will need a shared limiter.
- **Missing Pilot Artifacts:** Dataset statistics, failure reason breakdown, and conversation taxonomy cannot be finalized until the pilot pack is provided.
