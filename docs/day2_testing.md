# Day 2 Testing Strategy & Coverage

## Test Suites
- `backend/tests/test_tms_client.py` (Day 1): 45 mocked test cases covering auth, pagination, rate limiting, retries, backoff jitter, `204 No Content`, input validation, and idempotency.
- `backend/tests/test_write_store.py` (Day 1): 4 tests covering SQLite outbox pre-send persistence, restart deduplication, uncertain-write blocking, and failure tracking.
- `backend/tests/test_intent_and_safety.py` (Day 2): Language detection without metadata (`en`, `hi`, `hinglish`, `ta`), all 9 intents, deterministic fallback when no LLM key is set, PII masking, and state machine transition validation.
- `backend/tests/test_orchestrator_and_eval_api.py` (Day 2): All 5 failure-reason flows, invalid/unserviceable pincodes, invalid dates (Sunday), missing address fields, confirmation-before-writeback, refusal vs. disputed-order escalation, multilingual `STOP` + suppression, abusive closure, 1-reminder cap, SQLite restart recovery, duplicate write prevention, `UncertainWriteError` escalation, and FastAPI evaluator API contracts.

## Running All Tests
```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest -v
```
All external HTTP calls use `httpx.MockTransport` and FastAPI `TestClient`; no live TMS mutations are performed.
