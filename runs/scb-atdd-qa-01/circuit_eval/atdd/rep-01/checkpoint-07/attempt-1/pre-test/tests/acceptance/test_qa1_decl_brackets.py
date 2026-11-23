"""QA round 1: a declaration with a single bracketed index (``a[0]``) is not
a valid vector declaration -- the spec only allows ``v[msb:lsb]``. It must be
rejected as a CircParseError (exit 2) with a location pointing to the
declaration line."""
import pytest


@pytest.mark.parametrize(
    "text,line",
    [
        ("input a[0]\noutput y\ny = a\n", 1),
        ("input a[3]\noutput y\ny = a[3]\n", 1),
        ("input a\noutput y[0]\ny = a\n", 2),
        ("input a\nwire t[1]\noutput y\nt = a\ny = t\n", 2),
        ("input a b[0]\noutput y\ny = a\n", 1),
    ],
)
def test_single_index_declaration_is_parse_error(run, circ, text, line):
    name = circ(text, name="brackets.circ")
    r = run("check", name, "--json")
    assert r.code == 2, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    err = data["error"]
    assert err["type"] == "CircParseError"
    assert err["file"] == "brackets.circ"
    assert err["line"] == line
    assert isinstance(err["col"], int) and err["col"] >= 1


def test_single_index_declaration_without_json(run, circ):
    name = circ("input a[0]\noutput y\ny = a\n", name="brackets.circ")
    r = run("check", name)
    assert r.code == 2
