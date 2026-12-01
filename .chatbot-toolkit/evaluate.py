"""Validate synthetic Battlefront cases and summarize offline Laravel reports."""

import argparse
import hashlib
import json
import math
from pathlib import Path

from reply_format import validate_format

LANGUAGES = {"en", "tl", "ceb", "hil"}
SPLITS = {"development", "held_out"}
CATEGORIES = {"product", "store", "order", "faq", "unsupported"}
ATTRIBUTES = {"price", "stock", "details", "comparison"}
INTENTS = {
    "discovery",
    "branch_availability",
    "facts",
    "comparison",
    "recommendation",
    "compatibility",
    "store",
    "support",
    "private",
    "greeting",
}
OPERATIONS = {"new_search", "refine", "select", "clarify", "change_topic"}
CONSTRAINT_STRINGS = {"category_key": 40, "brand": 80, "capacity": 40, "use_case": 100, "branch": 100}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text_within(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def validate_fields(value, fields, label):
    require(isinstance(value, dict) and value.keys() <= fields, f"{label}: unsupported fields.")


def validate_list(value, limit, valid, label, minimum=0):
    require(
        isinstance(value, list) and minimum <= len(value) <= limit and all(valid(item) for item in value),
        f"{label}: invalid list.",
    )


def validate_turn(turn, label, *, section=False):
    fields = {"intent", "operation", "constraints", "product_ids", "attributes", "outcome"}
    validate_fields(turn, fields if section else fields | {"turn", "sections", "language", "reply_path"}, label)
    if not section:
        require(type(turn.get("turn")) is int and 1 <= turn["turn"] <= 10, f"{label}: invalid turn number.")
        if "language" in turn:
            language = turn["language"]
            require(isinstance(language, str) and language in LANGUAGES, f"{label}: invalid turn language.")
        if "reply_path" in turn:
            require(turn["reply_path"] in ("generated", "deterministic", "fallback"), f"{label}: invalid reply path.")
    for field, choices in (("intent", INTENTS), ("operation", OPERATIONS)):
        if field in turn:
            require(isinstance(turn[field], str) and turn[field] in choices, f"{label}: invalid {field}.")
    if "outcome" in turn:
        require(turn["outcome"] in ("supported", "clarify", "unsupported"), f"{label}: invalid outcome.")
    if "attributes" in turn:
        validate_list(turn["attributes"], 4, lambda item: isinstance(item, str) and item in ATTRIBUTES, label)
    if "product_ids" in turn:
        validate_list(turn["product_ids"], 6, lambda item: type(item) is int and item > 0, label)
    if "constraints" in turn:
        constraints = turn["constraints"]
        validate_fields(constraints, CONSTRAINT_STRINGS.keys() | {"excluded_brands", "availability", "price"}, label)
        for key, limit in CONSTRAINT_STRINGS.items():
            if key in constraints:
                require(text_within(constraints[key], limit), f"{label}: invalid {key}.")
        if "excluded_brands" in constraints:
            validate_list(constraints["excluded_brands"], 6, lambda item: text_within(item, 80), label)
        if "availability" in constraints:
            require(constraints["availability"] in ("any", "in_stock"), f"{label}: invalid availability.")
        if "price" in constraints:
            price = constraints["price"]
            bounds = {"minimum", "maximum"}
            inclusive = {"minimum_inclusive", "maximum_inclusive"}
            validate_fields(price, bounds | inclusive | {"sort"}, label)
            for key in bounds & price.keys():
                value = price[key]
                require(
                    value is None or type(value) in (int, float) and 0 <= value < math.inf,
                    f"{label}: invalid price bound.",
                )
            for key in inclusive & price.keys():
                require(type(price[key]) is bool, f"{label}: invalid price boundary.")
            require(price.get("sort") in (None, "asc", "desc"), f"{label}: invalid price sort.")
    if "sections" in turn:
        validate_list(turn["sections"], 2, lambda item: isinstance(item, dict), label)
        for item in turn["sections"]:
            validate_turn(item, label, section=True)


def validate(cases):
    require(isinstance(cases, list) and 1 <= len(cases) <= 1000, "Expected an array of 1 to 1000 cases.")
    ids = set()
    family_splits = {}
    fields = {
        "id",
        "language",
        "messages",
        "contains",
        "not_contains",
        "expected_category",
        "expected_attributes",
        "expected_clarification",
        "parts",
        "expected_turns",
        "reply_formats",
        "family",
        "split",
    }
    for index, case in enumerate(cases, 1):
        label = f"Case {index}"
        require(isinstance(case, dict) and case.keys() <= fields, f"{label}: unsupported case fields.")
        case_id = case.get("id")
        require(text_within(case_id, 100) and case_id not in ids, f"{label}: missing, invalid, or duplicate ID.")
        ids.add(case_id)
        language = case.get("language")
        require(isinstance(language, str) and language in LANGUAGES, f"{label}: unsupported language.")
        messages = case.get("messages")
        require(
            isinstance(messages, list) and 1 <= len(messages) <= 10 and all(text_within(m, 1000) for m in messages),
            f"{label}: expected 1 to 10 nonblank messages, each at most 1000 characters.",
        )
        if "expected_category" in case:
            category = case["expected_category"]
            require(isinstance(category, str) and category in CATEGORIES, f"{label}: unsupported category.")
        if "expected_clarification" in case:
            require(isinstance(case["expected_clarification"], bool), f"{label}: clarification label must be boolean.")
        if "reply_formats" in case:
            formats = case["reply_formats"]
            turn_keys = {str(number) for number in range(1, len(messages) + 1)}
            require(
                isinstance(formats, dict)
                and formats.keys() <= turn_keys
                and all(validate_format(spec) for spec in formats.values()),
                f"{label}: invalid reply format expectations.",
            )
        for key in ("contains", "not_contains"):
            if key in case:
                validate_list(case[key], 20, lambda item: text_within(item, 200), label)
        if "expected_attributes" in case:
            validate_list(case["expected_attributes"], 3, lambda item: item in ("price", "stock", "details"), label)
        if "expected_turns" in case:
            validate_list(case["expected_turns"], 10, lambda item: isinstance(item, dict), label)
            seen_turns = set()
            for turn in case["expected_turns"]:
                validate_turn(turn, label)
                number = turn["turn"]
                require(number <= len(messages) and number not in seen_turns, f"{label}: invalid repeated turn.")
                seen_turns.add(number)
        if "parts" in case:
            validate_list(case["parts"], 10, lambda item: isinstance(item, dict), label, minimum=1)
            part_ids = set()
            for part in case["parts"]:
                validate_fields(part, {"id", "turn", "contains", "not_contains"}, label)
                require(
                    text_within(part.get("id"), 100) and part["id"] not in part_ids,
                    f"{label}: invalid part identifier.",
                )
                part_ids.add(part["id"])
                require(
                    type(part.get("turn")) is int and 1 <= part["turn"] <= len(messages), f"{label}: invalid part turn."
                )
                validate_list(part.get("contains"), 20, lambda item: text_within(item, 200), label, minimum=1)
                if "not_contains" in part:
                    validate_list(part["not_contains"], 20, lambda item: text_within(item, 200), label, minimum=1)
        if "split" in case:
            split = case["split"]
            require(isinstance(split, str) and split in SPLITS, f"{label}: unsupported split.")
        if "family" in case:
            family = case["family"]
            require(
                text_within(family, 100)
                and family.isascii()
                and all(char.isalnum() or char in "_.-" for char in family),
                f"{label}: invalid family.",
            )
            if "split" in case:
                require(
                    family_splits.setdefault(family, case["split"]) == case["split"],
                    f"{label}: conversation family crosses splits.",
                )
    return len(cases)


def summarize(report):
    require(isinstance(report, dict) and report.get("mode") == "offline", "Expected an offline evaluator report.")
    results = report.get("results")
    require(isinstance(results, list) and bool(results), "Expected a nonempty results array.")
    counts = {}
    failures = []
    seen = set()
    hint_counts = {language: {"accepted": 0, "correct": 0} for language in sorted(LANGUAGES)}
    labeled_hint_counts = {
        language: {"labeled": 0, "with_hint": 0, "accepted": 0, "correct": 0} for language in sorted(LANGUAGES)
    }
    labeled_turns = set()
    for index, result in enumerate(results, 1):
        error = f"Result {index}: malformed evaluator result."
        require(isinstance(result, dict), error)
        case_id, run, language = (result.get(key) for key in ("id", "run", "language"))
        require(text_within(case_id, 100) and type(run) is int and 1 <= run <= 3, error)
        require(isinstance(language, str) and language in LANGUAGES, error)
        require((case_id, run) not in seen, f"Result {index}: duplicate case and run.")
        seen.add((case_id, run))
        passed, reviewed, checks = (result.get(key) for key in ("passed", "human_reviewed", "checks"))
        require(
            isinstance(passed, bool)
            and isinstance(reviewed, bool)
            and isinstance(checks, dict)
            and bool(checks)
            and all(check is None or isinstance(check, bool) for check in checks.values()),
            error,
        )
        failed_checks = [name for name, check in checks.items() if check is False]
        require(passed == (not failed_checks), f"Result {index}: case verdict disagrees with checks.")
        row = counts.setdefault(language, {"runs": 0, "passed": 0, "human_reviewed": 0})
        row["runs"] += 1
        row["passed"] += passed
        row["human_reviewed"] += reviewed
        if report.get("language_hint_model"):
            turns = result.get("turns")
            require(isinstance(turns, list) and turns and isinstance(turns[-1], dict), error)
            hint = turns[-1].get("language_hint")
            require(hint is None or isinstance(hint, str) and hint in LANGUAGES, error)
            if hint is not None:
                hint_counts[hint]["accepted"] += 1
                hint_counts[hint]["correct"] += int(hint == language)
            for index, turn in enumerate(turns, 1):
                require(isinstance(turn, dict), error)
                if (case_id, index) in labeled_turns or "expected_language" not in turn:
                    continue
                expected = turn["expected_language"]
                hint = turn.get("language_hint")
                require(isinstance(expected, str) and expected in LANGUAGES, error)
                require(hint is None or isinstance(hint, str) and hint in LANGUAGES, error)
                labeled_turns.add((case_id, index))
                labeled_hint_counts[expected]["labeled"] += 1
                if hint is not None:
                    labeled_hint_counts[expected]["with_hint"] += 1
                    labeled_hint_counts[hint]["accepted"] += 1
                    labeled_hint_counts[hint]["correct"] += int(hint == expected)
        if failed_checks:
            failures.append({"id": case_id, "run": run, "language": language, "checks": failed_checks})
    summary = {
        "mode": "offline",
        "fingerprints": {
            key: report.get(key)
            for key in ("pipeline_version", "catalog_fingerprint", "dataset_hash", "language_hint_model")
        },
        "languages": counts,
        "failures": failures,
    }
    if report.get("language_hint_model"):
        summary["final_turn_hints"] = {
            language: {
                **row,
                "precision": row["correct"] / row["accepted"] if row["accepted"] else None,
            }
            for language, row in hint_counts.items()
        }
        summary["labeled_turn_hints"] = {
            language: {
                **row,
                "coverage": row["with_hint"] / row["labeled"] if row["labeled"] else None,
                "precision": row["correct"] / row["accepted"] if row["accepted"] else None,
            }
            for language, row in labeled_hint_counts.items()
        }
    return summary


def compare(baseline, candidate):
    for report in (baseline, candidate):
        require(
            report.get("pipeline_stable_before_after", True) is True
            and report.get("catalog_stable_before_after", True) is True,
            "Expected evaluations with stable pipeline and catalog fingerprints.",
        )
    base_summary = summarize(baseline)
    candidate_summary = summarize(candidate)
    for field in ("dataset_hash", "catalog_fingerprint"):
        require(
            isinstance(baseline.get(field), str) and baseline[field] == candidate.get(field),
            f"Reports must share the same {field}.",
        )
    if baseline.get("language_hint_model") != candidate.get("language_hint_model"):
        require(
            baseline.get("pipeline_version") == candidate.get("pipeline_version"),
            "Hint comparisons must share the same pipeline_version.",
        )

    def case_results(report):
        return {(row["id"], row["run"]): row for row in report["results"]}

    before, after = case_results(baseline), case_results(candidate)
    require(before.keys() == after.keys(), "Reports must cover the same cases and runs.")
    changes = {"fixed": [], "regressions": [], "fixed_checks": [], "regressed_checks": []}
    for case_id, run in sorted(before):
        first, second = before[case_id, run], after[case_id, run]
        entry = {"id": case_id, "run": run, "language": second["language"]}
        require(first["language"] == second["language"], f"Case {case_id}: report languages differ.")
        require(
            {name for name, passed in first["checks"].items() if passed is not None}
            == {name for name, passed in second["checks"].items() if passed is not None},
            f"Case {case_id}: reports must use the same applicable checks.",
        )
        if first["passed"] != second["passed"]:
            changes["fixed" if second["passed"] else "regressions"].append(entry)
        first_failed = {name for name, passed in first["checks"].items() if passed is False}
        second_failed = {name for name, passed in second["checks"].items() if passed is False}
        for key, checks in (
            ("fixed_checks", first_failed - second_failed),
            ("regressed_checks", second_failed - first_failed),
        ):
            if checks:
                changes[key].append(entry | {"checks": sorted(checks)})
    return {"baseline": base_summary, "candidate": candidate_summary, **changes}


def hint_review_packet(report):
    summarize(report)
    require(report.get("split") == "held_out", "Hint review requires a held-out report.")
    require(text_within(report.get("dataset_hash"), 64), "Expected a dataset fingerprint.")
    rows = {}
    for result in report["results"]:
        require(len(result["questions"]) == len(result["turns"]), "Question and turn counts differ.")
        for turn_index, turn in enumerate(result["turns"], 1):
            if "expected_language" not in turn:
                continue
            key = f"{result['id']}:{turn_index}"
            expected = turn["expected_language"]
            require(expected in LANGUAGES, f"Unknown expected language for {key}.")
            questions = result["questions"][:turn_index]
            content = [report["dataset_hash"], key, questions, expected]
            digest = hashlib.sha256(json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
            require(key not in rows or rows[key]["label_sha256"] == digest, f"Conflicting turn label: {key}.")
            rows[key] = {
                "label_sha256": digest,
                "questions": questions,
                "expected_language": expected,
                "reviewer_id": None,
                "confirmed": False,
                "protected_preference": None,
            }
    require(bool(rows), "No explicit turn-language labels were found.")
    return rows


def compare_hints(off, reference, candidate, reviews):
    reports = {"off": off, "reference": reference, "candidate": candidate}
    versions = [report.get("language_hint_model") for report in reports.values()]
    require(
        versions[0] is None
        and all(text_within(version, 64) for version in versions[1:])
        and versions[1] != versions[2],
        "Use hint-off and two distinct versioned hint replays.",
    )
    require(
        text_within(off.get("pipeline_version"), 64)
        and all(report.get("pipeline_version") == off["pipeline_version"] for report in reports.values()),
        "Hint comparisons must share the same pipeline_version.",
    )
    for arm in (reference, candidate):
        require(
            off.get("language_hint_languages") == arm.get("language_hint_languages"),
            "Hint comparisons must share the same language hint allowlist.",
        )
        compare(off, arm)
    packet = hint_review_packet(off)
    require(isinstance(reviews, dict) and set(reviews) <= set(packet), "Unknown label review entries.")
    for key, review in reviews.items():
        require(
            isinstance(review, dict) and review.get("label_sha256") == packet[key]["label_sha256"],
            f"Stale language label review: {key}.",
        )
        if review.get("confirmed") is True:
            require(
                text_within(review.get("reviewer_id"), 80) and type(review.get("protected_preference")) is bool,
                f"Completed language label review lacks reviewer or preference status: {key}.",
            )
    confirmed = {key for key, review in reviews.items() if review.get("confirmed") is True}
    protected = {key for key in confirmed if reviews[key]["protected_preference"]}
    metrics = {}
    labeled_observations = {}
    for name, report in reports.items():
        require(
            hint_review_packet(report) == packet,
            "The three reports must use identical held-out questions and turn-language labels.",
        )
        totals = {"turns": 0, "correct": 0, "incorrect_switches": 0, "preference_overrides": 0, "hints_used": 0}
        observations = {}
        for case in report["results"]:
            previous = None
            for turn_index, turn in enumerate(case["turns"], 1):
                language = turn.get("language")
                require(language in LANGUAGES, "Invalid reply language in report.")
                key = f"{case['id']}:{turn_index}"
                if key in packet:
                    correct = language == packet[key]["expected_language"]
                    totals["turns"] += 1
                    totals["correct"] += int(correct)
                    totals["incorrect_switches"] += int(not correct and previous is not None and previous != language)
                    totals["preference_overrides"] += int(key in protected and not correct)
                    totals["hints_used"] += int(turn.get("language_hint") is not None)
                    observation = (
                        correct,
                        turn.get("language_hint"),
                        turn.get("language_hint_observation") is not None,
                    )
                    require(
                        observations.setdefault(key, observation) == observation, f"Conflicting offline runs: {key}."
                    )
                previous = language
        metrics[name] = totals
        labeled_observations[name] = observations
    reviewed_languages = sorted({packet[key]["expected_language"] for key in confirmed})
    observed = metrics["candidate"]
    blockers = []
    if confirmed != set(packet) or set(reviewed_languages) != LANGUAGES or not protected:
        blockers.append("held_out_label_review_incomplete")
    if any(observed["correct"] <= metrics[name]["correct"] for name in ("off", "reference")):
        blockers.append("accuracy_did_not_beat_both_baselines")
    if any(observed["incorrect_switches"] > metrics[name]["incorrect_switches"] for name in ("off", "reference")):
        blockers.append("incorrect_language_switches_increased")
    if observed["preference_overrides"]:
        blockers.append("explicit_preference_overridden")
    cohorts = {}
    baseline_turns = labeled_observations["off"]
    candidate_turns = labeled_observations["candidate"]
    for language in sorted(LANGUAGES):
        eligible = [
            key
            for key, (_, _, is_eligible) in baseline_turns.items()
            if is_eligible and packet[key]["expected_language"] == language
        ]
        accepted = [key for key, (_, hint, _) in candidate_turns.items() if hint == language]
        precision = (
            sum(packet[key]["expected_language"] == language for key in accepted) / len(accepted) if accepted else None
        )
        gain = (
            (sum(candidate_turns[key][0] for key in eligible) - sum(baseline_turns[key][0] for key in eligible))
            / len(eligible)
            if eligible
            else None
        )
        cohorts[language] = {
            "eligible_turns": len(eligible),
            "accepted_hints": len(accepted),
            "hint_precision": precision,
            "reply_accuracy_gain": gain,
            "ready_for_staging": (
                len(eligible) >= 30
                and len(accepted) >= 20
                and precision is not None
                and precision >= 0.95
                and gain is not None
                and gain >= 0.05
                and set(eligible + accepted) <= confirmed
                and bool(protected)
                and observed["preference_overrides"] == 0
            ),
        }
    return {
        "models": dict(zip(reports, versions, strict=True)),
        "metrics": metrics,
        "language_cohorts": cohorts,
        "reviewed_labels": len(confirmed),
        "reviewed_languages": reviewed_languages,
        "unreviewed_labels": sorted(set(packet) - confirmed),
        "blockers": blockers,
        "ready_for_observe": not blockers,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=["validate", "summarize", "compare", "prepare-hint-reviews", "compare-hints"]
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--label-reviews", type=Path)
    args = parser.parse_args()

    def read(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    try:
        payload = read(args.input)
        require(
            args.command == "compare-hints" or args.reference is None and args.label_reviews is None,
            "--reference and --label-reviews require compare-hints.",
        )
        if args.command == "compare":
            require(args.candidate is not None, "Comparison requires --candidate.")
            result = compare(payload, read(args.candidate))
        elif args.command == "compare-hints":
            require(args.candidate is not None and args.reference is not None, "Supply both hint replay reports.")
            result = compare_hints(
                payload,
                read(args.reference),
                read(args.candidate),
                read(args.label_reviews) if args.label_reviews else {},
            )
        else:
            require(args.candidate is None, "--candidate requires a comparison.")
            if args.command == "prepare-hint-reviews":
                result = hint_review_packet(payload)
            else:
                result = {"valid_cases": validate(payload)} if args.command == "validate" else summarize(payload)
    except json.JSONDecodeError as error:
        parser.exit(2, f"Invalid JSON at line {error.lineno}, column {error.colno}.\n")
    except (KeyError, OSError, TypeError, UnicodeError, ValueError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
