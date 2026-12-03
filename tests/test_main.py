import json
import platform
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.request import Request

import fastapi
from fastapi.testclient import TestClient
from pytest import MonkeyPatch, mark

from app import main
from app.main import app

client = TestClient(app)


def test_the_welcome_page_responds() -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert "Your FastAPI app is up and running on Laravel Cloud." in response.text
    assert f"FastAPI {fastapi.__version__} · Python {platform.python_version()}" in response.text


def test_the_api_responds() -> None:
    response = client.get("/api")

    assert response.status_code == 200
    assert response.json() == {"message": "Hello from Laravel Cloud"}


def test_chatbot_forwards_the_message_and_context_as_a_guest(monkeypatch: MonkeyPatch) -> None:
    first = {"message": "Asa ang tindahan?"}
    follow_up = {
        "message": "What time does it open?",
        "context_token": "branch-context",
        "choice_token": "original-choice",
    }
    replies = [
        {
            "data": {
                "message": "Visit our Sagay branch.",
                "source": "deterministic",
                "context_token": "branch-context",
                "language": "ceb",
            }
        },
        {
            "data": {
                "message": "The branch opens at 9 AM.",
                "source": "deterministic",
                "context_token": "hours-context",
                "language": "en",
            }
        },
    ]
    turns = iter(zip([first, follow_up], replies, strict=True))

    def capstone(request: Request, timeout: int) -> BytesIO:
        payload, reply = next(turns)
        assert request.full_url == "https://capstone.test/api/v1/chatbot"
        assert request.get_method() == "POST"
        assert request.data is not None
        assert json.loads(request.data) == payload
        assert request.get_header("Authorization") is None
        assert timeout == 35
        return BytesIO(json.dumps(reply).encode())

    monkeypatch.setenv("CAPSTONE_BASE_URL", "https://capstone.test/")
    monkeypatch.setattr(main, "urlopen", capstone)
    response = client.post("/api/chatbot", json=first, headers={"Authorization": "Bearer client-token"})
    follow_up_response = client.post(
        "/api/chatbot",
        json={**follow_up, "context_token": response.json()["data"]["context_token"]},
    )

    assert response.status_code == 200
    assert response.json() == replies[0]
    assert response.headers["Cache-Control"] == "no-store, private"
    assert follow_up_response.status_code == 200
    assert follow_up_response.json() == replies[1]


def test_chatbot_reports_unavailable_capstone(monkeypatch: MonkeyPatch) -> None:
    def unavailable(request: Request, timeout: int) -> BytesIO:
        raise URLError("connection refused")

    monkeypatch.setattr(main, "urlopen", unavailable)
    response = client.post("/api/chatbot", json={"message": "Hello"})

    assert response.status_code == 503
    assert response.json() == {"detail": "The Capstone chatbot is temporarily unavailable."}


def test_chatbot_rejects_a_blank_message() -> None:
    response = client.post("/api/chatbot", json={"message": "   "})

    assert response.status_code == 422


def test_chatbot_validation_does_not_echo_input(monkeypatch: MonkeyPatch) -> None:
    def unexpected_upstream(_request: Request, _timeout: int) -> BytesIO:
        raise AssertionError("Validation must run before forwarding.")

    monkeypatch.setattr(main, "urlopen", unexpected_upstream)
    bad_input = "synthetic-private-value" * 800
    for field in ("message", "context_token", "choice_token"):
        response = client.post("/api/chatbot", json={"message": "Catalog", field: bad_input})

        assert response.status_code == 422
        assert response.json() == {"detail": [{"loc": ["body", field], "type": "invalid_input"}]}
        assert "synthetic-private-value" not in response.text


def test_chatbot_forwards_retry_after_from_laravel(monkeypatch: MonkeyPatch) -> None:
    def throttled(request: Request, timeout: int) -> BytesIO:
        headers = Message()
        headers["Retry-After"] = "17"
        raise HTTPError(request.full_url, 429, "Throttled", headers, None)

    monkeypatch.setattr(main, "urlopen", throttled)
    response = client.post("/api/chatbot", json={"message": "Hello"})
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "17"
    assert response.headers["Cache-Control"] == "no-store, private"


def test_chatbot_preserves_invalid_choice_as_a_client_error(monkeypatch: MonkeyPatch) -> None:
    def invalid_choice(request: Request, timeout: int) -> BytesIO:
        raise HTTPError(request.full_url, 422, "Validation error", None, None)

    monkeypatch.setattr(main, "urlopen", invalid_choice)

    response = client.post("/api/chatbot", json={"message": "Any price", "choice_token": "expired"})

    assert response.status_code == 422
    assert "follow-up is no longer available" in response.json()["detail"]


def test_chatbot_disallows_plain_http_for_nonlocal_upstream(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("CAPSTONE_BASE_URL", "http://capstone.test")
    assert client.post("/api/chatbot", json={"message": "Hello"}).status_code == 503


def test_chatbot_sanitizes_truncated_upstream_reply(monkeypatch: MonkeyPatch) -> None:
    from http.client import IncompleteRead

    def truncated(request: Request, timeout: int) -> BytesIO:
        raise IncompleteRead(b"private upstream fragment", 10)

    monkeypatch.setattr(main, "urlopen", truncated)
    response = client.post("/api/chatbot", json={"message": "Hello"})
    assert response.status_code == 502
    assert response.headers["Cache-Control"] == "no-store, private"
    assert "private upstream fragment" not in response.text


@mark.parametrize("body", [b"{invalid", b'{"data":{"message":"private fragment"}}', b"x" * (256 * 1024 + 1)])
def test_chatbot_rejects_invalid_or_oversized_upstream_reply(monkeypatch: MonkeyPatch, body: bytes) -> None:
    monkeypatch.setattr(main, "urlopen", lambda request, timeout: BytesIO(body))
    response = client.post("/api/chatbot", json={"message": "Hello"})
    assert response.status_code == 502
    assert response.headers["Cache-Control"] == "no-store, private"
    assert response.json() == {"detail": "Capstone returned an invalid chatbot response."}


def test_chatbot_sanitizes_upstream_timeout(monkeypatch: MonkeyPatch) -> None:
    def timeout(request: Request, timeout: int) -> BytesIO:
        raise TimeoutError("synthetic upstream detail")

    monkeypatch.setattr(main, "urlopen", timeout)
    response = client.post("/api/chatbot", json={"message": "Hello"})
    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store, private"
    assert response.json() == {"detail": "The Capstone chatbot is temporarily unavailable."}
