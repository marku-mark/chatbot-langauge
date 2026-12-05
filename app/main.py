import json
import logging
import os
import platform
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from http.client import HTTPException as UpstreamProtocolError
from pathlib import Path
from typing import Annotated, Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import fastapi
from fastapi import FastAPI, HTTPException
from fastapi import Request as ApiRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field, StringConstraints

from app.dialogue_hint import DialogueModel
from app.dialogue_hint import router as dialogue_hint_router
from app.language_hint import LanguageModel
from app.language_hint import router as language_hint_router
from app.reply_prompt import router as reply_prompt_router


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    artifact = os.environ.get("LANGUAGE_HINT_MODEL_PATH")
    application.state.language_model = None
    if artifact:
        try:
            application.state.language_model = LanguageModel.load(Path(artifact))
        except OSError, KeyError, TypeError, ValueError, RecursionError:
            logging.getLogger(__name__).warning("Chatbot language model unavailable.")
    dialogue_artifact = os.environ.get("DIALOGUE_HINT_MODEL_PATH")
    application.state.dialogue_model = None
    if dialogue_artifact:
        try:
            application.state.dialogue_model = DialogueModel.load(Path(dialogue_artifact))
        except OSError, ValueError, RecursionError:
            logging.getLogger(__name__).warning("Chatbot dialogue model unavailable.")
    yield


app = FastAPI(lifespan=lifespan)
app.state.language_model = None
app.state.dialogue_model = None
app.include_router(language_hint_router)
app.include_router(dialogue_hint_router)
app.include_router(reply_prompt_router)


@app.middleware("http")
async def chatbot_cache_control(
    request: ApiRequest, call_next: Callable[[ApiRequest], Awaitable[Response]]
) -> Response:
    if request.url.path != "/api/chatbot":
        return await call_next(request)
    try:
        response = await call_next(request)
    except Exception as error:
        logging.getLogger(__name__).error("Chatbot gateway failed (%s).", type(error).__name__)
        response = JSONResponse({"detail": "The chatbot gateway could not process the request."}, status_code=500)
    response.headers["Cache-Control"] = "no-store, private"
    return response


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: ApiRequest, error: RequestValidationError) -> JSONResponse:
    fields = {"message", "context_token", "choice_token", "markers"}
    details = []
    for issue in error.errors():
        location = issue.get("loc", ())
        field = location[1] if len(location) > 1 and location[1] in fields else None
        details.append({"loc": ["body", field] if field else ["body"], "type": "invalid_input"})
    return JSONResponse({"detail": details}, status_code=422, headers={"Cache-Control": "no-store"})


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
    retain_in_browser: bool = False
    context_status: str | None = None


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
        status = error.code
        retry_after = error.headers.get("Retry-After") if error.headers else None
        error.close()
        if status == 429:
            headers = {"Retry-After": retry_after} if retry_after else None
            raise HTTPException(429, "Too many chatbot requests. Try again shortly.", headers=headers) from None
        if status == 422 and message.choice_token is not None:
            raise HTTPException(422, "This follow-up is no longer available. Please ask your question again.") from None
        raise HTTPException(502, "Capstone could not answer the chatbot request.") from None
    except OSError:
        raise HTTPException(503, "The Capstone chatbot is temporarily unavailable.") from None
    except UpstreamProtocolError, ValueError:
        raise HTTPException(502, "Capstone returned an invalid chatbot response.") from None
