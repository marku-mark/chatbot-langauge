import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.dialogue_experiment import examples_from_report
from app.dialogue_hint import DialogueFeatures, DialogueModel
from app.language_hint import PortableLanguageModel
from app.main import app

ENDPOINT = "/internal/v1/dialogue-hint"
FEATURES = {
    "version": 1,
    "language": "tl",
    "cues": ["resume", "product"],
    "active": "store",
    "suspended": ["product"],
    "product_references": "0",
}


@pytest.fixture
def artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    data = {
        "format": "dialogue-logistic-v1",
        "weights": {"cue:resume": [0, 0, 0, 0, 10, 0]},
        "intercepts": [0, 0, 0, 0, 0, 0],
        "cutoff": 0.8,
    }
    version = PortableLanguageModel.fingerprint(data)
    path = tmp_path / "dialogue.json"
    path.write_text(json.dumps(data | {"version": version}), encoding="utf-8")
    monkeypatch.setenv("DIALOGUE_HINT_MODEL_PATH", str(path))
    monkeypatch.setenv("DIALOGUE_HINT_TOKEN", "test-only-token")
    return version


def test_private_dialogue_helper_validates_auth_before_body_and_bounds_input(artifact: str) -> None:
    auth = {"Authorization": "Bearer test-only-token"}
    with TestClient(app) as client:
        assert client.post(ENDPOINT, content="malformed").status_code == 401
        assert client.post(ENDPOINT, content="x" * 1025, headers=auth).status_code == 413
        invalid = client.post(ENDPOINT, json=FEATURES | {"message": "synthetic private text"}, headers=auth)
        assert invalid.status_code == 422
        assert "synthetic private text" not in invalid.text
        valid = client.post(ENDPOINT, json=FEATURES, headers=auth)
        assert valid.headers["Cache-Control"] == "no-store, private"
        assert valid.json() == {"operation": "resume_topic", "topic": "product", "model_version": artifact}


def test_concurrent_requests_cannot_resume_another_requests_topic(artifact: str) -> None:
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=4) as executor:

        def send(suspended: list[str]) -> str:
            return client.post(
                ENDPOINT, json=FEATURES | {"suspended": suspended}, headers={"Authorization": "Bearer test-only-token"}
            ).json()["operation"]

        assert list(executor.map(send, [["product"], [], ["faq"], ["product"]])) == [
            "resume_topic",
            "abstain",
            "abstain",
            "resume_topic",
        ]


def test_invalid_artifact_disables_only_dialogue_route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "bad.json"
    path.write_text('{"format":"dialogue-logistic-v1"}', encoding="utf-8")
    monkeypatch.setenv("DIALOGUE_HINT_MODEL_PATH", str(path))
    with TestClient(app) as client:
        assert client.post(ENDPOINT, json=FEATURES).status_code == 404
        assert client.get("/api").status_code == 200


def test_artifact_checksum_binds_weights() -> None:
    data = {
        "format": "dialogue-logistic-v1",
        "weights": {"cue:resume": [0, 0, 0, 0, 10, 0]},
        "intercepts": [0, 0, 0, 0, 0, 0],
        "cutoff": 0.8,
    }
    version = PortableLanguageModel.fingerprint(data)
    model = DialogueModel.from_artifact(data | {"version": version})
    assert model.hint(DialogueFeatures.model_validate(FEATURES)).topic == "product"
    with pytest.raises(ValueError, match="checksum"):
        DialogueModel.from_artifact(data | {"version": version, "cutoff": 0.9})


def test_evaluation_refuses_paraphrase_leakage_and_unreviewed_labels() -> None:
    report = {
        "mode": "offline",
        "runs": 1,
        "results": [{"id": case, "turns": [{"dialogue_features": FEATURES}]} for case in ("sample", "paraphrase")],
    }
    label = {"case": "sample", "turn": 1, "family": "same", "split": "development", "action": "resume_product"}
    with pytest.raises(ValueError, match="unreviewed"):
        examples_from_report(report, [label], provisional=False)
    with pytest.raises(ValueError, match="crosses splits"):
        examples_from_report(report, [label, label | {"case": "paraphrase", "split": "held_out"}], provisional=True)
