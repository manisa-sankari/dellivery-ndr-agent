# Conversation Taxonomy

The local gold corpus contains 300 evaluation-only conversations. Its action-label distribution and language mix are documented in [dataset_analysis.md](./dataset_analysis.md). It is not a set of operational conversations and is not imported into SQLite.

## 1. Supported operational reason codes

| Reason code | Main path | Safety conditions |
|---|---|---|
| `CUSTOMER_NOT_REACHABLE` | Collect a valid date and delivery slot, confirm, then schedule a reattempt | Today through three days ahead (IST), no Sunday, supported slot only |
| `FUTURE_DELIVERY_REQUESTED` | Confirm a valid delivery date and slot, then schedule | Same reattempt validation and customer confirmation |
| `ADDRESS_ISSUE` | Collect address line, landmark, and valid serviceable pincode; collect reattempt date/slot; confirm the complete plan | Address update must succeed before scheduling; partial success is escalated |
| `CUSTOMER_REFUSED` | Clarify preference and require confirmation before RTO | Wrong-order/not-ordered disputes are escalated; never inferred as cancellation |
| `COD_NOT_READY` | Offer COD-to-prepaid only where the TMS supports it | Require confirmation; never claim payment was verified without a payment source |

`CUSTOMER_UNAVAILABLE` is normalized to the supported `CUSTOMER_NOT_REACHABLE` workflow. `REATTEMPT_REQUEST` is a message intent, not an intake reason code. Opt-out is honored immediately and is not disabled by a brand action policy.

## 2. Evaluation-only action labels

The corpus labels include address update, reattempt, prepaid, RTO, no reply, close politely, redirect, no promise, and opt out. The local evaluator compares deterministic intent/entity extraction with these labels. It does not execute conversation workflows or infer successful delivery.

## 3. Human escalation and operator actions

Wrong-order disputes, unsupported requests, uncertain/partial writes, and applicable no-response conditions enter the tenant-scoped operator queue through business logic. Operators may claim/assign cases, add internal notes, record responses with actual adapter delivery status, and resolve cases only with a valid outcome. Case actions are attributed and timestamped in the audit trail.

The dashboard timeline describes application activity (intake and conversation records), not carrier shipment scans. Live TMS timeline response fields remain undocumented and unverified.

## 4. Quality caveat

The current deterministic corpus run reaches 89% coarse action accuracy and 95.34% first-turn language detection. Date, slot, pincode, and explicit invalid-pincode checks score strongly; exact normalized line1 and landmark extraction remain weak and are reported separately. See [test_results.md](./test_results.md). These scores do not establish end-to-end resolution or delivery recovery.
