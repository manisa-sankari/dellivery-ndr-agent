# Agent Architecture (Day 2)

## Overview
The Dellivery NDR Rescue conversation engine is a modular, stateful, PII-safe system built on FastAPI, Pydantic, and SQLite, reusing the Day 1 `TMSClient` and `WriteStore`.

## Component Responsibilities

| Module | Responsibility |
|---|---|
| [backend/app/main.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/main.py) | FastAPI app lifecycle, `/health`, and mandatory evaluator endpoints (`/api/eval/conversations`, `/api/eval/conversations/{id}/messages`). |
| [backend/app/models/conversation.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/models/conversation.py) | Pydantic v2 models and enums (`Language`, `IntentType`, `ConversationState`, `ExtractedIntent`, `ConversationRecord`, evaluator schemas). |
| [backend/app/agent/intent.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/agent/intent.py) | Multilingual language detection (`en`, `hi`, `hinglish`, `ta`), deterministic intent/slot extractor, and optional PII-masked LLM extractor. |
| [backend/app/agent/state_machine.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/agent/state_machine.py) | 12-state lifecycle (`INITIATED` → `CLOSED`), transition guard (`ALLOWED_TRANSITIONS`), and SQLite `ConversationStore` for restart recovery. |
| [backend/app/agent/prompts.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/agent/prompts.py) | Multilingual templates (`en`, `hi`, `hinglish`, `ta`) and LLM system prompt; never translates names, addresses, AWBs, or pincodes. |
| [backend/app/agent/orchestrator.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/agent/orchestrator.py) | Coordinates state transitions, safety checks, failure-specific slot collection, validation, confirmation, write-back, and single-reminder enforcement. |
| [backend/app/services/resolution.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/services/resolution.py) | Fetches NDR/shipment context, validates IST re-attempt dates and pincode serviceability via TMS, and executes idempotent write-backs. |
| [backend/app/services/pii_masking.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/services/pii_masking.py) | Masks phone numbers, emails, AWBs, names, and addresses before external LLM calls and strips PII keys from structured logs. |
| [backend/app/integrations/tms_client.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/integrations/tms_client.py) | Rate-limited, retrying TMS HTTP client (reused from Day 1). |
| [backend/app/integrations/write_store.py](file:///c:/Users/manis/Downloads/dellivery-ndr-agent/backend/app/integrations/write_store.py) | SQLite outbox persisting `intent_id`, `awb`, `action_type`, `idempotency_key`, `write_status`, and `retry_status` before dispatch (reused from Day 1). |

## Request & Write-Back Flow
1. `POST /api/eval/conversations` fetches the NDR/shipment from TMS, initializes `ConversationRecord` (`INITIATED` → `CONTACTED` → `AWAITING_CUSTOMER`) in SQLite, and returns the opening message.
2. `POST /api/eval/conversations/{id}/messages` loads persisted state from SQLite, detects language and intent, enforces safety rules (`STOP`, abuse, no-promise, escalation), validates dates/pincodes, requests explicit confirmation, and only then executes the TMS write via `WriteStore` + `TMSClient`.
3. `WriteStore` persists `pending` **before** any `POST` request. On `UncertainWriteError` or `TMSError`, the conversation moves to `ESCALATED` without fabricating success or issuing duplicate mutations.
