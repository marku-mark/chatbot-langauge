import pytest
from compare_live import compare_live, ndcg


def report(path, answer_hash):
    return {
        "mode": "live",
        "catalog_stable_before_after": True,
        "dataset_hash": "fixture",
        "catalog_fingerprint": "catalog",
        "configured_model": "gemini",
        "results": [
            {
                "id": "hil-catalog",
                "run": 1,
                "answer_hash": answer_hash,
                "language": "hil",
                "questions": ["Test"],
                "checks": {"language_turn_1": True},
                "turns": [
                    {
                        "reply_path": path,
                        "expected_reply_path": "generated",
                        "usage": {"calls": 2},
                        "state": {},
                        "message": "Synthetic reply",
                        "language": "hil",
                        "duration_ms": 100,
                    }
                ],
            }
        ],
    }


def test_comparison_rejects_pipeline_drift():
    before, after = report("fallback", "before"), report("generated", "after")

    with pytest.raises(ValueError, match="Expected a stable live run"):
        compare_live(before, after | {"pipeline_stable_before_after": False})


def test_comparison_records_reply_path_and_aggregates_two_blinded_reviews():
    key = "hil-catalog:1"
    before, after = report("fallback", "before"), report("generated", "after")
    mapping = {key: {"candidate": "a", "pair_hash": "f" * 64, "baseline_hash": "before", "candidate_hash": "after"}}
    ratings = {"factual_pass": True, "critical_failure": False, "naturalness": 4, "directness": 5, "completeness": 4}
    review = {
        "id": key,
        "pair_hash": "f" * 64,
        "language": "hil",
        "fluent_speaker": True,
        "winner": "a",
        "a": ratings,
        "b": ratings | {"naturalness": 3},
    }
    reviews = [review | {"reviewer_id": reviewer} for reviewer in ("reviewer-1", "reviewer-2")]

    result = compare_live(before, after, review_key=mapping, reviews=reviews)

    assert result["summary"]["candidate"]["all"]["path_passed"] == 1
    assert result["speaker_reviews"]["hil"]["cases_with_two_reviews"] == 1
    assert result["speaker_reviews"]["hil"]["median_scores"]["baseline_naturalness"] == 3
    assert result["speaker_reviews"]["hil"]["review_threshold_met"]
    assert not compare_live(before, after)["speaker_reviews"]["hil"]["review_threshold_met"]
    with pytest.raises(ValueError, match="stale or duplicate"):
        compare_live(before, after, review_key=mapping, reviews=[reviews[0]] * 2)
    with pytest.raises(ValueError, match="catalog_fingerprint"):
        compare_live(before, after | {"catalog_fingerprint": "different"})


def test_reviewed_ranking_counts_relevant_documents_missing_from_short_result_lists():
    pytest.importorskip("sklearn")
    turn = {"retrieval": [{"selected_ids": [2]}]}
    assert 0 < ndcg(turn, {"1": 3, "2": 1}) < 0.5
    assert ndcg(turn, {"1": 3}) is None


@pytest.mark.parametrize(
    ("outcome", "duration", "attempts", "gate"),
    [("eligible", None, 0, False), ("accepted", 54, 1, True), ("unavailable", 151, 1, False)],
)
def test_staging_comparison_reports_hint_latency_and_rejects_observe_that_applies_a_hint(
    outcome, duration, attempts, gate
):
    config = {
        "staging_comparison": True,
        "pipeline_version": "test-commit",
        "configuration": {},
        "catalog_version": "frozen-v1",
        "live_pause_ms": 0,
        "language_hint_languages": ["hil"],
    }
    baseline = report("generated", "before") | config | {"language_hint_mode": "off"}
    candidate = (
        report("generated", "after")
        | config
        | {
            "language_hint_mode": "observe",
            "language_hint_model": "hint-v1",
        }
    )
    turn = candidate["results"][0]["turns"][0]
    turn["language_hint_observation"] = {
        "outcome": outcome,
        "language": "hil" if outcome == "accepted" else None,
        "duration_ms": duration,
    }
    turn["usage"] |= {"input_tokens": 62, "output_tokens": 10}

    compared = compare_live(baseline, candidate)

    assert compared["hint_observation"]["eligible_turns"] == 1
    assert compared["hint_observation"]["attempts"] == attempts
    assert compared["hint_observation"]["p95_ms"] == duration
    assert compared["hint_observation"]["latency_gate_met"] is gate
    assert compared["hint_observation"]["observe_reply_language_changes"] == []
    assert compared["summary"]["candidate"]["all"]["p95_ms_by_reply_path"] == {"generated": 100}
    assert compared["summary"]["candidate"]["all"]["input_tokens"] == 62
    with pytest.raises(ValueError, match="pipeline_version"):
        compare_live(baseline, candidate | {"pipeline_version": "different"})
    with pytest.raises(ValueError, match="configuration"):
        compare_live(baseline, candidate | {"configuration": {"typed_claims": True}})
    with pytest.raises(ValueError, match="language_hint_languages"):
        compare_live(baseline, candidate | {"language_hint_languages": ["ceb"]})
    turn["language_hint"] = "hil"
    with pytest.raises(ValueError, match="Observe arm applied"):
        compare_live(baseline, candidate)
