# Unresolved risks (before the pilot pack)
- Response shapes are assumed; mocked tests cannot catch a mismatch.
- The rate limiter is per process. Multiple workers sharing a key need a shared limiter.
- At 28 requests/minute, 2,000 one-call updates need about 72 minutes.
- Pagination over `status=open` may skip records if NDRs close during the walk.
- Write verification needs an `applied` check per operation once the shipment schema is known.
- Intent IDs must be stored before sending, so a restart reuses the same key.
- Switching to prepaid must not happen on a customer's claim of payment alone.
- Blocked on pilot pack: dataset analysis, conversation taxonomy, discovery document.
