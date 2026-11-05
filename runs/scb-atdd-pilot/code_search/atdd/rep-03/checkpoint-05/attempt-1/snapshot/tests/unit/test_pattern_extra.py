"""Additional pattern-rule tests (beyond the acceptance suite)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))

from conftest import Runner  # noqa: E402


def test_optional_argument_in_call(tmp_path):
    r = Runner(tmp_path)
    r.write("a.py", "foo(a, b)\nfoo(a)\n")
    res = r.matches([{"id": "o", "kind": "pattern", "pattern": "foo($A, $B?)"}])
    assert [(x["match"], sorted(x["captures"])) for x in res] == [
        ("foo(a, b)", ["$A", "$B"]),
        ("foo(a)", ["$A"]),
    ]


def test_nested_same_rule_reports_outermost_only(tmp_path):
    r = Runner(tmp_path)
    r.write("a.js", "f(g(1));\n")
    res = r.matches([{"id": "c", "kind": "pattern", "pattern": "$F($X)"}])
    assert [x["match"] for x in res] == ["f(g(1))"]


def test_cpp_binary_expression(tmp_path):
    r = Runner(tmp_path)
    r.write("a.cpp", "int f() { return b + c; }\n")
    res = r.matches([{"id": "b", "kind": "pattern", "pattern": "$A + $B",
                      "languages": ["cpp"]}])
    assert [x["match"] for x in res] == ["b + c"]


def test_invalid_pattern_is_rule_error(tmp_path):
    r = Runner(tmp_path)
    proc = r.run([{"id": "bad", "kind": "pattern", "pattern": "foo(("}])
    assert proc.returncode == 2
