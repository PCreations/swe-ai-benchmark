"""Checkpoint: --json export, output precedence, XPath union."""
import json

DOC = "<r><a>alpha</a><b>beta<i>inner</i></b><a>gamma</a></r>"
SPACED = "<r><a> x <i> y </i></a><b> z </b><c> w </c></r>"


def _lines(out):
    return [l for l in out.splitlines() if l.strip()]


# ---------- JSON export ----------

def test_json_exports_all_elements_as_array(run):
    p = run(["--json", "//a"], DOC)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == [{"a": "alpha"}, {"a": "gamma"}]


def test_json_short_flag(run):
    p = run(["-j", "//a"], DOC)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == [{"a": "alpha"}, {"a": "gamma"}]


def test_json_uses_immediate_text_only(run):
    p = run(["--json", "//b"], DOC)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == [{"b": "beta"}]


def test_json_default_two_space_indent(run):
    p = run(["--json", "//a"], DOC)
    assert p.returncode == 0, p.stderr
    expected = json.dumps([{"a": "alpha"}, {"a": "gamma"}], indent=2)
    assert p.stdout.strip() == expected


def test_json_compact_zero_indent(run):
    p = run(["--json", "--compact", "//a"], DOC)
    assert p.returncode == 0, p.stderr
    data = [{"a": "alpha"}, {"a": "gamma"}]
    assert json.loads(p.stdout) == data
    for line in p.stdout.splitlines():
        assert line == line.lstrip(), repr(line)
    assert p.stdout.strip() == json.dumps(data, indent=0)


def test_json_first_returns_single_element_array(run):
    p = run(["--json", "--first", "//a"], DOC)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == [{"a": "alpha"}]


def test_json_mixed_tags_in_document_order(run):
    p = run(["-j", "/r/*"], DOC)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == [
        {"a": "alpha"}, {"b": "beta"}, {"a": "gamma"}
    ]


def test_json_no_effect_on_text_results(run):
    p = run(["--json", "//a/text()"], DOC)
    assert p.returncode == 0, p.stderr
    assert _lines(p.stdout) == ["alpha", "gamma"]


def test_json_no_effect_on_attribute_results(run):
    p = run(["--json", "//e/@k"], '<r><e k="v1"/><e k="v2"/></r>')
    assert p.returncode == 0, p.stderr
    assert _lines(p.stdout) == ["v1", "v2"]


def test_text_takes_precedence_over_json(run):
    p = run(["--json", "--text", "//b"], DOC)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "beta"


def test_text_all_takes_precedence_over_json(run):
    p = run(["--json", "--text-all", "//b"], DOC)
    assert p.returncode == 0, p.stderr
    out = p.stdout.strip()
    assert "beta" in out and "inner" in out
    assert not out.startswith("[")


def test_json_ignored_in_css_mode(run):
    p = run(["--css", "--json", "a"], DOC)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "<a>alpha</a>"


def test_json_works_with_json_input(run):
    p = run(["--json", "//name"], '{"name": "bob"}')
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == [{"name": "bob"}]


# ---------- XPath union ----------

def test_union_text_flag_applies_across_union(run):
    p = run(["--text", "//a | //b"], DOC)
    assert p.returncode == 0, p.stderr
    assert _lines(p.stdout) == ["alpha", "beta", "gamma"]


def test_union_text_all_concatenates_into_one_line(run):
    p = run(["--text-all", "//a | //b"], SPACED)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "x y z"
    assert len(_lines(p.stdout)) == 1


def test_union_text_all_with_first_uses_first_match_only(run):
    p = run(["--text-all", "--first", "//b | //a"], SPACED)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "x y"


def test_union_with_text_subpath_makes_text_flag_noop(run):
    # //b is rendered as in auto-format mode (all its text), not direct text.
    p = run(["--text", "//a[1]/text() | //b"], DOC)
    assert p.returncode == 0, p.stderr
    assert _lines(p.stdout) == ["alpha", "betainner"]


def test_union_with_text_subpath_makes_text_all_noop(run):
    p = run(["--text-all", "//a/text() | //b"], DOC)
    assert p.returncode == 0, p.stderr
    assert _lines(p.stdout) == ["alpha", "betainner", "gamma"]


def test_union_json_export(run):
    p = run(["--json", "//b | //a"], DOC)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == [
        {"a": "alpha"}, {"b": "beta"}, {"a": "gamma"}
    ]


def test_css_pipe_is_not_xpath_union(run):
    p = run(["--css", "a | b"], DOC)
    assert p.returncode == 1
    assert p.stdout == ""
    assert "css" in p.stderr.lower()


def test_css_xpath_style_union_rejected(run):
    p = run(["--css", "//a | //b"], DOC)
    assert p.returncode == 1
    assert p.stdout == ""
    assert "css" in p.stderr.lower()
