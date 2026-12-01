"""Compare paired public Laravel evaluations and optional blinded speaker ratings."""

import argparse
import json
import re
from collections import Counter, defaultdict
from math import ceil
from pathlib import Path
from statistics import median

DIMENSIONS = ("naturalness", "directness", "completeness")
PATHS = {"generated", "deterministic", "fallback"}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def index(report: dict) -> dict:
    rows = {}
    for case in report["results"]:
        key = f"{case['id']}:{case['run']}"
        require(key not in rows and bool(case["turns"]), f"Duplicate or empty report case: {key}.")
        rows[key] = case
    return rows


def ndcg(turn: dict, grades: dict) -> float | None:
    from sklearn.metrics import ndcg_score

    ranked = list(dict.fromkeys(str(pid) for row in turn["retrieval"] for pid in row["selected_ids"]))[:5]
    require(
        all(
            re.fullmatch(r"[1-9][0-9]*", pid) and type(value) is int and 0 <= value <= 3
            for pid, value in grades.items()
        ),
        "Relevance grades require positive product IDs and integer values between 0 and 3.",
    )
    if not set(ranked).issubset(grades) or not any(grades.values()):
        return None
    tail = [value for pid, value in grades.items() if pid not in ranked]
    padding = 5 - len(ranked)
    relevance = [grades[pid] for pid in ranked] + [0] * padding + tail
    return float(ndcg_score([relevance], [list(range(len(relevance), 0, -1))], k=5))


def review_summary(before: dict, after: dict, review_key: dict, reviews: list) -> dict:
    counts = defaultdict(Counter)
    ratings = defaultdict(lambda: defaultdict(list))
    reviewers = defaultdict(set)
    for review in reviews:
        key, reviewer = review["id"], review["reviewer_id"]
        mapping = review_key[key]
        language = after[key]["language"]
        label = mapping["candidate"]
        require(label in ("a", "b") and review["winner"] in ("a", "b", "tie"), f"Invalid review choice: {key}.")
        require(
            review["language"] == language
            and review["fluent_speaker"] is True
            and bool(re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", reviewer))
            and reviewer not in reviewers[key]
            and bool(re.fullmatch(r"[a-f0-9]{64}", mapping["pair_hash"]))
            and review["pair_hash"] == mapping["pair_hash"]
            and mapping["baseline_hash"] == before[key]["answer_hash"]
            and mapping["candidate_hash"] == after[key]["answer_hash"],
            f"Invalid, stale or duplicate speaker review: {key}.",
        )
        reviewers[key].add(reviewer)
        counts[language][{"tie": "ties", label: "wins"}.get(review["winner"], "losses")] += 1
        for side, report_label in ((label, "candidate"), ("b" if label == "a" else "a", "baseline")):
            scored = review[side]
            require(
                type(scored["factual_pass"]) is bool and type(scored["critical_failure"]) is bool, "Invalid review."
            )
            counts[language][f"{report_label}_factual_failures"] += int(not scored["factual_pass"])
            counts[language][f"{report_label}_critical_failures"] += int(scored["critical_failure"])
            for dimension in DIMENSIONS:
                score = scored[dimension]
                require(type(score) is int and 1 <= score <= 5, f"Invalid {dimension} score: {key}.")
                ratings[language][f"{report_label}_{dimension}"].append(score)

    result = {}
    for language in sorted({row["language"] for row in after.values()}):
        keys = [key for key in after if after[key]["language"] == language]
        twice_reviewed = sum(len(reviewers[key]) >= 2 for key in keys)
        votes = counts[language]
        medians = {metric: median(values) for metric, values in ratings[language].items()}
        result[language] = {
            "cases": len(keys),
            "cases_with_two_reviews": twice_reviewed,
            "reviewer_votes": dict(votes),
            "median_scores": medians,
            "review_threshold_met": (
                twice_reviewed == len(keys)
                and votes["candidate_critical_failures"] == 0
                and votes["wins"] > votes["losses"]
                and all(medians.get(f"candidate_{dimension}", 0) >= 4 for dimension in DIMENSIONS)
            ),
        }
    return result


def compare_live(baseline: dict, candidate: dict, *, review_key=None, reviews=None, relevance=None) -> dict:
    for field in ("dataset_hash", "catalog_fingerprint", "configured_model"):
        require(isinstance(baseline[field], str) and baseline[field] == candidate[field], f"Reports differ on {field}.")
    for report in (baseline, candidate):
        require(
            report["mode"] == "live"
            and report["catalog_stable_before_after"] is True
            and report.get("pipeline_stable_before_after", True) is True,
            "Expected a stable live run.",
        )
    staging = baseline.get("staging_comparison") is True
    require(staging == (candidate.get("staging_comparison") is True), "Both reports must use the same staging mode.")
    if staging:
        for field in ("pipeline_version", "configuration", "catalog_version", "live_pause_ms"):
            require(field in baseline and baseline[field] == candidate.get(field), f"Reports differ on {field}.")
        require(
            baseline.get("language_hint_languages") == candidate.get("language_hint_languages"),
            "Reports differ on language_hint_languages.",
        )
        require(
            baseline.get("language_hint_mode") == "off"
            and candidate.get("language_hint_mode") in ("observe", "enabled")
            and bool(candidate.get("language_hint_model")),
            "Expected an off baseline and a versioned observe or enabled candidate.",
        )
    before, after = index(baseline), index(candidate)
    require(before.keys() == after.keys() and bool(before), "Reports must share the same case/run pairs.")
    summary = defaultdict(lambda: defaultdict(Counter))
    durations = defaultdict(list)
    hint_durations = []
    hint_outcomes = Counter()
    observe_reply_language_changes = []
    changes = []
    for key, second in after.items():
        first = before[key]
        language = second["language"]
        require(
            first["language"] == language
            and first["questions"] == second["questions"]
            and len(first["turns"]) == len(second["turns"]),
            f"Report turns differ: {key}.",
        )
        for turn, (a, b) in enumerate(zip(first["turns"], second["turns"], strict=True), 1):
            expected = a.get("expected_reply_path")
            require(expected == b.get("expected_reply_path"), f"Reply paths use different expectations: {key}.")
            if staging:
                observation = b.get("language_hint_observation")
                if observation is not None:
                    outcome = observation["outcome"]
                    hint_outcomes[outcome] += 1
                    duration = observation["duration_ms"]
                    if outcome == "eligible":
                        require(duration is None, f"An unattempted hint has timing: {key}.")
                    else:
                        require(
                            outcome in {"accepted", "abstained", "language_disabled", "unavailable"},
                            f"Unknown hint outcome: {key}.",
                        )
                        require(type(duration) is int and duration >= 0, f"Invalid hint latency: {key}.")
                        hint_durations.append(duration)
                if candidate["language_hint_mode"] == "observe":
                    require(b.get("language_hint") is None, f"Observe arm applied a hint: {key}.")
                    if a["language"] != b["language"]:
                        observe_reply_language_changes.append(f"{key}:{turn}")
            feature = a["state"].get("intent") or b["state"].get("intent") or key.rsplit("-", 1)[-1].split(":")[0]
            grades = (relevance or {}).get(f"{key}:{turn}")
            for side, data in (("baseline", a), ("candidate", b)):
                path = data["reply_path"]
                require(path in PATHS, f"Unknown reply path: {key}.")
                cohorts = ("all", f"{language}/{feature}", f"{language}/all")
                score = ndcg(data, grades) if grades is not None else None
                for cohort in cohorts:
                    bucket = summary[side][cohort]
                    bucket["turns"] += 1
                    bucket[path] += 1
                    bucket["provider_calls"] += data["usage"]["calls"]
                    bucket["input_tokens"] += data["usage"].get("input_tokens", 0)
                    bucket["output_tokens"] += data["usage"].get("output_tokens", 0)
                    bucket["duration_ms"] += data["duration_ms"]
                    durations[side, cohort, path].append(data["duration_ms"])
                    if expected is not None:
                        bucket["path_checks"] += 1
                        bucket["path_passed"] += int(path == expected)
                    if score is not None:
                        bucket["ndcg_sum"] += score
                        bucket["ndcg_turns"] += 1
                checks = (first if side == "baseline" else second)["checks"]
                language_pass = checks.get(f"language_turn_{turn}")
                if language_pass is None and turn == len(second["turns"]):
                    language_pass = checks.get("language")
                if language_pass is not None:
                    for cohort in cohorts:
                        bucket = summary[side][cohort]
                        bucket["language_checks"] += 1
                        bucket["language_errors"] += int(language_pass is False)
            if (a["reply_path"], a["language"], a["message"]) != (b["reply_path"], b["language"], b["message"]):
                changes.append(
                    {
                        "id": key,
                        "turn": turn,
                        "language": language,
                        "baseline_path": a["reply_path"],
                        "candidate_path": b["reply_path"],
                        "expected_path": expected,
                    }
                )
    for side, buckets in summary.items():
        for cohort, row in buckets.items():
            row["mean_duration_ms"] = round(row.pop("duration_ms") / row["turns"], 1)
            row["ndcg_at_5"] = row.pop("ndcg_sum", 0) / row["ndcg_turns"] if row["ndcg_turns"] else None
            row["p95_ms_by_reply_path"] = {
                path: sorted(samples)[ceil(0.95 * len(samples)) - 1]
                for path in sorted(PATHS)
                if (samples := durations[side, cohort, path])
            }
    hint_p95 = sorted(hint_durations)[ceil(0.95 * len(hint_durations)) - 1] if hint_durations else None
    return {
        "model": candidate["configured_model"],
        "dataset_hash": candidate["dataset_hash"],
        "catalog_fingerprint": candidate["catalog_fingerprint"],
        "summary": summary,
        "changed_turns": changes,
        "speaker_reviews": review_summary(before, after, review_key or {}, reviews or []),
        "hint_observation": {
            "model": candidate.get("language_hint_model"),
            "mode": candidate.get("language_hint_mode"),
            "eligible_turns": sum(hint_outcomes.values()),
            "attempts": len(hint_durations),
            "outcomes": dict(hint_outcomes),
            "p95_ms": hint_p95,
            "latency_gate_met": (
                hint_p95 is not None and hint_p95 <= 150 and len(hint_durations) > hint_outcomes["unavailable"]
            ),
            "observe_reply_language_changes": observe_reply_language_changes,
        }
        if staging
        else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--review-key", type=Path)
    parser.add_argument("--reviews", type=Path)
    parser.add_argument("--relevance", type=Path)
    args = parser.parse_args()

    def read(path: Path) -> dict | list:
        return json.loads(path.read_text(encoding="utf-8-sig"))

    try:
        require(bool(args.reviews) == bool(args.review_key), "Provide both --reviews and --review-key.")
        result = compare_live(
            read(args.baseline),
            read(args.candidate),
            review_key=read(args.review_key) if args.review_key else None,
            reviews=read(args.reviews) if args.reviews else None,
            relevance=read(args.relevance) if args.relevance else None,
        )
    except (OSError, KeyError, TypeError, ValueError, ImportError) as error:
        parser.exit(2, f"Cannot compare evaluations: {error}\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
