import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Callable
from itertools import groupby
from pathlib import Path

from app.language_hint import LANGUAGES, MARKERS, LanguageHintInput, LanguageModel, PortableLanguageModel, features


def train(rows: list[dict], score: float, margin: float) -> dict:
    counts = {language: Counter() for language in LANGUAGES}
    for row in rows:
        if row["split"] != "development" or row["reviewed"] is not True:
            raise ValueError("Training requires reviewed development rows.")
        markers = LanguageHintInput(markers=row["markers"]).markers
        counts[row["language"]].update(features(markers))
    if not all(counts.values()):
        raise ValueError("Training requires examples for all four languages.")
    artifact = {"counts": counts, "minimum_score": score, "minimum_margin": margin}
    version = hashlib.sha256(json.dumps(artifact, sort_keys=True).encode()).hexdigest()
    return {"version": version, **artifact}


def extract_markers(message: str) -> list[str]:
    words = ("".join(chunk) for letters, chunk in groupby(message.lower(), str.isalpha) if letters)
    return [word for word in words if word in MARKERS]


def replay_predictions(version: str, predict: Callable[[list[str]], str | None], cases: list[dict]) -> dict:
    hints = {}
    for case in cases:
        for message in case["messages"]:
            markers = extract_markers(message)
            if len(set(markers)) >= 2 and len(markers) <= 24:
                key = " ".join(markers)
                if key not in hints:
                    hints[key] = predict(markers)
    return {"model_version": version, "hints": hints}


def replay(model: LanguageModel | PortableLanguageModel, cases: list[dict]) -> dict:
    return replay_predictions(model.version, model.hint, cases)


def main() -> None:
    parser = argparse.ArgumentParser(description="Train a local language model or prepare synthetic hint replays.")
    parser.add_argument("command", choices=["train", "replay"])
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--score", type=float, default=0.95)
    parser.add_argument("--margin", type=float, default=0.8)
    args = parser.parse_args()
    try:
        rows = json.loads(args.input.read_text(encoding="utf-8-sig"))
        if args.command == "train":
            if not all(0 < value < 1 for value in (args.score, args.margin)):
                raise ValueError("Score and margin must be between zero and one.")
            result = train(rows, args.score, args.margin)
        else:
            if args.model is None:
                raise ValueError("Replay requires a versioned model artifact.")
            result = replay(LanguageModel.load(args.model), rows)
        args.output.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.exit(2, f"Invalid benchmark input: {type(exc).__name__}.\n")


if __name__ == "__main__":
    main()
