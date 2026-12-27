# Dellivery NDR Agent — Completion Audit

**Audit date:** 2026-12-25  
**Scope:** Backend, frontend, local datasets, tests, documentation, and local-demo startup. All test databases were temporary. No live TMS or messaging requests were made.

## Executive summary

The project has a tenant-isolated FastAPI backend, a React operator dashboard and Conversation Explorer, local-only demo ingestion/mock TMS, confirmation-gated NDR workflows, operator case handling/audit, tenant-scoped metrics, tenant/brand policy configuration, and a deterministic corpus evaluator.

The published TMS API contract does not define response schemas for shipment scans or write-applied markers. No credentials or approved live test tenant were available, so hosted API compatibility and real write outcomes remain unverified. The demo mode is intentionally offline and cannot validate those integrations.

## M1–M6 / G1–G2 completion matrix

| Area | Status | Evidence / limitation |
|---|---|---|
| **M1 — Discovery and data** | **Implemented** | Local client notes and both datasets are present. 2,000 NDR records and 300 separate evaluation records were profiled. See [discovery.md](./discovery.md) and [dataset_analysis.md](./dataset_analysis.md). |
| **M2 — TMS/API workflow** | **Implemented against mocks; hosted verification blocked** | TMS client has bounded retries, shared-in-process rate limiting, idempotency outbox, and uncertain-write handling. Evaluator API request/response shapes are regression-tested. No live sandbox response or write has been verified. |
| **M3 — Resolution quality and safety** | **Implemented; corpus weaknesses remain** | Reattempt, address + reattempt, COD/prepaid, refusal/RTO, opt-out, dispute escalation, and tenant policy flows are tested. Confirmation gates consequential actions. Exact corpus line1 extraction is 0/55 and landmark extraction 29/55; close/redirect label accuracy is low. |
| **M4 — Operator product and timeline** | **Implemented with explicit scope** | Tenant-scoped dashboard, case queue/detail, Conversation Explorer, case lifecycle and audit are present. The displayed timeline is application intake/conversation activity, not carrier scan history; the TMS timeline schema is undocumented. |
| **M5 — Dashboard analytics** | **Implemented with outcome limits** | Authenticated `/api/ops/metrics` aggregates intake, conversations, confirmed provider contacts, case counts, and case resolution time by tenant. Rescue rate remains `null` because there is no verified delivered-after-reattempt outcome source. |
| **M6 — Evaluation and regression** | **Implemented locally** | `scripts/evaluate_conversations.py` reports action/language slices and exact entity metrics for the 300 evaluation-only records. It makes no DB/network calls and prints no raw customer values. Its action score is intent-label comparison, not full workflow or outcome simulation. |
| **G1 — Tenant and operator boundary** | **Implemented** | JWT tenant isolation and operator-role enforcement protect ops endpoints. Local demo uses a separate database, a loopback-only server, a local JWT, a no-network mock TMS, and recording-only messaging. |
| **G2 — Tenant/brand policy** | **Implemented** | Optional validated tenant+brand configuration supports display name, formal/friendly tone, supported/default languages, and allowed business actions. Disallowed actions escalate; opt-out remains available. |

## Workflow guarantees and limitations

- Unknown NDR reason codes are rejected rather than routed through a refusal fallback. `CUSTOMER_UNAVAILABLE` normalizes to the existing `CUSTOMER_NOT_REACHABLE` workflow.
- Corrected address and reattempt scheduling are separate idempotent writes; failed/uncertain/partial outcomes are not presented as success and are escalated.
- A wrong-order dispute is routed to human review and does not trigger RTO.
- Case claiming/assignment, internal notes, valid resolution outcomes, actor attribution, timestamps, and audit events are tenant-scoped.
- The local recording adapter does not report delivery confirmation. Case resolution and simulated TMS writes are never counted as successful delivery.
- The 300 gold examples are never inserted into operational tables.
- The NDR list endpoint returns at most 500 recent events. Frontend filtering/pagination is limited to that response; aggregate totals come from a separate tenant-scoped metrics endpoint.

## Current corpus results

Command:

```powershell
.\.venv\Scripts\python.exe scripts\evaluate_conversations.py
```

- Source / valid / rejected: **300 / 300 / 0**
- Coarse action accuracy: **267/300 (89.00%)**
- First-turn language detection: **266/279 (95.34%)**
- Date offset / slot: **97/97 each**
- Pincode / explicit invalid-pincode rejection: **55/55 and 11/11**
- Exact normalized address line1 / landmark: **0/55 and 29/55**
- Close politely / redirect classes: **7/20 and 7/18**

Action and language are the only default CLI quality gates. The weaker exact address/landmark and close/redirect results are disclosed separately and should be addressed before using corpus scores as evidence of production readiness.

## Validation results

- Backend: **247 passed**, 1 Starlette/httpx deprecation warning.
- Frontend: **20 passed** across 7 test files.
- Frontend TypeScript typecheck: passed.
- Frontend production build: passed.
- External TMS calls: none; requests in tests use mocks or a loopback-only dummy URL.
- Database writes during verification: temporary test databases only. The protected demo/evaluation databases were not used by tests.

See [test_results.md](./test_results.md) for the recorded commands and more detail.

## Release blockers and residual risks

1. **Hosted TMS remains unverified.** No credentials or approved sandbox are available; shipment timeline and write-applied response fields are undocumented.
2. **Address extraction needs improvement.** Gold-address exact normalized match is 0/55; landmark match is 29/55.
3. **Close/redirect intent needs focused review.** Current gold-label matches are 7/20 and 7/18.
4. **No verified delivery outcomes/costs.** Do not claim rescue rate, RTO reduction, cost per rescued shipment, or customer-contact success without a trusted provider/source.
5. **Scale-out requires shared coordination.** Poller leases and TMS rate limiting are process-local.
6. **No real customer messaging or payment verification is configured.**

The exact local-demo PowerShell startup commands are maintained in the root [README.md](../README.md). Live claims must remain limited to behavior actually verified in the local mock and automated tests.
