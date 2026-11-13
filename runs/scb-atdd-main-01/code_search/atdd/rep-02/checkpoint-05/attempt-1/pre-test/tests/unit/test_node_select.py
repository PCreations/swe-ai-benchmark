"""Unit tests for selector node detection heuristics (node_select)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import node_select  # noqa: E402


def texts(src, lang, sel):
    return [src[s:e] for s, e in node_select.select(src, lang, sel)]


def test_js_cpp_comments():
    src = "a(); // one\n/* two */ b();\n"
    assert texts(src, "javascript", "comment") == ["// one", "/* two */"]
    assert texts(src, "cpp", "comment") == ["// one", "/* two */"]


def test_comment_markers_inside_strings_ignored():
    assert texts("s = '# no'  # yes\n", "python", "comment") == ["# yes"]
    assert texts('s = "// no"; // yes\n', "javascript", "comment") == ["// yes"]


def test_cpp_function_and_calls():
    src = "int add(int a, int b) { return helper(a) + b; }\n"
    assert texts(src, "cpp", "function_declaration") == [src.rstrip("\n")]
    assert texts(src, "cpp", "call_expression") == ["helper(a)"]
    assert texts(src, "cpp", "parameter") == ["int a", "int b"]


def test_js_if_else_and_loops():
    src = "if (a) { f(); } else { g(); }\nfor (;;) { break; }\n"
    assert texts(src, "javascript", "if_statement") == ["if (a) { f(); } else { g(); }"]
    assert texts(src, "javascript", "else_clause") == ["else { g(); }"]
    assert texts(src, "javascript", "break_statement") == ["break;"]


def test_python_elif_not_separate_if():
    src = "if a:\n    x = 1\nelif b:\n    x = 2\n"
    assert texts(src, "python", "if_statement") == [src.rstrip("\n")]


def test_python_syntax_error_falls_back_without_crashing():
    src = "def broken(:\n    return 1\n"
    node_select.select_all(src, "python")
