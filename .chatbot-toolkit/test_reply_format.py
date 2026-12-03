from copy import deepcopy

import pytest
from evaluate import validate
from reply_format import LABELS, check_report, check_turn
from run_offline import remove_choice_context


def card(language="en", product_id=7, name="Atlas DDR4"):
    return {
        "id": product_id,
        "name": name,
        "price": "900.00",
        "stock": "Sagay stock: 4",
        "labels": dict(zip(("name", "price", "stock", "view"), LABELS[language], strict=True)),
    }


@pytest.mark.parametrize("language", LABELS)
def test_product_card_fields_are_checked_in_all_supported_languages(language):
    product = card(language)
    turn = {
        "language": language,
        "message": "Atlas DDR4, PHP 900.00",  # Alternate representation of the same card.
        "presentation": {"intro": "Atlas DDR4 and Atlas DDR5 require different motherboards.", "products": [product]},
    }
    expected = {"kind": "products", "products": ["Atlas DDR4"]}
    assert check_turn(turn, expected) == []
    turn["presentation"]["intro"] += "\n\n" + "\n".join(
        f"- **{product['labels'][key]}:** {value}"
        for key, value in [("name", product["name"]), ("price", "₱900"), ("stock", product["stock"])]
    )
    failures = check_turn(turn, expected)
    assert [f["conflicts_with"] for f in failures] == [
        "presentation.products[0].name",
        "presentation.products[0].price",
        "presentation.products[0].stock",
    ]


def test_multipart_checks_each_section_and_keeps_distinct_product_variants():
    section = {"heading": "Memory", "intro": "These match your requirements.", "products": [card()]}
    other = deepcopy(section)
    other["products"] = [card(product_id=8, name="Atlas DDR5")]
    turn = {"presentation": {"sections": [section, other]}}
    expected = {"kind": "multipart", "sections": [{"kind": "products"}, {"kind": "products"}]}
    assert check_turn(turn, expected) == []
    turn["presentation"]["sections"][1] = deepcopy(section)
    assert check_turn(turn, expected) == [
        {
            "rule": "duplicate_section",
            "path": "presentation.sections[1]",
            "conflicts_with": "presentation.sections[0]",
        }
    ]
    turn["presentation"]["sections"][1] = {"intro": "Atlas DDR5, PHP 900.00"}
    assert check_turn(turn, expected) == [
        {"rule": "missing_product_cards", "path": "presentation.sections[1].products"}
    ]


def test_duplicate_locations_and_missing_product_evidence_are_reported():
    fixture = {
        "id": "repeated",
        "language": "en",
        "messages": ["Show options", "Show the second option"],
        "reply_formats": {"2": {"kind": "products", "products": ["Atlas DDR5"]}},
    }
    validate([fixture])
    turns = [
        {
            "presentation": {
                "intro": "Check your motherboard.\n\n- CHECK  YOUR MOTHERBOARD.",
                "follow_up": "Check your motherboard.",
                "products": [card(), card()],
                "choices": [{"label": "Compare"}, {"label": "compare"}],
            }
        },
        {"message": "Atlas DDR5, PHP 900.00"},
    ]
    issues = check_report({"results": [{"id": fixture["id"], "run": 1, "turns": turns}]}, [fixture])
    assert [(issue["turn"], issue["rule"]) for issue in issues] == [
        (1, "duplicate_paragraph"),
        (1, "duplicate_choice"),
        (1, "duplicate_product"),
        (1, "duplicate_follow_up"),
        (2, "missing_product_cards"),
        (2, "missing_expected_product"),
    ]
    assert all(issue["case"] == fixture["id"] and issue["run"] == 1 for issue in issues)


def test_plain_text_and_clarification_have_different_expectations():
    turn = {"message": "Please choose a product."}
    assert check_turn(turn, {"kind": "text"}) == []
    assert check_turn(turn, {"kind": "clarification"}) == [
        {"rule": "missing_clarification", "path": "presentation.clarification"}
    ]
    turn["presentation"] = {"intro": turn["message"], "clarification": True}
    assert check_turn(turn, {"kind": "clarification"}) == []


def test_unavailable_prices_require_display_text():
    product = card()
    product.update(price=None, unavailable_price="Price unavailable")
    turn = {"presentation": {"intro": "Here is the matching product.", "products": [product]}}
    assert check_turn(turn, {"kind": "products"}) == []
    product["unavailable_price"] = ""
    assert check_turn(turn, {"kind": "products"}) == [
        {"rule": "invalid_price", "path": "presentation.products[0].price"}
    ]


def test_unlabeled_price_listing_flags_only_the_matching_card():
    turn = {"presentation": {"intro": "Atlas DDR5 — PHP 900.00.", "products": [card()]}}
    assert check_turn(turn, {}) == []
    turn["presentation"]["intro"] = "- Atlas DDR4 — PHP 900.00."
    assert check_turn(turn, {}) == [
        {
            "rule": "repeated_card_field",
            "path": "presentation.intro.line[1]",
            "conflicts_with": "presentation.products[0].price",
        }
    ]


@pytest.mark.parametrize(
    ("language", "status", "label", "quantity", "suffix"),
    [
        ("en", "In stock at Sagay", "Available quantity", 17, "available"),
        ("ceb", "Gamay na lang ang stock sa Sagay", "Kadaghanon nga available", 1, "ang available"),
        ("tl", "Walang stock sa Sagay", "Bilang na available", 0, "ang available"),
        ("hil", "May stock sa Sagay", "Kadamuon nga available", 42, "ang available"),
    ],
)
def test_stock_evidence_matches_a_card_with_the_same_status_and_count(language, status, label, quantity, suffix):
    product = card(language)
    product["stock"] = f"{status} — {quantity} {suffix}"
    section = {"intro": f"Matching options.\n\n{status}.\n**{label}:**{quantity}.", "products": [product]}
    turn = {"language": language, "presentation": {"sections": [section]}}
    assert check_turn(turn, {}) == [
        {
            "rule": "repeated_card_field",
            "path": "presentation.sections[0].intro.paragraph[2]",
            "conflicts_with": "presentation.sections[0].products[0].stock",
        }
    ]
    for distinct in (
        f"{status}. {label}: {quantity + 1}.",
        f"{status.replace('Sagay', 'Escalante')}. {label}: {quantity}.",
        f"{status}. {label}: {quantity}. Confirm motherboard compatibility before buying.",
    ):
        section["intro"] = f"Matching options.\n\n{distinct}"
        assert check_turn(turn, {}) == []


def test_saved_report_keeps_choice_labels_without_choice_tokens():
    choice = {"label": "Memory", "question": "Show RAM"}
    block = {"choice_context": "opaque", "choice_expires_at": 123, "choices": [choice]}
    presentation = {**block, "sections": [deepcopy(block)]}
    report = {"results": [{"turns": [{"presentation": presentation}]}]}
    remove_choice_context(report)
    assert presentation == {"choices": [choice], "sections": [{"choices": [choice]}]}
