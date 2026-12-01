"""Compile reviewed Battlefront reply templates and public style examples."""

import argparse
import hashlib
import json
import re
import unicodedata
from pathlib import Path

LANGUAGES = {"en", "tl", "ceb", "hil"}
KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")
PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")
PROTECTED = ("PHP", "Sagay")


def approval_hash(kind: str, key: str, language: str, text: str) -> str:
    entry = json.dumps([1, kind, key, language, text], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(entry.encode()).hexdigest()


def compile_wording(contract: dict, source: dict) -> dict:
    if contract.get("version") != 1 or source.get("version") != 1:
        raise ValueError("Expected wording contract and source version 1.")
    output = {"version": 1, "templates": {}, "examples": {}}
    seen = set()
    for entry in source["entries"]:
        kind, key, language, text = (entry[field] for field in ("kind", "id", "language", "text"))
        identity = (kind, key, language)
        if kind not in ("templates", "examples") or not KEY.fullmatch(key) or language not in LANGUAGES:
            raise ValueError("Unknown wording entry identity.")
        if identity in seen:
            raise ValueError(f"Duplicate wording entry: {key}/{language}.")
        seen.add(identity)
        if not 1 <= len(text) <= 400 or text != text.strip() or text != unicodedata.normalize("NFC", text):
            raise ValueError(f"Invalid wording length, whitespace or Unicode: {key}/{language}.")
        if any(unicodedata.category(char).startswith("C") for char in text) or re.search(r"[<>]|https?://", text, re.I):
            raise ValueError(f"Expected plain public wording: {key}/{language}.")
        fields = PLACEHOLDER.findall(text)
        if re.search(r"[{}]", PLACEHOLDER.sub("", text)):
            raise ValueError(f"Invalid placeholder syntax: {key}/{language}.")
        if kind == "templates":
            if key not in contract["templates"]:
                raise ValueError(f"Unknown template: {key}.")
            definition = contract["templates"][key]
            if sorted(fields) != sorted(definition["fields"]):
                raise ValueError(f"Placeholder mismatch: {key}/{language}.")
            for term in PROTECTED:
                pattern = rf"\b{term}\b"
                if len(re.findall(pattern, text)) != len(re.findall(pattern, definition["source"])):
                    raise ValueError(f"Protected term changed: {key}/{language}.")
        elif fields or key not in contract["example_ids"]:
            raise ValueError(f"Invalid example: {key}/{language}.")
        approved = entry.get("approved_sha256")
        if approved is None:
            continue
        if approved != approval_hash(kind, key, language, text):
            raise ValueError(f"Approval is stale: {key}/{language}.")
        output[kind].setdefault(language, {})[key] = {"text": text, "approved_sha256": approved}
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("contract", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--review-packet", action="store_true", help="Export drafts with hashes for human review.")
    args = parser.parse_args()
    try:
        if len({path.resolve() for path in (args.contract, args.source, args.output)}) != 3:
            raise ValueError("Contract, source and output must be different files.")
        contract = json.loads(args.contract.read_text(encoding="utf-8"))
        source = json.loads(args.source.read_text(encoding="utf-8"))
        compiled = compile_wording(contract, source)
        if args.review_packet:
            compiled = {
                "version": 1,
                "entries": [
                    entry
                    | {"review_sha256": approval_hash(entry["kind"], entry["id"], entry["language"], entry["text"])}
                    for entry in source["entries"]
                ],
            }
        args.output.write_text(
            json.dumps(compiled, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(2, f"Cannot build chatbot wording: {error}\n")


if __name__ == "__main__":
    main()
