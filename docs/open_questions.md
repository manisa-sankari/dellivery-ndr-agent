# Remaining integration questions and blockers

These are intentionally unresolved; no live API behavior is claimed.

## Hosted TMS verification

- No hosted sandbox credentials or approved live test tenant are configured. Live read/write behavior, real retry semantics, and externally visible audit records are unverified.
- Published API documentation does not define response schemas, shipment timeline fields, or reliable write-applied markers. Keep the local mock separate; do not infer a production success from its responses.
- Idempotency-key retention and same-key/different-body semantics remain undocumented.
- `Retry-After` format, maximum page size, and pagination stability while open NDRs change remain undocumented.
- Webhook authentication, retries, ordering, and replay semantics are unspecified; webhook ingestion is not implemented.

## Product and operational evidence

- No real messaging provider, delivery receipt, or payment-verification source is configured.
- The corpus does not contain verified final shipment outcomes or cost data. Rescue rate, RTO reduction, and cost per rescued shipment must remain unavailable.
- Corpus evaluation exposes low exact-match rates for address line and landmark extraction and weak close/redirect label accuracy. These need focused multilingual dataset review before the results can support an operational-quality claim.
- The TMS rate limiter and poller leases are process-local. Multiple app workers sharing one TMS key require distributed coordination and rate limiting.

## Submission operations

- The local dashboard demo is documented and uses the separate `data/ndr_local_demo.db`; production credentials and auth secrets must be injected from a secret manager.
- The 300 gold examples remain evaluation-only. Do not copy them into operational tables or treat their gold labels as observed outcomes.
