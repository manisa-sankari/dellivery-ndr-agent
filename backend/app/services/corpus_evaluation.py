"""PII-safe, deterministic evaluation over the local gold conversation corpus."""
from __future__ import annotations

import json
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Iterable

from app.agent.intent import extract_intent_deterministic
from app.models.conversation import IntentType, Language
from app.services.ndr_reasons import SUPPORTED_REASON_CODES, normalize_reason_code

EVALUATION_DATE = date(2026, 1, 1)
EXPECTED_ACTIONS = frozenset(
    {
        "address_update",
        "close_politely",
        "no_promise",
        "no_reply",
        "opt_out",
        "prepaid",
        "reattempt",
        "redirect",
        "rto",
    }
)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSONL record at line {line_number}") from exc
            if not isinstance(row, dict):
                raise ValueError(f"JSONL record at line {line_number} must be an object")
            rows.append(row)
    return rows


def _validated_record(row: dict[str, Any]) -> tuple[str | None, str | None]:
    if not isinstance(row.get("reason_code"), str):
        return None, "missing_reason_code"
    if not isinstance(row.get("language"), str):
        return None, "missing_language"
    try:
        Language(row["language"])
    except ValueError:
        return None, "unsupported_language"
    turns = row.get("customer_turns")
    if not isinstance(turns, list) or any(not isinstance(turn, str) for turn in turns):
        return None, "invalid_customer_turns"
    gold = row.get("gold")
    if not isinstance(gold, dict) or not isinstance(gold.get("action"), str):
        return None, "missing_gold_action"
    if gold["action"] not in EXPECTED_ACTIONS:
        return None, "unsupported_gold_action"
    normalized_reason = normalize_reason_code(row["reason_code"])
    if normalized_reason not in SUPPORTED_REASON_CODES:
        return None, "unsupported_reason_code"
    return normalized_reason, None


def _predicted_action(result: Any) -> str | None:
    if result.intent == IntentType.ABUSIVE_OR_OFF_TOPIC:
        return {
            "abusive": "close_politely",
            "discount_or_refund_request": "no_promise",
            "off_topic": "redirect",
        }.get(result.sub_signal)
    if result.intent == IntentType.REQUEST_HUMAN:
        return "human_review"
    return {
        IntentType.CORRECT_ADDRESS: "address_update",
        IntentType.ADD_LANDMARK: "address_update",
        IntentType.SCHEDULE_REATTEMPT: "reattempt",
        IntentType.SWITCH_TO_PREPAID: "prepaid",
        IntentType.REFUSE_ORDER: "rto",
        IntentType.OPT_OUT: "opt_out",
    }.get(result.intent)


def _normalized(value: Any) -> str:
    return " ".join(str(value).split()).casefold()


def evaluate_rows(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    action_counts: Counter[str] = Counter()
    action_correct: Counter[str] = Counter()
    reason_counts: Counter[str] = Counter()
    reason_correct: Counter[str] = Counter()
    language_counts: Counter[str] = Counter()
    language_correct: Counter[str] = Counter()
    field_counts: Counter[str] = Counter()
    field_correct: Counter[str] = Counter()
    rejected_pincode_total = 0
    rejected_pincode_correct = 0
    rejected_reasons: Counter[str] = Counter()
    source_count = 0
    valid_count = 0
    action_correct_total = 0
    language_total = 0

    for row in rows:
        source_count += 1
        reason_code, rejection = _validated_record(row)
        if rejection or reason_code is None:
            rejected_reasons[rejection or "missing_reason_code"] += 1
            continue
        valid_count += 1
        gold = row["gold"]
        turns = row["customer_turns"]
        expected_action = gold["action"]
        results = [
            extract_intent_deterministic(
                turn,
                reason_code=reason_code,
                pending_action=(
                    "address_and_reattempt" if reason_code == "ADDRESS_ISSUE" else None
                ),
                today=EVALUATION_DATE,
            )
            for turn in turns
        ]
        predicted_actions = [action for result in results if (action := _predicted_action(result))]
        predicted_action = "no_reply" if not turns else (
            predicted_actions[0] if predicted_actions else "redirect"
        )
        action_counts[expected_action] += 1
        reason_counts[reason_code] += 1
        if predicted_action == expected_action:
            action_correct_total += 1
            action_correct[expected_action] += 1
            reason_correct[reason_code] += 1

        if turns:
            language_total += 1
            expected_language = row["language"]
            language_counts[expected_language] += 1
            if results[0].language.value == expected_language:
                language_correct[expected_language] += 1

        expected_fields = {
            "day_offset": gold.get("day_offset"),
            "slot": gold.get("slot"),
            "line1": gold.get("line1"),
            "landmark": gold.get("landmark"),
            "pincode": gold.get("pincode"),
        }
        for field, expected in expected_fields.items():
            if expected is None:
                continue
            field_counts[field] += 1
            candidates: list[Any] = []
            for result in results:
                if field == "day_offset" and result.extracted_date:
                    candidates.append((result.extracted_date - EVALUATION_DATE).days)
                elif field == "slot" and result.extracted_slot:
                    candidates.append(result.extracted_slot)
                elif field == "line1" and result.address_fields.line1:
                    candidates.append(result.address_fields.line1)
                elif field == "landmark" and (
                    result.landmark or result.address_fields.landmark
                ):
                    candidates.append(result.landmark or result.address_fields.landmark)
                elif field == "pincode" and result.address_fields.pincode:
                    candidates.append(result.address_fields.pincode)
            if any(_normalized(value) == _normalized(expected) for value in candidates):
                field_correct[field] += 1

        rejected_pin = gold.get("must_reject_pincode")
        if rejected_pin not in (None, False, ""):
            rejected_pincode_total += 1
            if any(result.sub_signal == "invalid_pincode" for result in results) and not any(
                _normalized(result.address_fields.pincode) == _normalized(rejected_pin)
                for result in results
                if result.address_fields.pincode
            ):
                rejected_pincode_correct += 1

    return {
        "source_records": source_count,
        "valid_records": valid_count,
        "rejected_records": source_count - valid_count,
        "rejection_reasons": dict(sorted(rejected_reasons.items())),
        "action_accuracy": {
            "correct": action_correct_total,
            "total": valid_count,
            "percent": round(100 * action_correct_total / valid_count, 2)
            if valid_count
            else None,
            "by_gold_action": {
                action: {
                    "correct": action_correct[action],
                    "total": action_counts[action],
                    "percent": round(100 * action_correct[action] / action_counts[action], 2)
                    if action_counts[action]
                    else None,
                }
                for action in sorted(action_counts)
            },
            "by_reason_code": {
                reason: {
                    "correct": reason_correct[reason],
                    "total": reason_counts[reason],
                    "percent": round(100 * reason_correct[reason] / reason_counts[reason], 2)
                    if reason_counts[reason]
                    else None,
                }
                for reason in sorted(reason_counts)
            },
        },
        "language_detection": {
            "correct": sum(language_correct.values()),
            "total": language_total,
            "percent": round(100 * sum(language_correct.values()) / language_total, 2)
            if language_total
            else None,
            "by_language": {
                language: {
                    "correct": language_correct[language],
                    "total": language_counts[language],
                    "percent": round(
                        100 * language_correct[language] / language_counts[language], 2
                    )
                    if language_counts[language]
                    else None,
                }
                for language in sorted(language_counts)
            },
        },
        "outcome_field_extraction": {
            field: {
                "exact_matches": field_correct[field],
                "expected": field_counts[field],
                "percent": round(100 * field_correct[field] / field_counts[field], 2)
                if field_counts[field]
                else None,
            }
            for field in ("day_offset", "slot", "line1", "landmark", "pincode")
            if field_counts[field]
        },
        "invalid_pincode_rejection": {
            "correct": rejected_pincode_correct,
            "expected": rejected_pincode_total,
            "percent": round(100 * rejected_pincode_correct / rejected_pincode_total, 2)
            if rejected_pincode_total
            else None,
        },
        "limitations": [
            "Deterministic local intent and entity extraction only; no LLM, TMS, messaging, or database writes.",
            "Action accuracy compares the first extracted intent with the corpus action label; it does not simulate full workflow or prove a shipment outcome.",
            "Delivery rescue rate is not measurable from this corpus because it contains no verified delivery outcome.",
        ],
    }


def evaluate_jsonl(path: str | Path) -> dict[str, Any]:
    return evaluate_rows(_read_jsonl(Path(path)))
