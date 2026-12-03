"""Check the reply blocks customers see in synthetic chatbot evaluations."""

import json
import re
from decimal import Decimal, InvalidOperation

LABELS = {
    "en": ("Product name", "Price", "Availability", "View Product"),
    "tl": ("Pangalan ng produkto", "Presyo", "Katayuan ng stock", "Tingnan ang produkto"),
    "ceb": ("Ngalan sa produkto", "Presyo", "Kahimtang sa stock", "Tan-awa ang produkto"),
    "hil": ("Ngalan sang produkto", "Presyo", "Kahimtangan sang stock", "Tan-awa ang produkto"),
}
NAME_LABELS, PRICE_LABELS, STOCK_LABELS = (
    {label.casefold() for label in column} for column in zip(*(labels[:3] for labels in LABELS.values()), strict=True)
)
FACT_LISTING = re.compile(r"(.+?)\s*[—–-]\s*((?:php|₱)\s*[\d,.]+?)\.?$")
STOCK_QUANTITY = re.compile(r"(.+)\s+[—–-]\s+([0-9]+)\s+(?:ang\s+)?available")
QUANTITY_LABELS = {
    "en": "available quantity",
    "tl": "bilang na available",
    "ceb": "kadaghanon nga available",
    "hil": "kadamuon nga available",
}


def normalized(text):
    if not isinstance(text, str):
        return ""
    text = re.sub(r"(?m)^\s*(?:[-*•]|\d+[.)])[ \t]+", "", text.replace("**", ""))
    return " ".join(text.casefold().split())


def amount(value):
    try:
        number = Decimal(re.sub(r"^(?:PHP|₱)\s*", "", str(value).strip(), flags=re.I).replace(",", ""))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


def validate_format(spec, *, section=False):
    if not isinstance(spec, dict) or spec.keys() - {"kind", "products", "sections"}:
        return False
    kind = spec.get("kind")
    if kind == "multipart":
        sections = spec.get("sections")
        return (
            not section
            and spec.keys() == {"kind", "sections"}
            and isinstance(sections, list)
            and 2 <= len(sections) <= 3
            and all(validate_format(part, section=True) for part in sections)
        )
    if kind == "products":
        names = spec.get("products", [])
        return (
            "sections" not in spec
            and isinstance(names, list)
            and len(names) <= 6
            and all(isinstance(name, str) and 0 < len(name.strip()) <= 255 for name in names)
            and len({normalized(name) for name in names}) == len(names)
        )
    return kind in ("text", "clarification") and spec.keys() == {"kind"}


def check_turn(turn, spec):
    issues = []

    def flag(rule, path, conflicts_with=None):
        issue = {"rule": rule, "path": path}
        if conflicts_with is not None:
            issue["conflicts_with"] = conflicts_with
        issues.append(issue)

    def remember(seen, key, path, rule):
        if key in seen:
            flag(rule, path, seen[key])
        else:
            seen[key] = path

    def rows(block, key, prefix):
        value = block.get(key, [])
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            flag("invalid_presentation_list", f"{prefix}.{key}")
            return []
        return value

    def check_block(block, expected, prefix, fallback=""):
        kind = expected.get("kind")
        products = rows(block, "products", prefix)
        intro = block.get("intro") or (fallback if not products else "")
        if not isinstance(intro, str):
            flag("invalid_intro", prefix + ".intro")
            intro = ""
        if kind == "products" and not products:
            flag("missing_product_cards", prefix + ".products")
        if kind in ("text", "clarification") and products:
            flag("unexpected_product_cards", prefix + ".products")
        if kind == "clarification" and block.get("clarification") is not True:
            flag("missing_clarification", prefix + ".clarification")
        if (kind or products) and not intro.strip():
            flag("missing_intro", prefix + ".intro")

        paragraphs = {}
        for index, paragraph in enumerate(re.split(r"\n\s*\n", intro), 1):
            if key := normalized(paragraph):
                remember(paragraphs, key, f"{prefix}.intro.paragraph[{index}]", "duplicate_paragraph")
        choices = {}
        for index, choice in enumerate(rows(block, "choices", prefix)):
            if key := normalized(choice.get("label", "")):
                remember(choices, key, f"{prefix}.choices[{index}]", "duplicate_choice")

        seen_cards = {}
        names = set()
        card_fields = {}
        stock_evidence = {}
        for index, card in enumerate(products):
            location = f"{prefix}.products[{index}]"
            product_id = card.get("id")
            name = normalized(card.get("name", ""))
            names.add(name)
            labels = card.get("labels")
            if not isinstance(labels, dict):
                labels = {}
            localized = LABELS.get(turn.get("language"), LABELS["en"])
            if tuple(labels.get(field) for field in ("name", "price", "stock")) != localized[:3]:
                flag("invalid_product_labels", location + ".labels")
            if labels.get("view") != localized[3]:
                flag("invalid_product_link_label", location + ".labels.view")
            if type(product_id) is not int or product_id < 1:
                flag("invalid_product_link_target", location + ".id")
            else:
                remember(seen_cards, product_id, location, "duplicate_product")
            if not name:
                flag("missing_product_name", location + ".name")
            stock = normalized(card.get("stock", ""))
            if not stock:
                flag("missing_stock", location + ".stock")
            if match := STOCK_QUANTITY.fullmatch(stock):
                status, quantity = match.groups()
                stock_evidence.setdefault(stock, location + ".stock")
                labels = {QUANTITY_LABELS["en"], QUANTITY_LABELS.get(turn.get("language"), QUANTITY_LABELS["en"])}
                for label in labels:
                    for punctuation in (".", ""):
                        stock_evidence.setdefault(f"{status}{punctuation} {label}: {quantity}", location + ".stock")
            price = card.get("price")
            unavailable = normalized(card.get("unavailable_price", ""))
            if (
                "price" not in card
                or (price is None and not unavailable)
                or (price is not None and amount(price) is None)
            ):
                flag("invalid_price", location + ".price")
            card_fields.setdefault(name, []).append((location, stock, price, unavailable))

        for paragraph, path in paragraphs.items():
            evidence = re.sub(r"\s*:\s*", ": ", paragraph).rstrip(".!")
            if evidence in stock_evidence:
                flag("repeated_card_field", path, stock_evidence[evidence])

        for name in expected.get("products", []):
            if normalized(name) not in names:
                issues.append({"rule": "missing_expected_product", "path": prefix + ".products", "expected": name})

        # Match labeled whole lines tied to a named card. Prices or stock shared
        # by different products and explanatory sentences are legitimate.
        current = None
        for index, line in enumerate(intro.splitlines(), 1):
            path = f"{prefix}.intro.line[{index}]"
            plain = normalized(line)
            listing = FACT_LISTING.fullmatch(plain)
            if listing:
                name, listed_price = listing.groups()
                for location, _, price, _ in card_fields.get(name.strip(), []):
                    if amount(listed_price) is not None and amount(listed_price) == amount(price):
                        flag("repeated_card_field", path, location + ".price")
                        break
            label, separator, value = plain.partition(":")
            label, value = label.strip(), value.strip()
            if not separator:
                if label:
                    current = None
                continue
            if label in NAME_LABELS:
                current = card_fields.get(value)
                if current:
                    flag("repeated_card_field", path, current[0][0] + ".name")
                continue
            for location, stock, price, unavailable in current or []:
                if label in PRICE_LABELS and (
                    price is not None
                    and amount(value) is not None
                    and amount(value) == amount(price)
                    or price is None
                    and value == unavailable
                    and unavailable
                ):
                    flag("repeated_card_field", path, location + ".price")
                    break
                if label in STOCK_LABELS and value == stock and stock:
                    flag("repeated_card_field", path, location + ".stock")
                    break
        return paragraphs

    presentation = turn.get("presentation")
    if not isinstance(presentation, dict):
        if presentation is not None:
            flag("invalid_presentation", "presentation")
        presentation = {}
    sections = rows(presentation, "sections", "presentation")
    expected_sections = spec.get("sections", [])
    if spec and (len(sections) != len(expected_sections)):
        flag("unexpected_section_count", "presentation.sections")
    visible_paragraphs = {}
    if sections:
        visible_paragraphs.update(check_block(presentation, {}, "presentation"))
        seen_sections = {}
        for index, section in enumerate(sections):
            path = f"presentation.sections[{index}]"
            expected = expected_sections[index] if index < len(expected_sections) else {}
            visible_paragraphs.update(check_block(section, expected, path))
            key = json.dumps(
                [
                    normalized(section.get("heading", "")),
                    normalized(section.get("intro", "")),
                    section.get("products") or [],
                    section.get("facts") or [],
                    section.get("choices") or [],
                ],
                sort_keys=True,
            )
            remember(seen_sections, key, path, "duplicate_section")
    else:
        visible_paragraphs = check_block(presentation, spec, "presentation", turn.get("message", ""))
    follow_up = presentation.get("follow_up") or ""
    if not isinstance(follow_up, str):
        flag("invalid_follow_up", "presentation.follow_up")
        follow_up = ""
    for index, paragraph in enumerate(re.split(r"\n\s*\n", follow_up), 1):
        if key := normalized(paragraph):
            remember(visible_paragraphs, key, f"presentation.follow_up.paragraph[{index}]", "duplicate_follow_up")
    return issues


def check_report(report, cases):
    fixtures = {case["id"]: case for case in cases}
    findings = []
    for result in report["results"]:
        fixture = fixtures[result["id"]]
        expected = fixture.get("reply_formats", {})
        turns = result["turns"]
        for number in range(1, len(fixture["messages"]) + 1):
            issues = (
                check_turn(turns[number - 1], expected.get(str(number), {}))
                if number <= len(turns)
                else [{"rule": "missing_reply", "path": "turn"}]
            )
            findings.extend({"case": result["id"], "run": result["run"], "turn": number, **issue} for issue in issues)
    return findings
