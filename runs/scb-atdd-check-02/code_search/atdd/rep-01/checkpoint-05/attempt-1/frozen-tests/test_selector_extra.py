"""Additional selector / fix tests (implementation phase)."""


def sel(rule_id, selector, langs=None, **extra):
    r = {"id": rule_id, "kind": "selector", "selector": selector, **extra}
    if langs is not None:
        r["languages"] = langs
    return r


def test_cpp_include_does_not_include_newline(runner):
    runner.write("a.cpp", "#include <vector>\nint x;\n")
    out = runner.matches([sel("i", "import")])
    assert [o["match"] for o in out] == ["#include <vector>"]


def test_js_class_keyword_token_is_not_a_declaration(runner):
    runner.write("a.js", "class A { m() { return 1; } }\n")
    out = runner.matches([sel("c", "class_declaration"),
                          sel("m", "method_declaration")])
    assert [(o["rule_id"], o["start"]["col"]) for o in out] == [("c", 1), ("m", 11)]


def test_python_method_vs_function(runner):
    runner.write("a.py", "class C:\n    def m(self):\n        pass\n\ndef f():\n    pass\n")
    out = runner.matches([sel("fn", "function_declaration"),
                          sel("me", "method_declaration")])
    assert [(o["rule_id"], o["start"]["line"]) for o in out] == [("me", 2), ("fn", 5)]


def test_selector_unicode_columns(runner):
    runner.write("a.py", "s = 'é'; f(1)\n")
    out = runner.matches([sel("c", "call_expression")])
    assert out[0]["start"] == {"line": 1, "col": 10}
    assert out[0]["end"] == {"line": 1, "col": 14}


def test_selector_fix_on_nested_calls_skips_inner(runner):
    p = runner.write("a.js", "f(g(1));\n")
    out = runner.matches([sel("c", "call_expression",
                              fix={"kind": "replace", "template": "X"})],
                         ["--apply-fixes"])
    fixes = [(o["applied"], o["skipped_reason"]) for o in out if "event" in o]
    assert fixes == [(True, None), (False, "overlap")]
    assert p.read_text(encoding="utf-8") == "X;\n"
