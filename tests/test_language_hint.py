import json
from pathlib import Path

from fastapi.testclient import TestClient
from pytest import MonkeyPatch, mark

from app.language_benchmark import replay, train
from app.language_hint import LanguageModel, PortableLanguageModel
from app.main import app


def fixture_model(tmp_path: Path) -> Path:
    examples = {"en": ["how", "much"], "tl": ["magkano", "po"], "hil": ["diin", "kag"], "ceb": ["pila", "gyud"]}
    rows = [
        {"language": language, "markers": markers, "split": "development", "reviewed": True}
        for language, markers in examples.items()
    ]
    path = tmp_path / "model.json"
    path.write_text(json.dumps(train(rows, 0.95, 0.8)), encoding="utf-8")
    return path


def test_corrupt_legacy_counts_disable_only_language_hint(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    path = fixture_model(tmp_path)
    artifact = json.loads(path.read_text(encoding="utf-8"))
    artifact["counts"]["en"]["ho"] += 1
    path.write_text(json.dumps(artifact), encoding="utf-8")
    monkeypatch.setenv("LANGUAGE_HINT_MODEL_PATH", str(path))
    monkeypatch.setenv("LANGUAGE_HINT_TOKEN", "test-only-token")
    with TestClient(app) as client:
        assert client.post("/internal/v1/language-hint", json={"markers": ["how", "much"]}).status_code == 404
        assert client.get("/api").status_code == 200


def test_private_language_hint_uses_the_versioned_model(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    path = fixture_model(tmp_path)
    monkeypatch.setenv("LANGUAGE_HINT_MODEL_PATH", str(path))
    monkeypatch.setenv("LANGUAGE_HINT_TOKEN", "test-only-token")
    headers = {"Authorization": "Bearer test-only-token"}
    endpoint = "/internal/v1/language-hint"
    with TestClient(app) as client:
        assert client.post(endpoint, json={"markers": ["pila", "gyud"]}).status_code == 401
        response = client.post(endpoint, headers=headers, json={"markers": ["pila", "gyud"]})
        assert response.json() == {"language": "ceb", "model_version": LanguageModel.load(path).version}
        assert client.post(endpoint, headers=headers, json={"markers": ["pila", "pila"]}).json()["language"] is None
        assert client.post(endpoint, headers=headers, json={"markers": ["pila", "arbitrary"]}).status_code == 422
        assert (
            client.post(endpoint, headers=headers, json={"markers": ["pila", "gyud"], "message": "raw"}).status_code
            == 422
        )
        assert endpoint not in client.get("/openapi.json").json()["paths"]


def test_offline_replay_uses_same_classifier_as_the_service(tmp_path: Path) -> None:
    model = LanguageModel.load(fixture_model(tmp_path))
    artifact = replay(model, [{"messages": ["Pila gyud ang RTX 3060?", "Pila gyud GPU?"]}])
    assert artifact["model_version"] == model.version
    assert artifact["hints"]["pila gyud"] == "ceb"
    assert all("RTX" not in key and "3060" not in key for key in artifact["hints"])


@mark.parametrize("tampered", [False, True])
def test_portable_candidate_uses_the_existing_private_endpoint(
    tmp_path: Path, monkeypatch: MonkeyPatch, tampered
) -> None:
    payload = {
        "format": PortableLanguageModel.FORMAT,
        "intercepts": [0.0, 0.0, 0.0, 0.0],
        "weights": {"gyud": [1.0, 8.0, 0.0, 0.0, 0.0]},
        "minimum_score": 0.9,
        "minimum_margin": 0.8,
    }
    version = PortableLanguageModel.fingerprint(payload)
    if tampered:
        payload["intercepts"][0] = 3.0
    path = tmp_path / "portable.json"
    path.write_text(json.dumps(payload | {"version": version}), encoding="utf-8")
    monkeypatch.setenv("LANGUAGE_HINT_MODEL_PATH", str(path))
    monkeypatch.setenv("LANGUAGE_HINT_TOKEN", "test-only-token")
    with TestClient(app) as client:
        response = client.post(
            "/internal/v1/language-hint",
            json={"markers": ["pila", "gyud"]},
            headers={"Authorization": "Bearer test-only-token"},
        )
        if tampered:
            assert response.status_code == 404
            assert client.get("/api").status_code == 200
        else:
            assert response.json() == {"language": "ceb", "model_version": version}


def test_missing_model_disables_helper_without_stopping_gateway(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("LANGUAGE_HINT_MODEL_PATH", str(tmp_path / "missing.json"))
    monkeypatch.setenv("LANGUAGE_HINT_TOKEN", "test-only-token")
    with TestClient(app) as client:
        disabled = client.post(
            "/internal/v1/language-hint",
            json={"markers": ["pila", "gyud"]},
            headers={"Authorization": "Bearer test-only-token"},
        )
        assert disabled.status_code == 404
        assert client.get("/api").status_code == 200
