import argparse
import json
from dataclasses import dataclass
from pathlib import Path

from app.dialogue_hint import ACTIONS, FEATURE_NAMES, DialogueFeatures, DialogueModel
from app.language_hint import PortableLanguageModel


@dataclass(frozen=True)
class Example:
    case: str
    turn: int
    family: str
    split: str
    action: str
    reviewed: bool
    features: DialogueFeatures


def examples_from_report(report: dict, labels: list[dict], provisional: bool) -> list[Example]:
    if report.get("mode") != "offline" or report.get("runs") != 1 or report.get("dialogue_hint_model") is not None:
        raise ValueError("Expected a single-run offline baseline report.")
    cases = {case["id"]: case["turns"] for case in report["results"]}
    result = []
    families = {}
    case_splits = {}
    seen_turns = set()
    seen_states = {}
    for label in labels:
        case, turn, family, split, action = (label[name] for name in ("case", "turn", "family", "split", "action"))
        reviewed = label.get("reviewed") is True
        if (
            case not in cases
            or type(turn) is not int
            or not 1 <= turn <= len(cases[case])
            or (case, turn) in seen_turns
            or not isinstance(family, str)
            or not family
            or split not in {"development", "calibration", "held_out"}
            or action not in ACTIONS
            or (not provisional and not reviewed)
        ):
            raise ValueError("Invalid or unreviewed dialogue label.")
        if families.setdefault(family, split) != split:
            raise ValueError("Paraphrase family crosses splits.")
        if case_splits.setdefault(case, split) != split:
            raise ValueError("Conversation crosses splits.")
        features = DialogueFeatures.model_validate(cases[case][turn - 1]["dialogue_features"])
        if not features.permits(action):
            raise ValueError("Labeled action conflicts with the public dialogue state.")
        feature_key = (family, frozenset(features.feature_names()))
        if seen_states.setdefault(feature_key, action) != action:
            raise ValueError("Conflicting labels within a paraphrase family.")
        seen_turns.add((case, turn))
        result.append(Example(case, turn, family, split, action, reviewed, features))
    if {row.split for row in result} != {"development", "calibration", "held_out"}:
        raise ValueError("Each split needs at least one labeled example.")
    return result


def fit(rows: list[Example]) -> DialogueModel:
    from sklearn.linear_model import LogisticRegression

    names = sorted(FEATURE_NAMES)
    development = [row for row in rows if row.split == "development"]
    classes = {row.action for row in development}
    if "abstain" not in classes or len(classes) < 3:
        raise ValueError("Development requires abstention and at least two distinct suggestions.")
    model = LogisticRegression(max_iter=500)
    model.fit(
        [[int(name in row.features.feature_names()) for name in names] for row in development],
        [row.action for row in development],
    )
    class_indexes = {label: index for index, label in enumerate(model.classes_)}
    artifact = {
        "format": "dialogue-logistic-v1",
        "weights": {
            name: [float(model.coef_[class_indexes[label], i]) if label in class_indexes else 0 for label in ACTIONS]
            for i, name in enumerate(names)
        },
        "intercepts": [
            float(model.intercept_[class_indexes[label]]) if label in class_indexes else -1000 for label in ACTIONS
        ],
        "cutoff": 1,
    }
    uncalibrated = DialogueModel.from_artifact(artifact | {"version": PortableLanguageModel.fingerprint(artifact)})
    calibration = [(*uncalibrated.prediction(row.features), row.action) for row in rows if row.split == "calibration"]
    for cutoff in sorted({score for action, score, _ in calibration if action != "abstain" and 0 < score < 1}):
        accepted = [
            (action, expected) for action, score, expected in calibration if action != "abstain" and score >= cutoff
        ]
        if sum(action == expected for action, expected in accepted) / len(accepted) >= 0.95:
            artifact["cutoff"] = cutoff
            break
    return DialogueModel.from_artifact(artifact | {"version": PortableLanguageModel.fingerprint(artifact)})


def run(report: dict, labels: list[dict], provisional: bool) -> tuple[dict, dict, dict]:
    rows = examples_from_report(report, labels, provisional)
    model = fit(rows)
    replay = {
        "dataset_hash": report["dataset_hash"],
        "catalog_fingerprint": report["catalog_fingerprint"],
        "pipeline_version": report["pipeline_version"],
        "model_version": model.version,
        "cases": {},
    }
    summary = {"provisional": provisional, "calibration_cutoff": model.cutoff, "held_out": {}}
    for row in (row for row in rows if row.split == "held_out"):
        hint = model.hint(row.features)
        replay["cases"].setdefault(row.case, {})[row.turn - 1] = {
            "features": row.features.model_dump(),
            "hint": hint.model_dump(),
        }
        action = f"resume_{hint.topic}" if hint.operation == "resume_topic" else hint.operation
        counts = summary["held_out"].setdefault(
            row.features.language, dict(eligible=0, accepted=0, correct=0, actions_correct=0)
        )
        counts["eligible"] += 1
        counts["accepted"] += action != "abstain"
        counts["correct"] += action != "abstain" and action == row.action
        counts["actions_correct"] += action == row.action
    for counts in summary["held_out"].values():
        counts["accepted_precision"] = counts["correct"] / counts["accepted"] if counts["accepted"] else None
        counts["action_accuracy"] = counts["actions_correct"] / counts["eligible"]
    artifact = {
        "format": "dialogue-logistic-v1",
        "weights": model.weights,
        "intercepts": model.intercepts,
        "cutoff": model.cutoff,
        "version": model.version,
    }
    return replay, artifact, summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Calibrate and replay bounded synthetic public dialogue hints.")
    parser.add_argument("baseline", type=Path)
    parser.add_argument("labels", type=Path)
    parser.add_argument("replay", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--provisional", action="store_true")
    args = parser.parse_args()
    if args.provisional and args.model is not None:
        parser.error("Provisional runs may only export replay artifacts.")
    try:
        replay, artifact, summary = run(
            json.loads(args.baseline.read_text(encoding="utf-8-sig")),
            json.loads(args.labels.read_text(encoding="utf-8")),
            args.provisional,
        )
    except (KeyError, TypeError, ValueError) as error:
        parser.error(str(error))
    args.replay.write_text(json.dumps(replay, indent=2), encoding="utf-8")
    if args.model:
        args.model.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
