# Dataset Analysis

This analysis uses local, git-ignored input files. It reports aggregate values only; no customer text, addresses, names, phone numbers, or identifiers are reproduced here.

## 1. Inventory and validation

| Dataset | Records | JSONL parse errors | Purpose |
|---|---:|---:|---|
| `data/ndr_events.jsonl` | 2,000 | 0 | Operational NDR intake seed only |
| `data/sample_conversations.jsonl` | 300 | 0 | Gold evaluation examples only; never seeded into operational tables |

The evaluation corpus has 300 records with 0 malformed JSON rows. Its action, language, and gold-entity labels are used by the local evaluator. The local demo ingestion script does not read or insert these examples.

## 2. NDR reason-code distribution

| Supported reason code | Count |
|---|---:|
| `CUSTOMER_NOT_REACHABLE` | 757 |
| `ADDRESS_ISSUE` | 462 |
| `CUSTOMER_REFUSED` | 266 |
| `FUTURE_DELIVERY_REQUESTED` | 270 |
| `COD_NOT_READY` | 245 |
| **Total** | **2,000** |

`CUSTOMER_UNAVAILABLE` is accepted as a compatibility alias and normalized to `CUSTOMER_NOT_REACHABLE`; it does not add a new operational reason code.

## 3. Evaluation language distribution

| Language label | Count |
|---|---:|
| English | 94 |
| Hinglish | 88 |
| Hindi | 69 |
| Tamil | 49 |
| **Total** | **300** |

The corpus contains 21 examples with no customer turns, 70 with one turn, 198 with two turns, and 11 with three turns.

## 4. Gold action distribution

| Gold action | Count |
|---|---:|
| Reattempt | 97 |
| Address update | 55 |
| Prepaid | 31 |
| RTO | 26 |
| No reply | 21 |
| Close politely | 20 |
| Redirect | 18 |
| No promise | 17 |
| Opt out | 15 |
| **Total** | **300** |

These are labels in an evaluation corpus, not recorded production outcomes. There are no verified delivery outcomes, costs, or rescue rates in these files.

## 5. Reproducible evaluator

From the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe scripts\evaluate_conversations.py
```

The evaluator uses deterministic extraction only, emits aggregate metrics without raw input values, and performs no database or network operations. See [test_results.md](./test_results.md) for the latest observed score and known exact-field extraction gaps.
