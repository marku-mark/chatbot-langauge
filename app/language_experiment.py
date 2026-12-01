import argparse
import json
from pathlib import Path

from pydantic import ValidationError

from app.language_benchmark import extract_markers, replay, replay_predictions, train
from app.language_hint import LANGUAGES, LanguageHintInput, LanguageModel, PortableLanguageModel


def development_examples(rows: list[dict], cases: list[dict]) -> tuple[list[str], list[str], list[str]]:
    partitions: dict[tuple[str, str], str] = {}

    def register(kind: str, value: str, split: str) -> None:
        if partitions.setdefault((kind, value), split) != split:
            raise ValueError(f"A {kind} crosses the development and held-out partitions.")

    for case in cases:
        split, family = case["split"], case["family"]
        if split not in ("development", "held_out") or not family:
            raise ValueError("Experiment cases require a partition and a conversation family.")
        register("family", family, split)
        for message in case["messages"]:
            markers = extract_markers(message)
            if 2 <= len(markers) <= 24 and len(set(markers)) >= 2:
                register("marker sequence", " ".join(markers), split)
    if not any(case["split"] == "held_out" for case in cases):
        raise ValueError("The experiment requires a held-out partition.")

    samples: dict[str, tuple[str, str]] = {}
    for row in rows:
        language, family = row["language"], row["family"]
        if row["split"] != "development" or row["reviewed"] is not True or language not in LANGUAGES or not family:
            raise ValueError("Training rows require a reviewed development label and a conversation family.")
        try:
            markers = LanguageHintInput(markers=row["markers"]).markers
        except ValidationError as error:
            raise ValueError("Training rows must use the approved markers and length limits.") from error
        if len(set(markers)) < 2:
            raise ValueError("Training requires at least two distinct markers per row.")
        text = " ".join(markers)
        register("family", family, "development")
        register("marker sequence", text, "development")
        if samples.setdefault(text, (language, family)) != (language, family):
            raise ValueError("Duplicate training marker sequences must have the same label and family.")
    return list(samples), [label for label, _ in samples.values()], [family for _, family in samples.values()]


def fit_candidate(texts: list[str], labels: list[str], families: list[str]) -> dict:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedGroupKFold, cross_val_predict
    from sklearn.pipeline import make_pipeline

    model = make_pipeline(
        TfidfVectorizer(analyzer="char", ngram_range=(2, 4)),
        LogisticRegression(max_iter=1000),
    )
    if any(
        len({family for label, family in zip(labels, families, strict=True) if label == lang}) < 3 for lang in LANGUAGES
    ):
        raise ValueError("Training requires at least three distinct development families per language.")
    folds = list(StratifiedGroupKFold(n_splits=3, shuffle=True, random_state=0).split(texts, labels, families))
    if any({labels[index] for index in fit} != set(LANGUAGES) for fit, _ in folds):
        raise ValueError("Each training fold needs all four languages. Add more development families.")
    probabilities = cross_val_predict(model, texts, labels, cv=folds, method="predict_proba")
    classes = sorted(LANGUAGES)

    def ranked(scores) -> tuple[str, float, float]:
        first, second = sorted(range(len(scores)), key=lambda index: scores[index], reverse=True)[:2]
        return classes[first], float(scores[first]), float(scores[first] - scores[second])

    predictions = [(ranked(probs), label) for probs, label in zip(probabilities, labels, strict=True)]
    best = (0, 1.0, 1.0)
    for score in (0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 0.95):
        for margin in (0.10, 0.20, 0.30, 0.40, 0.50):
            accepted = [
                language == label for (language, top, gap), label in predictions if top >= score and gap >= margin
            ]
            if accepted and sum(accepted) / len(accepted) >= 0.95:
                best = max(best, (len(accepted), score, margin))
    _, min_score, min_margin = best
    model.fit(texts, labels)

    vectorizer, classifier = model.steps[0][1], model.steps[1][1]
    payload = {
        "format": PortableLanguageModel.FORMAT,
        "weights": {
            gram: [float(vectorizer.idf_[index]), *classifier.coef_[:, index].tolist()]
            for gram, index in vectorizer.vocabulary_.items()
        },
        "intercepts": classifier.intercept_.tolist(),
        "minimum_score": min_score,
        "minimum_margin": min_margin,
    }
    return payload | {"version": PortableLanguageModel.fingerprint(payload)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare paired offline hint replays using reviewed synthetic data.")
    parser.add_argument("training", type=Path)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--candidate-model", type=Path, help="Export the candidate JSON artifact for evaluation.")
    parser.add_argument(
        "--reference-model",
        type=Path,
        help="Replay the current versioned model instead of fitting a development-only comparison model.",
    )
    args = parser.parse_args()
    try:
        inputs_and_outputs = [args.training, args.dataset, args.reference, args.candidate]
        inputs_and_outputs.extend(path for path in (args.reference_model, args.candidate_model) if path)
        paths = [path.resolve() for path in inputs_and_outputs]
        if len(set(paths)) != len(paths):
            raise ValueError("The training, dataset, and output paths must be different.")
        rows = json.loads(args.training.read_text(encoding="utf-8-sig"))
        cases = json.loads(args.dataset.read_text(encoding="utf-8-sig"))
        texts, labels, families = development_examples(rows, cases)
        held_out = [case for case in cases if case["split"] == "held_out"]
        unique_rows = [
            {"split": "development", "reviewed": True, "language": label, "markers": text.split()}
            for text, label in zip(texts, labels, strict=True)
        ]
        reference_model = (
            LanguageModel.load(args.reference_model)
            if args.reference_model
            else LanguageModel(**train(unique_rows, 0.95, 0.8))
        )
        reference = replay(reference_model, held_out)
        artifact = fit_candidate(texts, labels, families)
        model = PortableLanguageModel.from_artifact(artifact)
        candidate = replay_predictions(model.version, model.hint, held_out)
        outputs = [(args.reference, reference), (args.candidate, candidate)]
        if args.candidate_model:
            outputs.append((args.candidate_model, artifact))
        for path, artifact in outputs:
            path.write_text(json.dumps(artifact, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    except ModuleNotFoundError as error:
        parser.exit(2, f"Evaluation dependency unavailable ({error.name}). Use uv run --group evaluation.\n")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(2, f"Language experiment failed: {error}\n")


if __name__ == "__main__":
    main()
