import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pattern_rules import ByteToChar, PatternMatcher, expand_pattern, ts_parse  # noqa: E402


def find(pattern, lang, src):
    data = src.encode("utf-8")
    tree = ts_parse(lang, data)
    return [
        (data[s:e].decode(), {k: [data[n.start_byte:n.end_byte].decode() for n in v] for k, v in b.items()})
        for s, e, b in PatternMatcher(pattern).find(lang, data, tree.root_node)
    ]


def test_expand_optional_removes_adjacent_comma():
    variants, names = expand_pattern("f($A, $B?)")
    assert variants == ["f(__MV_A__, __MV_B__)", "f(__MV_A__)"]
    assert names == {"__MV_A__": "$A", "__MV_B__": "$B"}


def test_double_dollar_is_literal():
    variants, names = expand_pattern("$$.x($A)")
    assert variants == ["$.x(__MV_A__)"] and names == {"__MV_A__": "$A"}


def test_operator_must_match():
    assert [m for m, _ in find("$A + $B", "python", "a - b\nc + d\n")] == ["c + d"]


def test_cpp_statement_pattern():
    got = find("int $V = $E;", "cpp", "void f() { int y = 3; long z = 4; }")
    assert got == [("int y = 3;", {"$V": ["y"], "$E": ["3"]})]


def test_invalid_pattern_for_language_matches_nothing():
    assert find("def $F(:", "python", "def f(): pass\n") == []


def test_byte_to_char_mapping():
    text = "é€x"
    m = ByteToChar(text, text.encode("utf-8"))
    assert [m(0), m(2), m(5), m(6)] == [0, 1, 2, 3]
