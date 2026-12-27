from app.services.corpus_evaluation import evaluate_rows


def test_evaluator_scores_gold_action_date_slot_and_language_without_side_effects():
    report = evaluate_rows(
        [
            {
                "reason_code": "CUSTOMER_UNAVAILABLE",
                "language": "en",
                "customer_turns": ["Tomorrow morning, please."],
                "gold": {
                    "action": "reattempt",
                    "day_offset": 1,
                    "slot": "morning",
                },
            }
        ]
    )

    assert report["source_records"] == 1
    assert report["valid_records"] == 1
    assert report["action_accuracy"]["percent"] == 100.0
    assert report["language_detection"]["percent"] == 100.0
    assert report["outcome_field_extraction"]["day_offset"]["exact_matches"] == 1
    assert report["outcome_field_extraction"]["slot"]["exact_matches"] == 1


def test_evaluator_reports_invalid_records_without_echoing_input():
    report = evaluate_rows(
        [
            {
                "reason_code": "UNSUPPORTED_REASON",
                "language": "en",
                "customer_turns": ["private input"],
                "gold": {"action": "reattempt"},
            }
        ]
    )

    assert report["source_records"] == 1
    assert report["valid_records"] == 0
    assert report["rejected_records"] == 1
    assert report["rejection_reasons"] == {"unsupported_reason_code": 1}


def test_evaluator_scores_explicit_invalid_pincode_rejection():
    report = evaluate_rows(
        [
            {
                "reason_code": "ADDRESS_ISSUE",
                "language": "en",
                "customer_turns": [
                    "Please use Flat 4 Main Road near Central Market, pincode 12345."
                ],
                "gold": {
                    "action": "address_update",
                    "must_reject_pincode": "12345",
                },
            }
        ]
    )

    assert report["invalid_pincode_rejection"] == {
        "correct": 1,
        "expected": 1,
        "percent": 100.0,
    }
