# Dellivery NDR Agent — Discovery

**Status:** Updated from the local project brief, kick-off notes, API documentation, and supplied datasets. No live TMS requests or writes were made. Operational baselines below remain unavailable unless explicitly provided by the client.

## 1. Problem and goal

Non-Delivery Reports (NDRs) require timely customer contact, clear intent collection, and carefully controlled resolution. The prototype supports tenant-scoped intake, multilingual deterministic workflows, confirmation-gated actions, an operator queue, and a local-only dashboard. It does not claim delivery success from a scheduled reattempt, simulated TMS response, or operator case closure.

## 2. Users

- **Customer/consignee:** Shares delivery preferences or corrected address information in English, Hindi, Hinglish, or Tamil.
- **Operations specialist:** Reviews escalations, claims and assigns cases, records internal notes, and resolves cases with an explicit outcome.
- **Platform operator:** Configures tenant credentials, authentication, rate limiting, and deployment monitoring.

## 3. Dataset evidence

The local project materials include a client brief, kick-off notes, 2,000 NDR intake records, and 300 separate gold conversation examples. The NDR records contain five supported reason codes. The evaluation examples cover four languages and nine coarse action labels. See [dataset_analysis.md](./dataset_analysis.md) for counts.

The 300 gold examples are evaluation-only. They are never inserted into operational tables. The local demo seeding workflow reads only NDR intake records and uses the existing validation, deduplication, and persistence pipeline.

## 4. Workflow and safety

The agent collects required details, validates dates/slots/pincodes, and requires explicit confirmation before consequential TMS writes. Writes use persistent idempotency records; uncertain outcomes are not blindly retried. Wrong-order disputes go to human review and do not trigger RTO.

`local_demo` uses a no-network mock TMS and a recording-only messaging adapter. Mock operations are visibly labeled and do not update a real shipment. Production TMS response shapes and live write semantics remain unverified because no credentials or approved sandbox are available.

## 5. Dashboard and outcome reporting

The authenticated operator dashboard reports tenant-wide intake/conversation/case counts and provider-confirmed contacts. Its intake list is capped at 500 recent events. The application activity timeline contains intake and conversation records, not carrier scans; the TMS timeline response schema is undocumented. Delivery rescue rate remains unavailable until a trusted delivery outcome source exists. Operator case resolution is not treated as delivery success.

## 6. Open assumptions and risks

- Published TMS API documentation does not specify response schemas or stable shipment-timeline fields.
- The application has not been tested with a live hosted sandbox or production tenant.
- The request limiter and poller coordination are process-local; use one worker per key or add shared coordination before horizontal scaling.
- Gold-label action accuracy is not a full workflow or outcome simulation. The local evaluation report currently exposes weak exact address/landmark extraction and lower performance for close/redirect labels.
- No real messaging provider, delivery receipt, payment verification, or independently verified delivery outcome source is configured.

## 7. Success measures

Technical acceptance is covered by the automated suites and local deterministic corpus evaluation. Business measures such as RTO reduction, delivery recovery rate, cost per rescued shipment, and customer-contact success require verified operational outcomes and are not estimated from this prototype.
