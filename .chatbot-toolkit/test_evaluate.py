import json
import subprocess
import sys
from pathlib import Path

import pytest
from evaluate import compare, compare_hints, hint_review_packet, summarize

TOOLKIT = Path(__file__).resolve().parent


def run_helper(command: str, path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TOOLKIT / "evaluate.py"), command, str(path)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_starter_cases_validate() -> None:
    result = run_helper("validate", TOOLKIT / "cases.json")

    assert result.returncode == 0
    assert json.loads(result.stdout)["valid_cases"] >= 9


def test_validator_accepts_structured_multipart_expectations(tmp_path: Path) -> None:
    case = {
        "id": "parts",
        "language": "en",
        "messages": ["Compare GPUs and keyboards"],
        "parts": [{"id": "graphics", "turn": 1, "contains": ["GPU"]}],
        "expected_turns": [
            {
                "turn": 1,
                "intent": "comparison",
                "reply_path": "generated",
                "sections": [{"product_ids": [1], "constraints": {"price": {"maximum": 2500, "sort": "asc"}}}],
            }
        ],
    }
    dataset = tmp_path / "cases.json"
    dataset.write_text(json.dumps([case]), encoding="utf-8")
    assert run_helper("validate", dataset).returncode == 0
    case["expected_turns"][0]["sections"][0]["product_ids"] = [True]
    dataset.write_text(json.dumps([case]), encoding="utf-8")
    assert run_helper("validate", dataset).returncode == 2


def test_comparison_counts_hint_precision_and_requires_matching_fingerprints() -> None:
    case = {"id": "gpu", "run": 1, "language": "ceb", "human_reviewed": False}
    metadata = {"mode": "offline", "dataset_hash": "same-data", "catalog_fingerprint": "same-catalog"}
    baseline = metadata | {"results": [case | {"passed": False, "checks": {"language": False}}]}
    candidate = metadata | {
        "language_hint_model": "model-v1",
        "results": [case | {"passed": True, "checks": {"language": True}, "turns": [{"language_hint": "ceb"}]}],
    }
    result = compare(baseline, candidate)
    assert result["fixed"] == [{"id": "gpu", "run": 1, "language": "ceb"}]
    assert result["candidate"]["final_turn_hints"]["ceb"] == {"accepted": 1, "correct": 1, "precision": 1.0}
    with pytest.raises(ValueError, match="catalog_fingerprint"):
        compare(baseline, candidate | {"catalog_fingerprint": "changed"})


@pytest.mark.parametrize(
    ("changes", "error"),
    [({}, "duplicate ID"), ({"id": "second", "language": "war"}, "unsupported language")],
)
def test_invalid_cases_are_rejected(tmp_path: Path, changes: dict[str, str], error: str) -> None:
    case = {"id": "first", "language": "en", "messages": ["Where is the store?"]}
    dataset = tmp_path / "cases.json"
    dataset.write_text(json.dumps([case, case | changes]), encoding="utf-8")

    result = run_helper("validate", dataset)

    assert result.returncode == 2
    assert error in result.stderr


def test_comparison_reports_new_failed_checks_in_already_failing_cases() -> None:
    case = {"id": "mixed", "run": 1, "language": "hil", "human_reviewed": False, "passed": False}
    metadata = {"mode": "offline", "dataset_hash": "same-data", "catalog_fingerprint": "same-catalog"}
    before = metadata | {"results": [case | {"checks": {"routing": False, "language_turn_1": True}}]}
    after = metadata | {"results": [case | {"checks": {"routing": False, "language_turn_1": False}}]}

    result = compare(before, after)

    assert result["regressions"] == []
    assert result["regressed_checks"] == [{"id": "mixed", "run": 1, "language": "hil", "checks": ["language_turn_1"]}]


def test_hint_coverage_counts_unique_labeled_turns_across_runs() -> None:
    case = {
        "id": "mixed",
        "run": 1,
        "language": "en",
        "human_reviewed": False,
        "passed": True,
        "checks": {"language": True},
        "turns": [
            {"expected_language": "hil", "language_hint": "hil"},
            {"expected_language": "hil", "language_hint": None},
            {"expected_language": "en", "language_hint": "hil"},
        ],
    }

    result = summarize({"mode": "offline", "language_hint_model": "test", "results": [case, case | {"run": 2}]})

    assert result["labeled_turn_hints"]["hil"] == {
        "labeled": 2,
        "accepted": 2,
        "correct": 1,
        "with_hint": 1,
        "precision": 0.5,
        "coverage": 0.5,
    }


def test_hint_gate_requires_reviewed_labels_and_gains_over_both_baselines() -> None:
    def report(model, answers):
        results = []
        for expected, actual in zip(("en", "tl", "ceb", "hil"), answers, strict=True):
            results.append(
                {
                    "id": expected,
                    "run": 1,
                    "language": expected,
                    "questions": [f"Synthetic {expected} question"],
                    "checks": {"language_turn_1": expected == actual},
                    "passed": expected == actual,
                    "human_reviewed": False,
                    "turns": [{"expected_language": expected, "language": actual, "language_hint": None}],
                }
            )
        return {
            "mode": "offline",
            "split": "held_out",
            "pipeline_version": "pipeline",
            "catalog_fingerprint": "catalog",
            "dataset_hash": "dataset",
            "language_hint_model": model,
            "results": results,
        }

    off = report(None, ("en", "en", "ceb", "en"))
    reference = report("current", ("en", "tl", "ceb", "en"))
    candidate = report("candidate", ("en", "tl", "ceb", "hil"))
    review_packet = hint_review_packet(off)
    reviews = {
        key: row | {"reviewer_id": "fixture-reviewer", "confirmed": True, "protected_preference": key == "en:1"}
        for key, row in review_packet.items()
    }
    assert compare_hints(off, reference, candidate, reviews)["ready_for_observe"]
    assert not compare_hints(off, reference, candidate, {})["ready_for_observe"]
    regressions = compare_hints(off, reference, report("candidate", ("tl", "tl", "ceb", "hil")), reviews)
    assert "explicit_preference_overridden" in regressions["blockers"]
    assert "accuracy_did_not_beat_both_baselines" in regressions["blockers"]
    with pytest.raises(ValueError, match="Stale language label review"):
        compare_hints(off, reference, candidate, {"en:1": {"label_sha256": "outdated"}})


def test_offline_summary_retains_failed_checks_and_review_counts(tmp_path: Path) -> None:
    first = {"id": "case", "run": 1, "language": "hil", "passed": True, "human_reviewed": True}
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(
            {
                "mode": "offline",
                "results": [
                    first | {"checks": {"language": True}},
                    first | {"run": 2, "passed": False, "human_reviewed": False, "checks": {"language": False}},
                ],
            }
        ),
        encoding="utf-8-sig",
    )

    result = run_helper("summarize", report)

    assert result.returncode == 0
    assert json.loads(result.stdout) == {
        "mode": "offline",
        "fingerprints": {
            "catalog_fingerprint": None,
            "dataset_hash": None,
            "language_hint_model": None,
            "pipeline_version": None,
        },
        "languages": {"hil": {"runs": 2, "passed": 1, "human_reviewed": 1}},
        "failures": [{"id": "case", "run": 2, "language": "hil", "checks": ["language"]}],
    }


def test_hint_release_cohort_counts_unique_reviewed_turns_and_cross_language_errors() -> None:
    from evaluate import compare_hints, hint_review_packet

    def report(model, correct_turns, wrong_language_hints):
        results = []
        for run in (1, 2):
            for index in range(33):
                expected = "ceb" if index < 30 else "en"
                reply = "ceb" if index < correct_turns else "en"
                hint = (
                    "ceb"
                    if model is not None and (index < correct_turns or 30 <= index < 30 + wrong_language_hints)
                    else None
                )
                results.append(
                    {
                        "id": f"fixture-{index}",
                        "run": run,
                        "questions": [f"Synthetic case {index}"],
                        "language": expected,
                        "checks": {"language": reply == expected},
                        "passed": reply == expected,
                        "human_reviewed": False,
                        "turns": [
                            {
                                "expected_language": expected,
                                "language": reply,
                                "language_hint": hint,
                                "language_hint_observation": None if index == 32 else {"outcome": "eligible"},
                            }
                        ],
                    }
                )
        return {
            "mode": "offline",
            "split": "held_out",
            "pipeline_version": "pipeline",
            "catalog_fingerprint": "catalog",
            "dataset_hash": "dataset",
            "language_hint_model": model,
            "results": results,
        }

    baseline = report(None, 18, 0)
    reference = report("reference", 19, 0)
    candidate = report("candidate", 20, 1)
    reviews = {
        key: row | {"reviewer_id": "fixture", "confirmed": True, "protected_preference": key == "fixture-32:1"}
        for key, row in hint_review_packet(baseline).items()
    }
    cohort = compare_hints(baseline, reference, candidate, reviews)["language_cohorts"]["ceb"]

    assert cohort["eligible_turns"] == 30
    assert cohort["accepted_hints"] == 21
    assert cohort["hint_precision"] == pytest.approx(20 / 21)
    assert cohort["reply_accuracy_gain"] == pytest.approx(2 / 30)
    assert cohort["ready_for_staging"]
    low_precision = compare_hints(baseline, reference, report("candidate", 20, 2), reviews)
    assert not low_precision["language_cohorts"]["ceb"]["ready_for_staging"]


@pytest.mark.parametrize(
    "payload",
    ['{"mode":"offline","results":[{}]}', '{"mode":"live","results":[]}', "not JSON"],
)
def test_malformed_or_live_report_is_rejected(tmp_path: Path, payload: str) -> None:
    report = tmp_path / "report.json"
    report.write_text(payload, encoding="utf-8")

    result = run_helper("summarize", report)

    assert result.returncode == 2
    assert not result.stdout
