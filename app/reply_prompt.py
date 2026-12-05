import os
import secrets
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.language_hint import Language

Constraint = Literal["availability", "branch", "brand", "budget", "capacity", "excluded_brands", "use_case"]
TEMPLATE_REVISION = "catalog-reply-v1"
LANGUAGE_STYLE = {
    "en": "Use plain, direct English and everyday shopping language.",
    "tl": "Use natural conversational Tagalog. Keep familiar PC terms in English where they read naturally.",
    "ceb": "Use natural conversational Cebuano/Bisaya. Keep familiar PC terms and use Cebuano connectors.",
    "hil": "Use natural conversational Hiligaynon. Keep familiar PC terms and use Hiligaynon connectors.",
}
REPLY_STYLE = {
    "recommendation": "Explain how the selection fits the stated need. Mention a documented trade-off only if useful.",
    "comparison": "Lead with the relevant difference. Say when the evidence cannot distinguish options.",
    "catalog_fact": "Give the requested fact first when the format permits. Keep details brief and relevant.",
}
CONSTRAINT_LABEL = {
    "availability": "availability",
    "branch": "branch",
    "brand": "brand",
    "budget": "budget",
    "capacity": "capacity",
    "excluded_brands": "excluded brands",
    "use_case": "intended use",
}


class ReplyFeatures(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1]
    language: Language
    reply_type: Literal["recommendation", "comparison", "catalog_fact"]
    action: Literal["new_search", "refine", "select"]
    constraint_changes: dict[Constraint, Literal["changed", "cleared"]] = Field(max_length=7)

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Expected an integer schema version.")
        return value

    @model_validator(mode="after")
    def validate_action(self) -> Self:
        if self.action != "refine" and self.constraint_changes:
            raise ValueError("Invalid reply features.")
        return self


class ReplyPrompt(BaseModel):
    version: Literal[1] = 1
    template_revision: str = TEMPLATE_REVISION
    instructions: str


router = APIRouter()


@router.post("/internal/v1/reply-prompt", include_in_schema=False)
async def reply_prompt(
    request: Request, response: Response, authorization: Annotated[str, Header()] = ""
) -> ReplyPrompt:
    token = os.environ.get("REPLY_PROMPT_TOKEN", "")
    headers = {"Cache-Control": "no-store, private"}
    if not token:
        raise HTTPException(404, headers=headers)
    if not secrets.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, headers=headers)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1024:
            raise HTTPException(413, "Reply prompt request is too large.", headers=headers)
        body.extend(chunk)
    try:
        features = ReplyFeatures.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Invalid reply features.", headers=headers) from None

    wording = [LANGUAGE_STYLE[features.language], REPLY_STYLE[features.reply_type]]
    if features.action == "select":
        wording.append("Answer about the resolved item first. Make its identity clear within the required format.")
    if features.action == "refine":
        changes = [
            f"{CONSTRAINT_LABEL[field]} {change}" for field, change in sorted(features.constraint_changes.items())
        ]
        if changes:
            wording.append(f"Acknowledge the most relevant change briefly ({', '.join(changes)}).")
        wording.append("Answer the updated request directly and skip a recap of the earlier conversation.")
    response.headers.update(headers)
    return ReplyPrompt(instructions=" ".join(wording))
