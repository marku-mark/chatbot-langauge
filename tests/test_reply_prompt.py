import pytest
from fastapi.testclient import TestClient

from app.main import app

ENDPOINT = "/internal/v1/reply-prompt"
AUTH = {"Authorization": "Bearer test-reply-token"}
FEATURES = {
    "version": 1,
    "language": "en",
    "reply_type": "recommendation",
    "action": "refine",
    "constraint_changes": {"budget": "changed"},
}


@pytest.mark.parametrize(
    ("language", "language_name"),
    [("en", "English"), ("tl", "Tagalog"), ("ceb", "Cebuano/Bisaya"), ("hil", "Hiligaynon")],
)
def test_returns_versioned_language_and_follow_up_instructions(
    monkeypatch: pytest.MonkeyPatch, language: str, language_name: str
) -> None:
    monkeypatch.setenv("REPLY_PROMPT_TOKEN", "test-reply-token")
    with TestClient(app) as client:
        result = client.post(ENDPOINT, json=FEATURES | {"language": language}, headers=AUTH)
        assert result.status_code == 200
        assert result.headers["Cache-Control"] == "no-store, private"
        assert result.json()["template_revision"] == "catalog-reply-v1"
        assert result.json()["version"] == 1
        assert language_name in result.json()["instructions"]
        assert "budget changed" in result.json()["instructions"]
        assert "selection fits" in result.json()["instructions"]

        selected = client.post(ENDPOINT, json=FEATURES | {"action": "select", "constraint_changes": {}}, headers=AUTH)
        assert selected.status_code == 200
        assert "resolved item first" in selected.json()["instructions"]
        assert "budget changed" not in selected.json()["instructions"]

        request = FEATURES | {
            "language": language,
            "constraint_changes": {
                "availability": "changed",
                "branch": "changed",
                "brand": "changed",
                "budget": "cleared",
                "capacity": "changed",
                "excluded_brands": "cleared",
                "use_case": "changed",
            },
        }
        bounded = client.post(ENDPOINT, json=request, headers=AUTH)
        assert bounded.status_code == 200
        assert len(bounded.content) <= 2048
        assert set(bounded.json()) == {"version", "template_revision", "instructions"}
        instructions = bounded.json()["instructions"].encode("utf-8")
        assert len(instructions) <= 1000
        assert all(byte >= 32 and byte != 127 for byte in instructions)
        assert b"budget cleared" in instructions


@pytest.mark.parametrize(
    "invalid",
    [
        {"raw_message": "private marker"},
        {"version": True},
        {"version": "1"},
        {"language": "unsupported"},
        {"reply_type": "order"},
        {"constraint_changes": {"budget": "private marker"}},
        {"constraint_changes": []},
        {"action": "select"},
    ],
)
def test_rejects_unknown_or_private_inputs(monkeypatch: pytest.MonkeyPatch, invalid: dict) -> None:
    monkeypatch.setenv("REPLY_PROMPT_TOKEN", "test-reply-token")
    with TestClient(app) as client:
        result = client.post(ENDPOINT, json=FEATURES | invalid, headers=AUTH)
        assert result.status_code == 422
        assert "private marker" not in result.text
        assert result.headers["Cache-Control"] == "no-store, private"


def test_checks_authentication_before_parsing_and_bounds_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REPLY_PROMPT_TOKEN", raising=False)
    monkeypatch.setenv("DIALOGUE_HINT_TOKEN", "dialogue-only")
    with TestClient(app) as client:
        assert client.post(ENDPOINT, json=FEATURES, headers=AUTH).status_code == 404
        monkeypatch.setenv("REPLY_PROMPT_TOKEN", "test-reply-token")
        assert client.post(ENDPOINT, content="malformed").status_code == 401
        assert (
            client.post(ENDPOINT, json=FEATURES, headers={"Authorization": "Bearer dialogue-only"}).status_code == 401
        )
        assert client.post(ENDPOINT, content="x" * 1025, headers=AUTH).status_code == 413
        assert client.post(ENDPOINT, content="malformed", headers=AUTH).status_code == 422
        assert ENDPOINT not in client.get("/openapi.json").json()["paths"]
