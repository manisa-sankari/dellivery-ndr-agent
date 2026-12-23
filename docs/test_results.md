# Test results (2026-12-21)

`cd backend && pytest -q`: 22 passed in 0.06s

All HTTP responses are mocked. Nothing was run against the live sandbox.
The first run had one failure (httpx logged the AWB in URLs); fixed.
