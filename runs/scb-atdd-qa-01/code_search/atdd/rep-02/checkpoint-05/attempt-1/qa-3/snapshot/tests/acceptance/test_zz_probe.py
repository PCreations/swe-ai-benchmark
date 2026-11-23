import pytest
from test_more_langs import run, write

PATS = [
    ("$$($SEL)", "b.js", '$("div");\n'),
    ("$$($S).hide();", "b.js", '$("div").hide();\n'),
    ("printf(\"$$%d\", $N);", "c.cpp", 'void m() {\n  printf("$%d", n);\n}\n'),
    ("let $$el = $V", "a.js", "let $el = 1;\n"),
    ("foo($A, $B?)", "a.py", "foo(1, 2)\nfoo(3)\n"),
    ("import $M as $N?", "a.py", "import os\nimport os as o\n"),
    ("from $M import $A as $B?", "a.py", "from m import a\n"),
    ("try:\n    pass\nexcept $E as $N?:\n    pass", "a.py", "try:\n    pass\nexcept E:\n    pass\n"),
    ("try {} catch ($E?) {}", "b.js", "try {} catch {}\n"),
    ("return $X?", "b.js", "function f() { return; }\n"),
    ("$A && $B", "b.js", "if (x && y) {}\n"),
    ("$A = $B?", "a.py", "x = 1\n"),
    ("let $A = $B?;", "b.js", "let x;\n"),
    ("const $$ = $X", "b.js", "const $ = 1;\n"),
    ("$X.$$y", "b.js", "a.$y;\n"),
    ("\"$$\"", "a.py", 'x = "$"\n'),
    ("'$$'", "a.py", "x = '$'\n"),
    ("$F($$)", "b.js", "f($);\n"),
    ("var $$ = $X;", "b.js", "var $ = 1;\n"),
]


@pytest.mark.parametrize("pat,fname,src", PATS)
def test_probe(tmp_path, pat, fname, src):
    repo = tmp_path / "repo"
    write(repo / fname, src)
    rules = [{"id": "r", "kind": "pattern", "pattern": pat,
              "fix": {"kind": "replace", "template": "$$X"}}]
    p = run(repo, rules, tmp_path, ["--dry-run"])
    assert p.returncode == 0, p.stderr.decode()[-500:]
    assert p.stdout.decode().strip() != ""
