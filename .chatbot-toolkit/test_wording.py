import pytest
from build_wording import approval_hash, compile_wording

CONTRACT = {
    "version": 1,
    "templates": {"stock": {"source": "Sagay: {item}", "fields": ["item"]}},
    "example_ids": ["clarification"],
}


def compile_entry(text: str, approved: str | None = None) -> dict:
    return compile_wording(
        CONTRACT,
        {
            "version": 1,
            "entries": [
                {
                    "kind": "templates",
                    "id": "stock",
                    "language": "hil",
                    "text": text,
                    "approved_sha256": approved,
                }
            ],
        },
    )


def test_drafts_are_excluded_and_approval_binds_exact_wording():
    text = "Sa Sagay: {item}"
    approved = approval_hash("templates", "stock", "hil", text)

    assert compile_entry(text)["templates"] == {}
    assert compile_entry(text, approved)["templates"]["hil"]["stock"] == {"text": text, "approved_sha256": approved}
    with pytest.raises(ValueError, match="Approval is stale"):
        compile_entry(f"{text}.", approved)


@pytest.mark.parametrize(
    ("text", "error"),
    [("Sa Sagay", "Placeholder mismatch"), ("Sa Cadiz: {item}", "Protected term"), ("Sa Sagay: {item!r}", "syntax")],
)
def test_invalid_wording_contract_is_rejected(text, error):
    with pytest.raises(ValueError, match=error):
        compile_entry(text)
