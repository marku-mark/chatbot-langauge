import json
import logging
import os
import platform
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import fastapi
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, StringConstraints

from app.language_hint import LanguageModel
from app.language_hint import router as language_hint_router


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    artifact = os.environ.get("LANGUAGE_HINT_MODEL_PATH")
    application.state.language_model = None
    if artifact:
        try:
            application.state.language_model = LanguageModel.load(Path(artifact))
        except OSError, KeyError, TypeError, ValueError:
            logging.getLogger(__name__).warning("Chatbot language model unavailable.")
    yield


app = FastAPI(lifespan=lifespan)
app.state.language_model = None
app.include_router(language_hint_router)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


urlopen = build_opener(ProxyHandler({}), NoRedirects()).open
MAX_CAPSTONE_REPLY_BYTES = 256 * 1024


def capstone_endpoint() -> str:
    try:
        origin = urlsplit(os.environ.get("CAPSTONE_BASE_URL", "http://127.0.0.1:8000"))
        if (
            not origin.hostname
            or origin.scheme not in {"http", "https"}
            or origin.username is not None
            or origin.password is not None
            or origin.path not in {"", "/"}
            or origin.query
            or origin.fragment
            or (origin.port is not None and origin.port == 0)
        ):
            raise ValueError
        if origin.scheme == "http" and origin.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError
    except ValueError:
        raise HTTPException(503, "The Capstone chatbot is temporarily unavailable.") from None
    return f"{origin.scheme}://{origin.netloc}/api/v1/chatbot"


welcome = (
    (Path(__file__).parent / "welcome.html")
    .read_text(encoding="utf-8")
    .replace("{{version}}", fastapi.__version__)
    .replace("{{python_version}}", platform.python_version())
)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home() -> str:
    return welcome


@app.get("/api")
def api() -> dict[str, str]:
    return {"message": "Hello from Laravel Cloud"}


class ChatbotMessage(BaseModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    context_token: str | None = Field(default=None, max_length=16384)
    choice_token: str | None = Field(default=None, max_length=16384)


class ChatbotReply(BaseModel):
    message: str
    source: str
    context_token: str | None
    language: str
    presentation: dict[str, Any] | None = None


class ChatbotResponse(BaseModel):
    data: ChatbotReply


@app.post("/api/chatbot", response_model_exclude_unset=True)
def chatbot(message: ChatbotMessage) -> ChatbotResponse:
    request = Request(
        capstone_endpoint(),
        data=message.model_dump_json(exclude_none=True).encode("utf-8"),
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlopen(request, timeout=35) as response:
            body = response.read(MAX_CAPSTONE_REPLY_BYTES + 1)
            if len(body) > MAX_CAPSTONE_REPLY_BYTES:
                raise ValueError("Oversized upstream response.")
            return ChatbotResponse.model_validate(json.loads(body))
    except HTTPError as error:
        if error.code == 429:
            retry_after = error.headers.get("Retry-After")
            headers = {"Retry-After": retry_after} if retry_after else None
            raise HTTPException(429, "Too many chatbot requests. Try again shortly.", headers=headers) from None
        if error.code == 422 and message.choice_token is not None:
            raise HTTPException(422, "This follow-up is no longer available. Please ask your question again.") from None
        raise HTTPException(502, "Capstone could not answer the chatbot request.") from None
    except TimeoutError, URLError:
        raise HTTPException(503, "The Capstone chatbot is temporarily unavailable.") from None
    except ValueError:
        raise HTTPException(502, "Capstone returned an invalid chatbot response.") from None
