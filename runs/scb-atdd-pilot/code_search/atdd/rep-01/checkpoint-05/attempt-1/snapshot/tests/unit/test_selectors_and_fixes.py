import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import selectors_ast  # noqa: E402
from code_search import RuleError, expand_template, parse_rules  # noqa: E402
from pattern_rules import ts_parse  # noqa: E402

import pytest  # noqa: E402


def sel(lang, name, src):
    data = src.encode()
    tree = ts_parse(lang, data)
    return [data[n.start_byte:n.end_byte].decode() for n in selectors_ast.find(lang, name, tree.root_node)]


def test_python_selectors():
    src = "class A:\n    def m(self, x=1):\n        return None\n\ndef f(a):\n    raise E(a)\n"
    assert sel("python", "class_declaration", src)[0].startswith("class A")
    assert [s.split("(")[0] for s in sel("python", "method_declaration", src)] == ["def m"]
    assert sel("python", "parameter", src) == ["self", "x=1", "a"]
    assert sel("python", "throw_statement", src) == ["raise E(a)"]
    assert sel("python", "null_literal", src) == ["None"]
    assert sel("python", "argument", src) == ["a"]


def test_javascript_selectors():
    src = "const A = 1;\nlet b = [1, 'x'];\nif (b) { b = a + 2; } else { throw e; }\n"
    assert sel("javascript", "constant_declaration", src) == ["const A = 1;"]
    assert sel("javascript", "variable_declaration", src) == ["let b = [1, 'x'];"]
    assert sel("javascript", "array_literal", src) == ["[1, 'x']"]
    assert sel("javascript", "else_clause", src) == ["else { throw e; }"]
    assert sel("javascript", "operator", src) == ["+"]
    assert sel("javascript", "numeric_literal", src) == ["1", "1", "2"]


def test_cpp_selectors():
    src = "namespace n {\nstruct S { int x; };\nint f(int a) { return a; }\n}\n"
    assert sel("cpp", "struct_declaration", src) == ["struct S { int x; }"]
    assert sel("cpp", "field_declaration", src) == ["int x;"]
    assert sel("cpp", "parameter", src) == ["int a"]
    assert sel("cpp", "function_declaration", src) == ["int f(int a) { return a; }"]
    assert len(sel("cpp", "namespace", src)) == 1


def test_expand_template():
    m = {"match": "f(1, 2)", "captures": {"$X": {"text": "1"}, "$XY": {"text": "2"}}}
    assert expand_template("$XY|$X|$MATCH|$$|$$X|$UNKNOWN", m) == "2|1|f(1, 2)|$|$X|$UNKNOWN"


def test_selector_rule_validation():
    rules = parse_rules([{"id": "s", "kind": "selector", "selector": "comment"}])
    assert rules[0].pattern == "comment" and rules[0].fix is None
    with pytest.raises(RuleError):
        parse_rules([{"id": "s", "kind": "selector", "selector": "nope"}])
