import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import code_search  # noqa: E402
import selectors_map  # noqa: E402


def _rule(**kw):
    raw = {"id": "r", "kind": "selector", **kw}
    return code_search._parse_rule(raw, 0)


def _texts(selector, language, text):
    rule = _rule(selector=selector, languages=[language])
    return [m.data["match"] for m in code_search.search_file("f", text, language, [rule])]


@pytest.mark.parametrize("selector,language,text,expected", [
    ("method_declaration", "python", "class A:\n    def m(self): pass\ndef f(): pass\n",
     ["def m(self): pass"]),
    ("parameter", "python", "def f(a, b=1): pass\n", ["a", "b=1"]),
    ("argument", "javascript", "f(1, x);\n", ["1", "x"]),
    ("constant_declaration", "javascript", "const a = 1; let b = 2;\n", ["const a = 1;"]),
    ("string_literal", "cpp", 'auto s = "hi";\n', ['"hi"']),
    ("struct_declaration", "cpp", "struct S { int x; };\n", ["struct S { int x; }"]),
    ("field_declaration", "cpp", "struct S { int x; };\n", ["int x;"]),
    ("numeric_literal", "python", "x = 1 + 2.5\n", ["1", "2.5"]),
    ("null_literal", "javascript", "let a = null;\n", ["null"]),
])
def test_selector_mappings(selector, language, text, expected):
    assert _texts(selector, language, text) == expected


def test_all_selector_names_have_tables():
    for table in selectors_map.TABLES.values():
        assert set(table) == set(selectors_map.SELECTOR_NAMES)


def test_selector_rejects_pattern_field():
    with pytest.raises(code_search.RuleError):
        _rule(selector="comment", pattern="x")


def test_template_unknown_placeholder_left_verbatim():
    rule = code_search._parse_rule(
        {"id": "r", "kind": "exact", "pattern": "abc",
         "fix": {"kind": "replace", "template": "$NOPE-$MATCH-$$"}}, 0)
    [m] = code_search.search_file("f.py", "abc\n", "python", [rule])
    assert code_search.expand_template(rule.fix_template, m) == "$NOPE-abc-$"
