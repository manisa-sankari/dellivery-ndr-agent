# Validation Results (2026-12-25)

All backend tests used temporary databases and a loopback-only dummy TMS URL. Frontend tests used mocked API responses. No live TMS or messaging requests were made, and neither protected data database was used by the test suites.

## Backend

From `backend\`:

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

- **247 passed**
- **0 failed**
- **1 warning:** Starlette deprecation warning for the installed `TestClient`/httpx integration.

## Frontend

From `frontend\`:

```powershell
npm run typecheck
npm test
npm run build
```

- TypeScript typecheck: passed.
- **20 tests passed** across 7 test files.
- Production build: passed.

## Gold conversation corpus

From the repository root:

```powershell
.\.venv\Scripts\python.exe scripts\evaluate_conversations.py
```

- Source / valid / rejected: **300 / 300 / 0**
- Coarse action label accuracy: **267/300 (89.00%)**
- First-turn language detection: **266/279 (95.34%)**
- Date offset / slot exact matches: **97/97 each**
- Pincode / invalid-pincode rejection: **55/55 and 11/11**
- Exact normalized line1 / landmark matches: **0/55 and 29/55**
- Close politely / redirect action matches: **7/20 and 7/18**

The CLI's default quality gate applies only to action and first-turn language scores. Entity extraction is reported but not gated. The corpus run is deterministic and local; it does not simulate full orchestration or measure TMS, messaging, or delivery outcomes.

## External integration status

The TMS API contract and hosted response behavior remain unverified. No credentials were available or used. All HTTP behavior in tests was mocked, and no real customer message was sent.
