"""QA round 1: in --css mode, '|' is CSS query text, never an XPath union.

QA observed that `--css 'a|b'` (no surrounding spaces) leaked an XPath
evaluation error ("xpath evaluation failed: Undefined namespace prefix").
cssselect parses `a|b` as a namespace-qualified type selector; the program
must handle it as a CSS query: either it yields no union results, or the
selector is rejected with a CSS selector error (exit code 1, empty stdout).
It must never surface an XPath error, nor return XPath-union results.
"""
import pytest

DOC = "<r><a>alpha</a><b>beta<i>inner</i></b><a>gamma</a></r>"


def _assert_css_handling(p):
    assert "xpath" not in p.stderr.lower(), p.stderr
    if p.returncode == 0:
        # Not an XPath union: none of the a/b matches may be printed.
        for word in ("alpha", "beta", "gamma", "inner"):
            assert word not in p.stdout, p.stdout
    else:
        assert p.returncode == 1, p.stderr
        assert p.stdout == ""
        assert "css" in p.stderr.lower(), p.stderr


@pytest.mark.parametrize("query", ["a|b", "r|a", "b|a"])
def test_css_pipe_not_treated_as_xpath_union(run, query):
    p = run(["--css", query], DOC)
    _assert_css_handling(p)


@pytest.mark.parametrize("query", ["a|b", "r|a"])
def test_css_pipe_text_all_not_xpath_union(run, query):
    p = run(["--css", "--text-all", query], DOC)
    _assert_css_handling(p)


def test_css_pipe_text_not_xpath_union(run):
    p = run(["--css", "--text", "a|b"], DOC)
    _assert_css_handling(p)


def test_css_pipe_json_not_xpath_union(run):
    p = run(["--css", "--json", "a|b"], DOC)
    _assert_css_handling(p)
