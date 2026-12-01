import json
import sys
from pathlib import Path

import pytest

from app.language_experiment import development_examples, fit_candidate, main
from app.language_hint import LanguageModel, PortableLanguageModel


@pytest.mark.parametrize(
    ("message", "family", "error"),
    [("DIIN² kag GPU?", "other", "marker sequence"), ("Pila gyud?", "store-location", "family")],
)
def test_development_and_holdout_cannot_share_training_families_or_markers(message, family, error) -> None:
    rows = [
        {
            "split": "development",
            "reviewed": True,
            "language": "hil",
            "markers": ["diin", "kag"],
            "family": "store-location",
        },
    ]
    cases = [{"split": "held_out", "family": family, "messages": [message]}]

    with pytest.raises(ValueError, match=error):
        development_examples(rows, cases)


def test_experiment_builds_both_holdout_replays_and_keeps_private_text_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sklearn")
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline

    groups = {
        "hil": ("diin kamo dampi", "diin kamo subong", "diin kamo diri"),
        "ceb": ("unsa gyud karon", "unsa gyud dinhi", "unsa gyud kaayo"),
        "tl": ("magkano po ngayon", "magkano po dito", "magkano po iyon"),
        "en": ("how much please", "how much available", "how much any"),
    }
    pairs = [(language, text) for language, texts in groups.items() for text in texts]
    labels, texts = map(list, zip(*pairs, strict=True))
    families = [f"group-{i}" for i in range(len(pairs))]

    artifact = fit_candidate(texts, labels, families)
    model = PortableLanguageModel.from_artifact(artifact)
    classifier = make_pipeline(TfidfVectorizer(analyzer="char", ngram_range=(2, 4)), LogisticRegression(max_iter=1000))
    classifier.fit(texts, labels)

    assert len(model.version) == 64
    assert artifact == fit_candidate(texts, labels, families)
    assert model.hint(["og", "ba"]) is None
    for text in [*texts, "unsa gyud", "pila gyud ang", "diin kamo"]:
        assert model.probabilities(text.split()) == pytest.approx(classifier.predict_proba([text])[0])

    training = [
        {"language": label, "markers": text.split(), "family": family, "split": "development", "reviewed": True}
        for label, text, family in zip(labels, texts, families, strict=True)
    ]
    cases = [{"family": "held-out", "split": "held_out", "messages": ["Pila gyud ang BENCHMARK-GPU-123?"]}]
    training_path, case_path, reference_path, candidate_path = [
        tmp_path / file
        for file in (
            "training.json",
            "cases.json",
            "reference.json",
            "candidate.json",
        )
    ]
    training_path.write_text(json.dumps(training), encoding="utf-8")
    case_path.write_text(json.dumps(cases), encoding="utf-8")
    artifact_path = tmp_path / "portable.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "language_experiment",
            *(
                str(path)
                for path in (
                    training_path,
                    case_path,
                    reference_path,
                    candidate_path,
                )
            ),
            "--candidate-model",
            str(artifact_path),
        ],
    )

    main()

    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    candidate = json.loads(candidate_path.read_text(encoding="utf-8"))
    assert LanguageModel.load(artifact_path) == model
    assert candidate == {
        "model_version": model.version,
        "hints": {"pila gyud ang": model.hint(["pila", "gyud", "ang"])},
    }
    assert reference["model_version"] != model.version
    assert list(reference["hints"]) == ["pila gyud ang"]
