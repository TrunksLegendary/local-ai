import pytest

from assistant.answer import judge
from assistant.store import Hit

HITS = [Hit("text a", "a.md", 0, 0.9), Hit("text b", "b.pdf", 12, 0.8)]


@pytest.mark.parametrize(
    "raw, truncated, doubt",
    [
        ("Paris.\nSTATUS: GENERAL", False, ""),
        ("Blue [2].\nSTATUS: NOTES", False, ""),
        ("Blue.\n\n**STATUS: notes**", False, "cited none"),
        ("Blue [7].\nSTATUS: NOTES", False, "cited none"),
        ("Paris.", False, "did not rate"),
        ("Hmm.\nSTATUS: UNSURE", False, "not sure"),
        ("Hmm.\nSTATUS: TOO_HARD", False, "too hard"),
        ("Half an ans", True, "cut off"),
        ("", False, "no answer"),
        ("STATUS: GENERAL", False, "no answer"),
    ],
)
def test_confidence(raw, truncated, doubt):
    result = judge(raw, truncated, HITS)
    assert (doubt in result.doubt) if doubt else result.doubt == ""
    assert "STATUS" not in result.text


def test_citations_are_matched_to_sources():
    result = judge("One [1, 2].\nSTATUS: NOTES (cited)", False, HITS)
    assert [(n, h.label) for n, h in result.sources] == [(1, "a.md"), (2, "b.pdf, page 12")]
