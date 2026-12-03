import hashlib
import json
import math
import os
import re
import secrets
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

Language = Literal["en", "tl", "ceb", "hil"]
LANGUAGES = ("en", "tl", "ceb", "hil")
MARKERS = frozenset(
    "ang mga sa ni ini sini nito iyon ba po kamo kita ninyo ko ako mo may ara naa unsa pila magkano presyo "
    "diin asa saan barato mura mahal manubo lang pa bay bang nga na ng ug og kag at indi dili hindi "
    "diri dinhi dito didto dapit dampi subong karon ngayon abi bala gid gyud jud kaayo gusto pwede puwede "
    "how much where which available cheaper please any".split()
)


def features(markers: Iterable[str]) -> Counter[str]:
    text = "^" + " ".join(markers) + "$"
    return Counter(text[start : start + size] for size in (2, 3, 4) for start in range(len(text) - size + 1))


@dataclass(frozen=True)
class LanguageModel:
    version: str
    counts: dict[str, dict[str, int]]
    minimum_score: float
    minimum_margin: float

    @classmethod
    def load(cls, path: Path) -> LanguageModel | PortableLanguageModel:
        if path.stat().st_size > 2_000_000:
            raise ValueError("Language model artifact is too large.")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Expected a language model object.")
        if data.get("format") == PortableLanguageModel.FORMAT:
            return PortableLanguageModel.from_artifact(data)
        version, counts = data["version"], data["counts"]
        score, margin = data["minimum_score"], data["minimum_margin"]
        if (
            not isinstance(version, str)
            or re.fullmatch(r"[a-f0-9]{64}", version) is None
            or set(data) != {"version", "counts", "minimum_score", "minimum_margin"}
            or not isinstance(counts, dict)
            or set(counts) != set(LANGUAGES)
            or any(
                not isinstance(row, dict)
                or not row
                or any(not 2 <= len(gram) <= 4 or type(n) is not int or not 0 < n <= 2**53 for gram, n in row.items())
                for row in counts.values()
            )
            or any(type(value) not in (int, float) or not 0 < value < 1 for value in (score, margin))
        ):
            raise ValueError("Invalid language model artifact.")
        if version != PortableLanguageModel.fingerprint(
            {key: value for key, value in data.items() if key != "version"}
        ):
            raise ValueError("Invalid language model checksum.")
        return cls(version, counts, score, margin)

    @cached_property
    def vocabulary(self) -> set[str]:
        return set().union(*(row.keys() for row in self.counts.values()))

    @cached_property
    def denominators(self) -> dict[str, int]:
        return {language: sum(row.values()) + len(self.vocabulary) for language, row in self.counts.items()}

    def hint(self, markers: list[str]) -> str | None:
        if len(set(markers)) < 2:
            return None
        grams = features(markers)
        known = grams.keys() & self.vocabulary
        if sum(grams[gram] for gram in known) < sum(grams.values()) / 2:
            return None
        scores = {}
        for language, row in self.counts.items():
            denominator = self.denominators[language]
            scores[language] = sum(grams[gram] * math.log((row.get(gram, 0) + 1) / denominator) for gram in known)
        ranked = sorted(scores, key=scores.__getitem__, reverse=True)
        top, second = ranked[:2]
        normalizer = sum(math.exp(value - scores[top]) for value in scores.values())
        score = 1 / normalizer
        margin = (1 - math.exp(scores[second] - scores[top])) / normalizer
        return top if score >= self.minimum_score and margin >= self.minimum_margin else None


@dataclass(frozen=True)
class PortableLanguageModel:
    FORMAT = "char-tfidf-logistic-v1"

    version: str
    weights: dict[str, list[float]]
    intercepts: list[float]
    minimum_score: float
    minimum_margin: float

    @staticmethod
    def fingerprint(payload: dict) -> str:
        return hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()

    @classmethod
    def from_artifact(cls, artifact: dict) -> PortableLanguageModel:
        payload = {key: value for key, value in artifact.items() if key != "version"}
        if set(payload) != {"format", "weights", "intercepts", "minimum_score", "minimum_margin"}:
            raise ValueError("Invalid portable language model fields.")
        if payload["format"] != cls.FORMAT or artifact["version"] != cls.fingerprint(payload):
            raise ValueError("Invalid portable language model format or checksum.")

        def finite_vector(values, size):
            return (
                isinstance(values, list)
                and len(values) == size
                and all(type(value) in (int, float) and abs(value) <= 1_000_000 for value in values)
            )

        weights, intercepts = payload["weights"], payload["intercepts"]
        score, margin = payload["minimum_score"], payload["minimum_margin"]
        if (
            not isinstance(weights, dict)
            or not weights
            or not finite_vector(intercepts, len(LANGUAGES))
            or any(
                not 2 <= len(gram) <= 4 or not finite_vector(row, len(LANGUAGES) + 1) or row[0] <= 0
                for gram, row in weights.items()
            )
            or any(type(threshold) not in (int, float) or not 0 < threshold <= 1 for threshold in (score, margin))
        ):
            raise ValueError("Invalid portable language model weights or thresholds.")
        return cls(artifact["version"], weights, intercepts, score, margin)

    def probabilities(self, markers: list[str]) -> list[float]:
        text = " ".join(markers)
        counts = Counter(text[i : i + n] for n in (2, 3, 4) for i in range(len(text) - n + 1))
        weighted = [
            (count * self.weights[gram][0], self.weights[gram][1:])
            for gram, count in counts.items()
            if gram in self.weights
        ]
        norm = math.hypot(*(weight for weight, _ in weighted))
        if norm == 0:
            return []
        logits = [
            bias + math.fsum((weight / norm) * coefficients[index] for weight, coefficients in weighted)
            for index, bias in enumerate(self.intercepts)
        ]
        peak = max(logits)
        exp_scores = [math.exp(logit - peak) for logit in logits]
        total = sum(exp_scores)
        return [score / total for score in exp_scores]

    def hint(self, markers: list[str]) -> str | None:
        if len(set(markers)) < 2 or self.minimum_score == 1:
            return None
        scores = self.probabilities(markers)
        if not scores:
            return None
        first, second = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)[:2]
        if scores[first] >= self.minimum_score and scores[first] - scores[second] >= self.minimum_margin:
            return sorted(LANGUAGES)[first]
        return None


class LanguageHintInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    markers: list[Annotated[str, Field(max_length=12)]] = Field(min_length=2, max_length=24)

    @field_validator("markers")
    @classmethod
    def allowlisted(cls, markers: list[str]) -> list[str]:
        if any(marker not in MARKERS for marker in markers):
            raise ValueError("Expected approved language markers.")
        return markers


class LanguageHint(BaseModel):
    language: Language | None
    model_version: str


router = APIRouter()


@router.post("/internal/v1/language-hint", include_in_schema=False)
def language_hint(
    payload: LanguageHintInput, request: Request, authorization: Annotated[str, Header()] = ""
) -> LanguageHint:
    token = os.environ.get("LANGUAGE_HINT_TOKEN", "")
    model = request.app.state.language_model
    if not token or model is None:
        raise HTTPException(404)
    if not secrets.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401)
    return LanguageHint(language=model.hint(payload.markers), model_version=model.version)
