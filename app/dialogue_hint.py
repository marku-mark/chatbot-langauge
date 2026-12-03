import json
import math
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.language_hint import Language, PortableLanguageModel

Topic = Literal["product", "store", "faq"]
Cue = Literal["resume", "repeat", "earlier", "reference", "which", "product", "store", "faq"]
ACTIONS = ("abstain", "clarify_product", "repeat_active", "resume_faq", "resume_product", "resume_store")
MAX_REQUEST_BYTES = 1024


class DialogueFeatures(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1]
    language: Language
    cues: list[Cue] = Field(min_length=1, max_length=8)
    active: Topic | None
    suspended: list[Topic] = Field(max_length=2)
    product_references: Literal["0", "1", "many"]

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Expected an integer schema version.")
        return value

    @field_validator("cues", "suspended")
    @classmethod
    def unique_values(cls, values: list[str]) -> list[str]:
        if len(set(values)) != len(values):
            raise ValueError("Dialogue features must be unique.")
        return values

    def feature_names(self) -> set[str]:
        return {
            f"language:{self.language}",
            f"active:{self.active or 'none'}",
            f"references:{self.product_references}",
            *(f"cue:{cue}" for cue in self.cues),
            *(f"suspended:{topic}" for topic in self.suspended),
        }

    def permits(self, action: str) -> bool:
        topics = set(self.cues) & {"product", "store", "faq"}
        if action.startswith("resume_"):
            topic = action.removeprefix("resume_")
            return (
                topic in self.suspended
                and bool({"resume", "earlier"} & set(self.cues))
                and (not topics or topics == {topic})
            )
        if action == "repeat_active":
            return (
                self.active is not None
                and "repeat" in self.cues
                and "resume" not in self.cues
                and (not topics or topics == {self.active})
                and (self.active != "product" or self.product_references == "1")
            )
        if action == "clarify_product":
            return (
                self.active == "product"
                and self.product_references == "many"
                and bool({"which", "reference", "repeat"} & set(self.cues))
                and (not topics or topics == {"product"})
            )
        return action == "abstain"


class DialogueHint(BaseModel):
    operation: Literal["abstain", "repeat_active", "clarify_product", "resume_topic"]
    topic: Topic | None = None
    model_version: str


@dataclass(frozen=True)
class DialogueModel:
    version: str
    weights: dict[str, list[float]]
    intercepts: list[float]
    cutoff: float

    @classmethod
    def load(cls, path: Path) -> DialogueModel:
        if path.stat().st_size > 64_000:
            raise ValueError("Dialogue artifact is too large.")
        return cls.from_artifact(json.loads(path.read_text(encoding="utf-8")))

    @classmethod
    def from_artifact(cls, artifact: dict) -> DialogueModel:
        if not isinstance(artifact, dict) or set(artifact) != {"version", "format", "weights", "intercepts", "cutoff"}:
            raise ValueError("Invalid dialogue artifact fields.")
        payload = {key: value for key, value in artifact.items() if key != "version"}
        if artifact["format"] != "dialogue-logistic-v1" or artifact["version"] != PortableLanguageModel.fingerprint(
            payload
        ):
            raise ValueError("Invalid dialogue artifact format or checksum.")

        def valid_vector(values: object) -> bool:
            return (
                isinstance(values, list)
                and len(values) == len(ACTIONS)
                and all(type(value) in (float, int) and abs(value) <= 1_000 for value in values)
            )

        weights, intercepts, cutoff = artifact["weights"], artifact["intercepts"], artifact["cutoff"]
        if (
            not isinstance(weights, dict)
            or not weights
            or not weights.keys() <= FEATURE_NAMES
            or any(not valid_vector(row) for row in weights.values())
            or not valid_vector(intercepts)
            or type(cutoff) not in (int, float)
            or not 0 < cutoff <= 1
        ):
            raise ValueError("Invalid dialogue artifact weights.")
        return cls(artifact["version"], weights, intercepts, cutoff)

    def prediction(self, features: DialogueFeatures) -> tuple[str, float]:
        rows = [self.weights[name] for name in sorted(features.feature_names()) if name in self.weights]
        if not rows:
            return "abstain", 0
        scores = [bias + math.fsum(row[i] for row in rows) for i, bias in enumerate(self.intercepts)]
        winner = max(range(len(scores)), key=scores.__getitem__)
        if scores.count(scores[winner]) != 1 or not features.permits(ACTIONS[winner]):
            return "abstain", 0
        return ACTIONS[winner], 1 / math.fsum(math.exp(score - scores[winner]) for score in scores)

    def hint(self, features: DialogueFeatures) -> DialogueHint:
        label, score = self.prediction(features)
        if self.cutoff == 1 or score < self.cutoff:
            label = "abstain"
        if label.startswith("resume_"):
            return DialogueHint(
                operation="resume_topic", topic=label.removeprefix("resume_"), model_version=self.version
            )
        return DialogueHint(operation=label, model_version=self.version)


FEATURE_NAMES = {
    *(f"language:{name}" for name in ("en", "tl", "ceb", "hil")),
    *(f"active:{name}" for name in ("none", "product", "store", "faq")),
    *(f"suspended:{name}" for name in ("product", "store", "faq")),
    *(f"references:{name}" for name in ("0", "1", "many")),
    *(f"cue:{name}" for name in ("resume", "repeat", "earlier", "reference", "which", "product", "store", "faq")),
}

router = APIRouter()


@router.post("/internal/v1/dialogue-hint", include_in_schema=False)
async def dialogue_hint(
    request: Request, response: Response, authorization: Annotated[str, Header()] = ""
) -> DialogueHint:
    token = os.environ.get("DIALOGUE_HINT_TOKEN", "")
    model = request.app.state.dialogue_model
    headers = {"Cache-Control": "no-store, private"}
    if not token or model is None:
        raise HTTPException(404, headers=headers)
    if not secrets.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, headers=headers)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_REQUEST_BYTES:
            raise HTTPException(413, "Dialogue request is too large.", headers=headers)
        body.extend(chunk)
    try:
        features = DialogueFeatures.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Invalid dialogue features.", headers=headers) from None
    response.headers.update(headers)
    return model.hint(features)
