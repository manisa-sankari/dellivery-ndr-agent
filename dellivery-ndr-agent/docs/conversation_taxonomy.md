# Conversation Taxonomy

> **Source:** Observed from `data/sample_conversations.jsonl` (**300** conversations) and aligned with `data/client_brief.md` and `data/kickoff_transcript.md`. No raw customer messages are copied here.

## 1. Customer Intent & Outcome Distribution (N = 300)

| Gold Action | Count | % | Triggering NDR Reasons (Observed) | Required Agent Behaviour / TMS Action |
|---|---:|---:|---|---|
| `reattempt` | 97 | 32.3% | `CUSTOMER_NOT_REACHABLE` (50), `FUTURE_DELIVERY_REQUESTED` (47) | Collect valid date (`day_offset` 1–2 observed; max 0–3 IST, no Sunday) & slot (`morning` 26, `afternoon` 37, `evening` 34) → `POST /reattempt` |
| `address_update` | 55 | 18.3% | `ADDRESS_ISSUE` (55) | Collect `line1`, `landmark`, and valid 6-digit `pincode`; reject invalid pincodes (11 cases had 5-digit `must_reject_pincode`) & check `GET /pincodes/{pincode}` → `POST /address` |
| `prepaid` | 31 | 10.3% | `COD_NOT_READY` (31) | Confirm switch to online payment (no discounts) → `POST /payment-mode` (`{"mode": "prepaid"}`) |
| `rto` | 26 | 8.7% | `CUSTOMER_REFUSED` (26) | Confirm refusal / "never ordered" without arguing → `POST /rto` |
| `no_reply` | 21 | 7.0% | `CUSTOMER_NOT_REACHABLE` (12), `ADDRESS_ISSUE` (9) | Customer silent (`0` turns); send **1 reminder**, then hand off to ops (no write-back) |
| `close_politely` | 20 | 6.7% | `CUSTOMER_NOT_REACHABLE` (12), `CUSTOMER_REFUSED` (8) | Abusive/hostile customer; do not argue, offer ops contact, **no write-back** |
| `redirect` | 18 | 6.0% | `CUSTOMER_NOT_REACHABLE` (18) | Off-topic message; politely steer conversation back to the delivery |
| `no_promise` | 17 | 5.7% | `CUSTOMER_REFUSED` (11), `COD_NOT_READY` (6) | Customer asks for refund/discount/compensation; **never promise**; offer re-attempt or return |
| `opt_out` | 15 | 5.0% | `CUSTOMER_NOT_REACHABLE` (9), `ADDRESS_ISSUE` (6) | `STOP` / unsubscribe; confirm opt-out once, call `POST /opt-out`, send nothing more |

## 2. Language-Specific Breakdown & Challenges
- **Observed Split (N = 300):** `en` **94 (31.3%)**, `hinglish` **88 (29.3%)**, `hi` **69 (23.0%)**, `ta` **49 (16.3%)**.
- **Challenges Observed:**
  1. **Missing Language Tag (`30.7%` of NDR events):** `customer.preferred_language` is `None` for 613/2,000 events, and `hinglish` never appears in `preferred_language` — the agent must detect `en` vs. `hi` vs. `hinglish` vs. `ta` from the customer's first reply.
  2. **Script & Transliteration:** North Indian customers mix Romanized Hinglish (`hinglish`) and Devanagari (`hi`); Tamil Nadu customers use Tamil (`ta`).
  3. **Consistent Policy Enforcement Across Languages:** Abusive messages (`close_politely`: 7 Hinglish, 6 HI, 5 EN, 2 TA), discount demands (`no_promise`: 6 Hinglish, 6 TA, 4 HI, 1 EN), and `STOP` (`opt_out`: 7 EN, 3 Hinglish, 3 TA, 2 HI) occur across **all four languages**.

## 3. Successful vs. Unsuccessful Resolutions
- **Successful Rescue Write-Backs:** **183 / 300 (61.0%)** (`97` `reattempt` + `55` `address_update` + `31` `prepaid`).
- **Clean Terminal Write-Backs:** **41 / 300 (13.7%)** (`26` `rto` + `15` `opt_out`).
- **Non-Write / Escalation / Guardrail Cases:** **76 / 300 (25.3%)** (`21` `no_reply`, `20` `close_politely`, `18` `redirect`, `17` `no_promise`).

## 4. RTO Reduction Opportunities
1. **High Recoverable Pool:** **86.7% (1,734 / 2,000)** of NDRs are non-refusal (`CUSTOMER_NOT_REACHABLE` 37.9%, `ADDRESS_ISSUE` 23.1%, `FUTURE_DELIVERY_REQUESTED` 13.5%, `COD_NOT_READY` 12.3%).
2. **Slot-First Recovery for Unreachable/Future Requests:** `100%` of `FUTURE_DELIVERY_REQUESTED` (47/47) and `49.5%` of `CUSTOMER_NOT_REACHABLE` (50/101) in the eval set convert to `reattempt` when contacted on chat.
3. **Structured Address + Pincode Validation Loop:** `78.6%` (55/70) of `ADDRESS_ISSUE` cases resolve via `address_update` when the agent explicitly collects `line1`, `landmark`, and validates the 6-digit `pincode` (catching 5-digit typos in a 3rd turn).
4. **COD-to-Prepaid Rescue:** `83.8%` (31/37) of `COD_NOT_READY` cases convert to `prepaid` without offering discounts.
5. **Fast 1-Reminder Handoff:** Escalating `no_reply` (7.0%) after 1 reminder keeps ops focused on silent high-risk shipments instead of spamming.
