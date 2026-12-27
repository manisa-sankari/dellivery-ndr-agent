# Agent Architecture

## Overview
The Dellivery NDR Rescue conversation engine is a modular, stateful, PII-safe system built on FastAPI, Pydantic, and SQLite, reusing the Day 1 `TMSClient` and `WriteStore`.

## Component Responsibilities

| Module | Responsibility |
|---|---|
| [backend/app/main.py](../backend/app/main.py) | FastAPI lifecycle, evaluator routes, tenant-authenticated operations APIs, dashboard metrics, and local-demo isolation. |
| [backend/app/models/conversation.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/models/conversation.py) | Pydantic v2 models and enums (`Language`, `IntentType`, `ConversationState`, `ExtractedIntent`, `ConversationRecord`, evaluator schemas). |
| [backend/app/agent/intent.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/agent/intent.py) | Multilingual language detection (`en`, `hi`, `hinglish`, `ta`), deterministic intent/slot extractor, and optional PII-masked LLM extractor. |
| [backend/app/agent/state_machine.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/agent/state_machine.py) | Conversation lifecycle, transition guard, tenant-scoped messages, persisted human ownership, waiting generations, and SQLite conversation storage. |
| [backend/app/agent/prompts.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/agent/prompts.py) | Multilingual templates (`en`, `hi`, `hinglish`, `ta`) and LLM system prompt; never translates names, addresses, AWBs, or pincodes. |
| [backend/app/agent/orchestrator.py](../backend/app/agent/orchestrator.py) | Coordinates state transitions, safety checks, multilingual collection, confirmation, write-back, reminder policy, and tenant-specific brand/action policy. |
| [backend/app/services/resolution.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/services/resolution.py) | Fetches NDR/shipment context, validates IST re-attempt dates and pincode serviceability via TMS, and executes idempotent write-backs. |
| [backend/app/services/pii_masking.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/services/pii_masking.py) | Masks phone numbers, emails, AWBs, names, and addresses before external LLM calls and strips PII keys from structured logs. |
| [backend/app/integrations/tms_client.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/integrations/tms_client.py) | Rate-limited, retrying TMS HTTP client (reused from Day 1). |
| [backend/app/integrations/write_store.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/integrations/write_store.py) | SQLite outbox persisting `intent_id`, `awb`, `action_type`, `idempotency_key`, `write_status`, and `retry_status` before dispatch (reused from Day 1). |
| [backend/app/services/customer_workflow.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/services/customer_workflow.py) | SQLite reminder jobs, one-per-cycle delivery invariant, restart recovery, no-response escalation, tenant-scoped operations queue, human ownership transitions, and audit events. |
| [backend/app/services/messaging.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/services/messaging.py) | Provider-neutral initial/reminder/operator send interface and a local recording adapter that never reports successful delivery. |
| [backend/app/services/brand_config.py](../backend/app/services/brand_config.py) | Validates non-secret brand display/tone, supported-language, and allowed-action settings scoped to tenant ID plus brand key. |
| [backend/app/services/corpus_evaluation.py](../backend/app/services/corpus_evaluation.py) | Deterministic, read-only evaluation of gold action/language/entity labels; does not call external services or write a database. |

## Request & Write-Back Flow
1. `POST /api/eval/conversations` fetches the NDR/shipment from TMS, initializes `ConversationRecord` (`INITIATED` → `CONTACTED` → `AWAITING_CUSTOMER`) in SQLite, and returns the opening message.
2. `POST /api/eval/conversations/{id}/messages` loads persisted state from SQLite, detects language and intent, enforces safety rules (`STOP`, abuse, no-promise, escalation), validates dates/pincodes, requests explicit confirmation, and only then executes the TMS write via `WriteStore` + `TMSClient`.
3. `WriteStore` persists `pending` **before** any `POST` request. On `UncertainWriteError` or `TMSError`, the conversation moves to `ESCALATED` without fabricating success or issuing duplicate mutations.
4. Operator cases are tenant-scoped. Operators can claim a pending case for themselves or assign an unclaimed pending case to an operator identity. Private notes and status changes are append-only audit events; resolving requires a constrained resolution outcome and records the operator and timestamp. The queue supports status filtering, AWB/NDR search, and pagination.
5. `GET /api/ops/metrics` calculates tenant-scoped intake, conversation, provider-confirmed contact, case-count, and average case-resolution metrics. Delivery rescue rate is `null` until a verified delivered-after-reattempt outcome source exists.

## Tenant and local-demo boundaries

Brand configuration is keyed by exact tenant ID and case-insensitive brand key. Unsupported language choices use the configured default; disallowed business actions escalate rather than write. Opt-out remains available. In `local_demo`, the interactive no-network mock TMS and recording-only messaging adapter are distinct from the read-only offline ingestion adapter.

## Reminder and Human Handoff Flow

1. A persisted waiting state receives a UTC reminder job keyed by tenant,
   conversation, and `waiting_generation`. Customer replies increment the
   generation and cancel pending work transactionally.
2. The scheduler claims due jobs in SQLite and rechecks the current conversation
   state, generation, customer messages, and human ownership immediately before
   invoking the messaging adapter. A `confirmed` result marks the reminder sent
   and starts the configured response timeout. `recorded`, `failed`, or
   `uncertain` outcomes do not count as sent; uncertain outcomes are never
   blindly replayed.
3. If no customer reply arrives during the confirmed reminder window, a
   tenant-scoped `no_response` case is created idempotently. TMS errors,
   unsupported requests, AI uncertainty, and customer-requested handoffs use
   separate escalation reasons.
4. Production operator APIs require a verified JWT with `roles` containing
   `operator`. Claiming a case persists the operator identity and pauses AI;
   releases remain paused unless an operator explicitly resumes automation.
   Resume creates a new generation, invalidating stale jobs.
5. The local adapter records attempts but does not deliver messages. The worker
   is enabled by default with short development timeouts and can be disabled or
   configured through the `REMINDER_*` environment variables. Scheduling is
   process-local and intended for one app process per local SQLite database.
