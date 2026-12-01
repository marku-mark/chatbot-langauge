import argparse
import base64
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path

from evaluate import LANGUAGES, summarize, validate
from reply_format import check_report

TOOLKIT = Path(__file__).resolve().parent


def revision(path: Path) -> dict:
    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", f"safe.directory={path.as_posix()}", "-C", str(path), *args], encoding="utf-8"
        ).strip()

    return {"head": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}


def artisan(root: Path, env: dict[str, str], *args: str, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["php", "artisan", *args, "--no-interaction", "--no-ansi"],
        cwd=root,
        env=env,
        encoding="utf-8",
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def remove_choice_context(report: dict) -> None:
    for case in report["results"]:
        for turn in case["turns"]:
            presentation = turn.get("presentation")
            if not isinstance(presentation, dict):
                continue
            sections = presentation.get("sections")
            for block in [presentation, *(sections if isinstance(sections, list) else [])]:
                if not isinstance(block, dict):
                    continue
                block.pop("choice_context", None)
                block.pop("choice_expires_at", None)


def run(
    root: Path,
    dataset: Path,
    hints: Path | None,
    split: str | None,
    *,
    reviews: Path | None = None,
    prepare_reviews: bool = False,
    include_capstone_regression: bool = False,
    hint_languages: str = "en,tl,ceb,hil",
) -> tuple[dict, dict, int]:
    allowed_languages = [code.strip() for code in hint_languages.split(",")]
    if not set(allowed_languages) <= LANGUAGES:
        raise ValueError("Hint languages must be a comma-separated list of en, tl, ceb, or hil.")
    cases = json.loads(dataset.read_text(encoding="utf-8-sig"))
    validate(cases)
    if include_capstone_regression:
        regression = root / "resources/data/chatbot-evaluation.json"
        legacy = json.loads(regression.read_text(encoding="utf-8-sig"))
        validate(legacy)
        cases = [*legacy, *cases]
        validate(cases)
    with tempfile.TemporaryDirectory(prefix="battlefront-chatbot-") as directory:
        temp = Path(directory)
        sqlite = temp / "catalog.sqlite"
        sqlite.touch()
        fixture = temp / "cases.json"
        laravel_cases = [{key: value for key, value in case.items() if key != "reply_formats"} for case in cases]
        fixture.write_text(json.dumps(laravel_cases, ensure_ascii=False), encoding="utf-8")
        env = os.environ | {
            "APP_ENV": "testing",
            "APP_CONFIG_CACHE": str(temp / "config.php"),
            "APP_KEY": "base64:" + base64.b64encode(secrets.token_bytes(32)).decode(),
            "DB_CONNECTION": "sqlite",
            "DB_DATABASE": sqlite.as_posix(),
            "DB_URL": "",
            "CACHE_STORE": "array",
            "QUEUE_CONNECTION": "sync",
            "SESSION_DRIVER": "array",
            "SCOUT_DRIVER": "null",
            "CHATBOT_AI_INTEGRATION_ENABLED": "false",
            "CHATBOT_AI_SYNC_ENABLED": "false",
            "CHATBOT_CATALOG_ADVICE_ENABLED": "false",
            "CHATBOT_FULL_CATALOG_PIPELINE": "false",
            "CHATBOT_MODEL_LED_ENABLED": "false",
            "CHATBOT_MULTIPART_ENABLED": "false",
            "CHATBOT_ADAPTIVE_PIPELINE": "false",
            "CHATBOT_LOCALIZATION_ENABLED": "true",
            "CHATBOT_LANGUAGE_HINT_MODE": "off",
            "CHATBOT_LANGUAGE_HINT_LANGUAGES": ",".join(allowed_languages),
        }
        for command in (("migrate", "--force"), ("db:seed", "--class=ChatbotEvaluationCatalogSeeder", "--force")):
            setup = artisan(root, env, *command)
            if setup.returncode:
                detail = (setup.stderr or setup.stdout).strip()
                raise RuntimeError(
                    f"Synthetic SQLite setup failed at {command[0]} (exit {setup.returncode}).\n{detail[-2000:]}"
                )
        args = ["chatbot:evaluate", f"--dataset={fixture}", "--catalog-version=synthetic-v2"]
        if hints is not None:
            args.append(f"--language-hints={hints}")
        if split is not None:
            args.append(f"--split={split}")
        if reviews is not None:
            args.append(f"--reviews={reviews}")
        if prepare_reviews:
            args.append("--prepare-reviews")
        result = artisan(root, env, *args, timeout=600)
        try:
            report = json.loads(result.stdout)
            summary = summarize(report)
        except ValueError:
            raise RuntimeError(f"Laravel did not emit an offline report (exit {result.returncode}).") from None
        summary["revisions"] = {"laravel": revision(root), "python": revision(TOOLKIT.parent)}
        findings = check_report(report, cases)
        remove_choice_context(report)
        report["reply_format"] = summary["reply_format"] = {"passed": not findings, "findings": findings}
        if prepare_reviews:
            summary["review_packet"] = report.get("review_packet")
        return report, summary, result.returncode or int(bool(findings))


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the Laravel chatbot using a disposable synthetic catalog.")
    parser.add_argument("--capstone", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, default=TOOLKIT / "cases.json")
    parser.add_argument("--hints", type=Path)
    parser.add_argument("--hint-languages", default="en,tl,ceb,hil", help="Languages allowed in offline replay.")
    parser.add_argument("--split", choices=["development", "held_out"])
    parser.add_argument("--include-capstone-regression", action="store_true", help="Add Capstone's regression corpus.")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--reviews", type=Path, help="Read completed hash-bound reviewer judgments.")
    parser.add_argument("--prepare-reviews", action="store_true", help="Write a private reviewer packet in Capstone.")
    args = parser.parse_args()
    try:
        report, summary, status = run(
            args.capstone.resolve(),
            args.dataset.resolve(),
            args.hints.resolve() if args.hints else None,
            args.split,
            reviews=args.reviews.resolve() if args.reviews else None,
            prepare_reviews=args.prepare_reviews,
            include_capstone_regression=args.include_capstone_regression,
            hint_languages=args.hint_languages,
        )
        if args.report:
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(summary, sort_keys=True, indent=2))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"{exc}\n")
    raise SystemExit(status)


if __name__ == "__main__":
    main()
