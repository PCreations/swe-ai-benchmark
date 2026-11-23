"""QA round 1: --text-all yields one normalized line per matched element."""

MULTI = "<r><p>a<b>1</b></p><p>c<b>2</b></p></r>"

NESTED = """<root>
  <div>
    <section>
      <p>
          hello
      </p>
      <span>
        <b>   world   </b>
      </span>
    </section>
  </div>
</root>
"""


def _lines(out):
    return [l for l in out.splitlines() if l.strip()]


def test_xpath_text_all_multiple_elements_one_line_each(run):
    p = run(["--text-all", "//p"], MULTI)
    assert p.returncode == 0, p.stderr
    ls = _lines(p.stdout)
    assert len(ls) == 2, ls
    assert "a" in ls[0] and "1" in ls[0]
    assert "c" in ls[1] and "2" in ls[1]


def test_css_text_all_multiple_elements_one_line_each(run):
    p = run(["--css", "--text-all", "p"], MULTI)
    assert p.returncode == 0, p.stderr
    ls = _lines(p.stdout)
    assert len(ls) == 2, ls
    assert "a" in ls[0] and "1" in ls[0]
    assert "c" in ls[1] and "2" in ls[1]


def test_text_all_deeply_nested_whitespace_collapsed(run):
    p = run(["--text-all", "//div"], NESTED)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "hello world"


def test_css_text_all_deeply_nested_whitespace_collapsed(run):
    p = run(["--css", "--text-all", "div"], NESTED)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "hello world"
