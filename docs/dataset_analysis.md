# Dataset Analysis

> **Status: BLOCKED ON PILOT PACK.** No pilot dataset (`*.zip`, `*.csv`, `*.json`, `*.jsonl`) is currently present in `data/` (only `.gitkeep` exists) or elsewhere in the workspace. **No statistics have been fabricated.**

## 1. What Is Needed to Complete This Analysis
Provide the pilot pack archive (stored outside Git in `data/`, which is git-ignored) containing:
1. Historical NDR / shipment records (CSV, JSON, or JSONL).
2. Historical customer conversation transcripts / logs (for language & intent distribution).
3. Client brief or kick-off notes (if available, for baseline SLA/RTO metrics).

Once available, run the PII-safe inventory script first:
```powershell
python scripts/inspect_pilot_pack.py data\<pilot-pack>.zip
```

## 2. Inventory & Hygiene Plan (via `scripts/inspect_pilot_pack.py`)
The existing inspection script checks, without printing raw PII values:
- File list and byte sizes inside the archive.
- Record counts and exact duplicate row counts.
- Field names and per-field missingness (`None` / `""`).

## 3. Failure Reason Distribution
`[PENDING PILOT PACK]`
- Total NDR records analyzed: _Not yet available_
- Exact duplicate records: _Not yet available_
- Breakdown by `reason_code` / failure reason: _Not yet available_
- Missingness / malformed fields summary: _Not yet available_

## 4. Language Distribution
`[PENDING PILOT PACK]`
- Breakdown of customer conversations by detected/tagged language: _Not yet available_
- Script / transliteration patterns (e.g., Hinglish, Tanglish, regional scripts): _Not yet available_

## 5. RTO & Resolution Baseline
`[PENDING PILOT PACK]`
- Baseline outcome split (Delivered after re-attempt vs. RTO vs. Opt-out vs. Open): _Not yet available_
- Average attempts before RTO: _Not yet available_
- Pincode / address-quality concentration: _Not yet available_
