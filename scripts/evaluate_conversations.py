"""Run the local gold conversation corpus through deterministic extraction only."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.corpus_evaluation import evaluate_jsonl  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=ROOT / "data" / "sample_conversations.jsonl",
        help="Path to the local JSONL gold corpus.",
    )
    parser.add_argument("--json", action="store_true", help="Print aggregate results as JSON.")
    parser.add_argument(
        "--min-action-accuracy",
        type=float,
        default=85.0,
        help="Fail if action accuracy falls below this percentage (default: 85).",
    )
    parser.add_argument(
        "--min-language-accuracy",
        type=float,
        default=90.0,
        help="Fail if first-turn language detection falls below this percentage (default: 90).",
    )
    args = parser.parse_args()
    if not 0 <= args.min_action_accuracy <= 100:
        parser.error("--min-action-accuracy must be from 0 to 100")
    if not 0 <= args.min_language_accuracy <= 100:
        parser.error("--min-language-accuracy must be from 0 to 100")

    report = evaluate_jsonl(args.dataset)
    action_percent = report["action_accuracy"]["percent"]
    language_percent = report["language_detection"]["percent"]
    report["quality_gate"] = {
        "minimum_action_accuracy": args.min_action_accuracy,
        "minimum_language_accuracy": args.min_language_accuracy,
        "scope": "Action and first-turn language only; entity-extraction results are reported separately.",
        "passed": (
            action_percent is not None
            and language_percent is not None
            and action_percent >= args.min_action_accuracy
            and language_percent >= args.min_language_accuracy
            and report["rejected_records"] == 0
        ),
    }

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"Source records: {report['source_records']}")
        print(f"Valid / rejected: {report['valid_records']} / {report['rejected_records']}")
        print(
            "Action accuracy: "
            f"{report['action_accuracy']['correct']}/{report['action_accuracy']['total']} "
            f"({action_percent}%)"
        )
        print(
            "First-turn language detection: "
            f"{report['language_detection']['correct']}/"
            f"{report['language_detection']['total']} ({language_percent}%)"
        )
        print("Gold-label action accuracy by class:")
        for action, values in report["action_accuracy"]["by_gold_action"].items():
            print(f"  {action}: {values['correct']}/{values['total']} ({values['percent']}%)")
        print("Entity extraction (exact normalized field match):")
        for field, values in report["outcome_field_extraction"].items():
            print(f"  {field}: {values['exact_matches']}/{values['expected']} ({values['percent']}%)")
        invalid_pin = report["invalid_pincode_rejection"]
        print(
            "Invalid pincode rejection: "
            f"{invalid_pin['correct']}/{invalid_pin['expected']} ({invalid_pin['percent']}%)"
        )
        print(
            "Action/language quality gate: "
            + ("PASS" if report["quality_gate"]["passed"] else "FAIL")
        )
        for limitation in report["limitations"]:
            print("Limitation: " + limitation)

    return 0 if report["quality_gate"]["passed"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print(f"Evaluation failed: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
