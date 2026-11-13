import sys
from pathlib import Path

import pytest
from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from css import CSSError, translate  # noqa: E402

DOC = etree.fromstring(
    '<r><li class="x y" id="a">1</li><li lang="en-US">2</li><li>3</li><a>A</a><b>B</b></r>'
)


def texts(sel):
    xp, _ = translate(sel)
    return [e.text for e in DOC.getroottree().xpath(xp)]


@pytest.mark.parametrize("sel,expected", [
    ("li.y", ["1"]),
    ("#a", ["1"]),
    ("li[lang|=en]", ["2"]),
    ("li:nth-child(odd)", ["1", "3"]),
    ("li:last-of-type", ["3"]),
    ("li:not([lang])", ["1", "3"]),
    ("a + b", ["B"]),
    ("r > a, b", ["A", "B"]),
])
def test_selectors(sel, expected):
    assert texts(sel) == expected


@pytest.mark.parametrize("sel", ["", "a >", "[x", "p::foo", "a::text b", "a::text, b ::text", "a, b::text"])
def test_invalid(sel):
    with pytest.raises(CSSError):
        translate(sel)
