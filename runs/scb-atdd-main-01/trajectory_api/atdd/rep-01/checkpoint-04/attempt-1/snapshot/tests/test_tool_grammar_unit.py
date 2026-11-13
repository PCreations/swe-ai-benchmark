"""Unit tests for the EBNF engine in tool_grammar.py (no server needed)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from tool_grammar import GrammarError, compile_grammar, extract_tool_calls  # noqa: E402


def calls(grammar, content):
    return [(c["name"], c["args_raw"], c["span"]["start"], c["span"]["end"])
            for c in extract_tool_calls(compile_grammar(grammar), content)]


def test_spec_example_xml_with_special_sequence_and_builtins():
    g = ("TOOL_CALL = '<tool ', TOOL_NAME, ' args=\"', TOOL_ARGS, '\"/>'; "
         "TOOL_NAME = letter , { letter | digit | '_' }; "
         "TOOL_ARGS = { ? any char except '\"' ? };")
    assert calls(g, 'x <tool search_wiki args="q=Euler characteristic"/>') == [
        ("search_wiki", "q=Euler characteristic", 2, 51)]


def test_spec_example_fenced_with_escapes():
    g = ("TOOL_CALL = '```tool\\n', TOOL_NAME, '\\n', TOOL_ARGS, '\\n```'; "
         "TOOL_NAME = { letter | digit | '_' }; "
         "TOOL_ARGS = { ? any char except backticks ? };")
    assert calls(g, "a ```tool\nrun\n{\"x\": 1}\n``` b") == [("run", "{\"x\": 1}", 2, 26)]


def test_comments_exception_and_recursion():
    g = ("(* call *) TOOL_CALL = '(', TOOL_NAME, ' ', TOOL_ARGS, ')';\n"
         "TOOL_NAME = word - 'skip';\n"
         "word = letter, { letter };\n"
         "TOOL_ARGS = item, [ ',', TOOL_ARGS_REST ];\n"
         "TOOL_ARGS_REST = item, [ ',', TOOL_ARGS_REST ];\n"
         "item = digit, { digit };\n")
    assert calls(g, "(skip 1) (add 1,22,3) (bad x)") == [("add", "1,22,3", 9, 21)]


def test_missing_reference_to_required_rules_is_invalid():
    with pytest.raises(GrammarError):
        compile_grammar("TOOL_CALL = 'x'; TOOL_NAME = 'a'; TOOL_ARGS = 'b';")


@pytest.mark.parametrize("bad", ["", "TOOL_CALL = ;;", "TOOL_CALL = ( 'a' ;", "= 'a';"])
def test_unparseable(bad):
    with pytest.raises(GrammarError):
        compile_grammar(bad)


def test_deterministic_and_non_overlapping():
    g = ('TOOL_CALL = "[[", TOOL_NAME, ":", TOOL_ARGS, "]]"; TOOL_NAME = letter, {letter};'
         'TOOL_ARGS = { ? any char except "]" ? };')
    content = "[[a:[[b:1]]"
    assert calls(g, content) == [("a", "[[b:1", 0, 11)]
    assert calls(g, content) == calls(g, content)
