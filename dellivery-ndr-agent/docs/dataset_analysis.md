# Dataset Analysis

> **Sources:** `data/ndr_events.jsonl` (**2,000** records) and `data/sample_conversations.jsonl` (**300** records). All statistics below are directly observed from the source files; no raw PII (names, phone numbers, addresses) or raw conversation text is reproduced.

## 1. Files Inspected & Totals Cross-Check
| File | Format | Records | Scope |
|---|---|---|---|
| `data/client_brief.md` | Markdown | — | Pilot goals, constraints, 4-week KPIs |
| `data/kickoff_transcript.md` | Markdown | — | Ops, TMS, and desk-lead requirements |
| `data/ndr_events.jsonl` | JSONL | **2,000** | Seeded TMS NDR events (unique `awb` & `ndr_id`) |
| `data/sample_conversations.jsonl` | JSONL | **300** | Eval conversations (EN/HI/Hinglish/TA) + `gold` outcomes |

---

## 2. NDR Events Analysis (`data/ndr_events.jsonl`, N = 2,000)

### 2.1 Failure Reason & Courier Remark Distribution
| `reason_code` | Count | % | Attempt 1 | Attempt 2 | Associated `courier_remark` (count) |
|---|---:|---:|---:|---:|---|
| `CUSTOMER_NOT_REACHABLE` | 757 | 37.9% | 361 | 396 | `Phone switched off, no answer at door` (757) |
| `ADDRESS_ISSUE` | 462 | 23.1% | 240 | 222 | `Pincode mismatch` (176), `Address incomplete, house number missing` (151), `Could not locate, landmark needed` (135) |
| `FUTURE_DELIVERY_REQUESTED` | 270 | 13.5% | 145 | 125 | `Customer asked to come later` (270) |
| `CUSTOMER_REFUSED` | 266 | 13.3% | 121 | 145 | `Refused at door` (136), `Customer says not ordered` (130) |
| `COD_NOT_READY` | 245 | 12.3% | 118 | 127 | `Customer did not have cash` (245) |
| **Total** | **2,000** | **100.0%** | **985 (49.3%)** | **1,015 (50.8%)** | **8 distinct remarks (2,000)** |

### 2.2 Language Distribution (`customer.preferred_language`)
| `preferred_language` | Count | % |
|---|---:|---:|
| `hi` (Hindi) | 675 | 33.8% |
| `None` (Missing) | 613 | 30.7% |
| `en` (English) | 452 | 22.6% |
| `ta` (Tamil) | 260 | 13.0% |
| **Total** | **2,000** | **100.0%** |

> **Key Finding:** `preferred_language` is missing in **30.7%** of NDR events, and `hinglish` is not tagged as a separate `preferred_language` in `ndr_events.jsonl` even though it accounts for **29.3%** of `sample_conversations.jsonl`.

### 2.3 Payment Mode & COD Amount
- **COD vs. Prepaid:** **2,000 / 2,000 (100.0%)** `COD`; **0 (0.0%)** `prepaid`.
- **COD Amount:** Min **INR 199**, Median **INR 899**, Max **INR 1,649** (`0` records with `<= 0`).
- **Items per Shipment:** Exactly `1` item in all `2,000` records.

### 2.4 Brand & City Distribution
- **Brands (10):** The Souled Store (232), Bombay Shaving Co (215), boAt (201), Lenskart Lite (201), Sugar Cosmetics (200), Snitch (199), Wakefit (198), Bewakoof (196), Plum (194), Mamaearth (164). *(Total = 2,000)*
- **Cities (10):** Hyderabad (218), Delhi (211), Bengaluru (209), Pune (209), Lucknow (205), Patna (204), Mumbai (198), Chennai (196), Coimbatore (185), Jaipur (165). *(Total = 2,000)*

### 2.5 Data Quality, Duplicates & Recoverability
- **Duplicate `awb` / `ndr_id` / phone:** `0` duplicate AWBs, `0` duplicate NDR IDs, `0` repeated phone numbers (`2,000` unique).
- **Missing / Invalid Fields:** `0` invalid 6-digit pincodes, `0` invalid 10-digit Indian mobile numbers, `0` empty names, `0` empty cities, `0` short `line1` (`< 10` chars). Only `customer.preferred_language` has missing values (`613`).
- **Potentially Recoverable Shipments:** **1,734 / 2,000 (86.7%)** fall under non-refusal reasons (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `COD_NOT_READY`). The remaining **266 (13.3%)** are `CUSTOMER_REFUSED`.

---

## 3. Sample Conversations Analysis (`data/sample_conversations.jsonl`, N = 300)

### 3.1 Language Distribution
| `language` | Count | % |
|---|---:|---:|
| `en` (English) | 94 | 31.3% |
| `hinglish` (Romanized Hindi+English) | 88 | 29.3% |
| `hi` (Hindi / Devanagari) | 69 | 23.0% |
| `ta` (Tamil) | 49 | 16.3% |
| **Total** | **300** | **100.0%** |

### 3.2 Reason Code Mix in Sample
- `CUSTOMER_NOT_REACHABLE`: **101** (33.7%)
- `ADDRESS_ISSUE`: **70** (23.3%)
- `FUTURE_DELIVERY_REQUESTED`: **47** (15.7%)
- `CUSTOMER_REFUSED`: **45** (15.0%)
- `COD_NOT_READY`: **37** (12.3%)

### 3.3 Gold Outcome (`gold.action`) & Turn-Count Distribution
| `gold.action` | Count | % | Turns | Category |
|---|---:|---:|---|---|
| `reattempt` | 97 | 32.3% | 2 turns (97) | Rescue write-back (`day_offset` 1: 47, 2: 50; slots: afternoon 37, evening 34, morning 26) |
| `address_update` | 55 | 18.3% | 2 turns (44), 3 turns (11) | Rescue write-back (all 55 include `line1`, `landmark`, `pincode`; 11 rejected a 5-digit `must_reject_pincode` on turn 2) |
| `prepaid` | 31 | 10.3% | 2 turns (31) | Rescue write-back (COD → prepaid) |
| `rto` | 26 | 8.7% | 2 turns (26) | Clean return write-back |
| `no_reply` | 21 | 7.0% | 0 turns (21) | Escalation: 1 reminder, then hand to ops |
| `close_politely` | 20 | 6.7% | 1 turn (20) | Abusive/hostile: no argument, offer ops contact, no write-back |
| `redirect` | 18 | 6.0% | 1 turn (18) | Off-topic / unrelated: steer back to delivery |
| `no_promise` | 17 | 5.7% | 1 turn (17) | Discount/refund demand: never promise refund/discount; offer re-attempt or return |
| `opt_out` | 15 | 5.0% | 1 turn (15) | `STOP`: confirm opt-out once, send nothing more |
| **Total** | **300** | **100.0%** | **0–3 turns** | **183 (61.0%) rescues; 224 (74.7%) TMS writes; 76 (25.3%) non-write** |
