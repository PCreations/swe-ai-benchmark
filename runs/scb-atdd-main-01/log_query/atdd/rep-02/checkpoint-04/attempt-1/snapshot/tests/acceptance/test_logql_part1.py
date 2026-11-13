import json

import pytest

from conftest import SAMPLE_LINES, assert_error, assert_ok, run_cli

RECORDS = [json.loads(line) for line in SAMPLE_LINES]


# ---------------------------------------------------------------- spec examples


def test_example1_basic_projection(query):
    out = assert_ok(query("SELECT level, message FROM logs"))
    assert out == [
        {"level": "INFO", "message": "ok"},
        {"level": "ERROR", "message": "boom"},
        {"level": "WARN", "message": None},
        {"level": "INFO", "message": None},
        {"level": "INFO", "message": None},
    ]


def test_example2_select_star_numeric_filter(query):
    out = assert_ok(query("SELECT * FROM logs WHERE http.status >= 500"))
    assert out == [RECORDS[1], RECORDS[2]]


def test_example3_and_binds_tighter_than_or(query):
    out = assert_ok(
        query(
            'SELECT level FROM logs WHERE level = "ERROR" OR level = "WARN" AND service = "worker"'
        )
    )
    assert out == [{"level": "ERROR"}, {"level": "WARN"}]


def test_example4_null_equality(query):
    out = assert_ok(query("SELECT service FROM logs WHERE message = null"))
    assert out == [{"service": "worker"}, {"service": "api"}, {"service": "web"}]


def test_example5_dotted_selection(query):
    out = assert_ok(
        query('SELECT http.status, meta.tags FROM logs WHERE level = "INFO"')
    )
    assert out == [
        {"http.status": 200, "meta.tags": None},
        {"http.status": "404", "meta.tags": None},
        {"http.status": None, "meta.tags": ["a", "b"]},
    ]


# ---------------------------------------------------------------- CLI behaviour


def test_select_star_no_where_returns_all(query):
    out = assert_ok(query("SELECT * FROM logs"))
    assert out == RECORDS


def test_stdout_is_json_array_only(query):
    res = query("SELECT level FROM logs")
    assert res.returncode == 0
    parsed = json.loads(res.stdout)
    assert isinstance(parsed, list)


def test_empty_result_is_empty_array(query):
    out = assert_ok(query('SELECT level FROM logs WHERE level = "NOPE"'))
    assert out == []


def test_output_file_written(sample_file, tmp_path):
    out_path = tmp_path / "out.json"
    res = run_cli(
        [
            "--log-file",
            str(sample_file),
            "--query",
            'SELECT level FROM logs WHERE level = "WARN"',
            "--output",
            str(out_path),
        ]
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert json.loads(out_path.read_text(encoding="utf-8")) == [{"level": "WARN"}]


def test_output_file_errors_still_go_to_stderr(sample_file, tmp_path):
    out_path = tmp_path / "out.json"
    res = run_cli(
        [
            "--log-file",
            str(sample_file),
            "--query",
            "SELECT level FROM nothere",
            "--output",
            str(out_path),
        ]
    )
    assert_error(res)


def test_blank_and_whitespace_lines_ignored(make_file, query):
    f = make_file(
        '{"a":1}\n\n   \n\t\n{"a":2}\n  \n'
    )
    out = assert_ok(query("SELECT a FROM logs", log_file=f))
    assert out == [{"a": 1}, {"a": 2}]


def test_empty_file_returns_empty_array(make_file, query):
    f = make_file("")
    assert assert_ok(query("SELECT * FROM logs", log_file=f)) == []


def test_file_without_trailing_newline(make_file, query):
    f = make_file('{"a":1}\n{"a":2}')
    assert assert_ok(query("SELECT a FROM logs", log_file=f)) == [{"a": 1}, {"a": 2}]


def test_unicode_preserved(make_file, query):
    f = make_file([{"msg": "héllo ✓ 日本"}])
    out = assert_ok(query('SELECT msg FROM logs WHERE msg = "héllo ✓ 日本"', log_file=f))
    assert out == [{"msg": "héllo ✓ 日本"}]


def test_missing_log_file_errors(tmp_path):
    res = run_cli(
        ["--log-file", str(tmp_path / "missing.ndjson"), "--query", "SELECT * FROM logs"]
    )
    assert_error(res)


def test_missing_query_arg_errors(sample_file):
    res = run_cli(["--log-file", str(sample_file)])
    assert res.returncode != 0
    assert res.stdout.strip() == ""


def test_missing_log_file_arg_errors():
    res = run_cli(["--query", "SELECT * FROM logs"])
    assert res.returncode != 0
    assert res.stdout.strip() == ""


def test_invalid_json_line_errors(make_file, query):
    f = make_file('{"a":1}\n{not json}\n')
    assert_error(query("SELECT a FROM logs", log_file=f))


# ---------------------------------------------------------------- parsing


def test_keywords_case_insensitive(query):
    out = assert_ok(
        query('select level from logs where level = "WARN" or LEVEL = "x" aNd level = "y"')
    )
    assert out == [{"level": "WARN"}]


def test_literal_keywords_case_insensitive(make_file, query):
    f = make_file([{"b": True, "n": None}, {"b": False, "n": 1}])
    assert assert_ok(query("SELECT b FROM logs WHERE b = TRUE", log_file=f)) == [{"b": True}]
    assert assert_ok(query("SELECT b FROM logs WHERE b = False", log_file=f)) == [{"b": False}]
    assert assert_ok(query("SELECT b FROM logs WHERE n = NULL", log_file=f)) == [{"b": True}]


def test_identifiers_case_sensitive(query):
    out = assert_ok(query("SELECT Level FROM logs WHERE Level = null"))
    assert out == [{"Level": None}] * 5


def test_whitespace_flexible(query):
    out = assert_ok(
        query('  SELECT\tlevel ,message\nFROM   logs\n WHERE(level="ERROR")  ')
    )
    assert out == [{"level": "ERROR", "message": "boom"}]


def test_no_whitespace_around_operators(query):
    out = assert_ok(query("SELECT level FROM logs WHERE http.status>=500"))
    assert out == [{"level": "ERROR"}, {"level": "WARN"}]


def test_parentheses_override_precedence(query):
    out = assert_ok(
        query(
            'SELECT level FROM logs WHERE (level = "ERROR" OR level = "WARN") AND service = "worker"'
        )
    )
    assert out == [{"level": "WARN"}]


def test_nested_parentheses(query):
    out = assert_ok(
        query(
            'SELECT level FROM logs WHERE ((level = "INFO") AND ((service = "api") OR (service = "web")))'
        )
    )
    assert out == [{"level": "INFO"}, {"level": "INFO"}]


def test_chained_and_or(query):
    out = assert_ok(
        query(
            'SELECT service FROM logs WHERE level = "INFO" AND service != null AND service = "web" OR level = "WARN"'
        )
    )
    assert out == [{"service": "worker"}, {"service": "web"}]


def test_string_escapes(make_file, query):
    f = make_file([{"m": 'say "hi"'}, {"m": "back\\slash"}, {"m": "plain"}])
    assert assert_ok(query(r'SELECT m FROM logs WHERE m = "say \"hi\""', log_file=f)) == [
        {"m": 'say "hi"'}
    ]
    assert assert_ok(query(r'SELECT m FROM logs WHERE m = "back\\slash"', log_file=f)) == [
        {"m": "back\\slash"}
    ]


def test_string_with_keywords_and_symbols(make_file, query):
    f = make_file([{"m": "a AND b OR (c) = 'd', <e>"}])
    out = assert_ok(query('SELECT m FROM logs WHERE m = "a AND b OR (c) = \'d\', <e>"', log_file=f))
    assert out == [{"m": "a AND b OR (c) = 'd', <e>"}]


def test_negative_and_decimal_numbers(make_file, query):
    f = make_file([{"v": -5}, {"v": 0}, {"v": 1.5}, {"v": 2}])
    assert assert_ok(query("SELECT v FROM logs WHERE v < 0", log_file=f)) == [{"v": -5}]
    assert assert_ok(query("SELECT v FROM logs WHERE v > -5.5 AND v <= 1.5", log_file=f)) == [
        {"v": -5},
        {"v": 0},
        {"v": 1.5},
    ]
    assert assert_ok(query("SELECT v FROM logs WHERE v = 2.0", log_file=f)) == [{"v": 2}]


def test_underscore_and_digit_identifiers(make_file, query):
    f = make_file([{"_a1": {"b_2": 7}}])
    assert assert_ok(query("SELECT _a1.b_2 FROM logs WHERE _a1.b_2 = 7", log_file=f)) == [
        {"_a1.b_2": 7}
    ]


def test_deep_dotted_path(make_file, query):
    f = make_file([{"a": {"b": {"c": {"d": "x"}}}}, {"a": {"b": 1}}])
    out = assert_ok(query("SELECT a.b.c.d FROM logs", log_file=f))
    assert out == [{"a.b.c.d": "x"}, {"a.b.c.d": None}]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT level FROM other",
        "SELECT level FROM LOGS",
        "SELECT level FROM Logs",
        "SELECT level, level FROM logs",
        "SELECT http.status, http.status FROM logs",
        "SELECT FROM logs",
        "SELECT level FROM",
        "SELECT level logs",
        "FROM logs",
        "",
        "SELECT level, FROM logs",
        "SELECT *, level FROM logs",
        "SELECT level FROM logs WHERE",
        "SELECT level FROM logs WHERE level",
        "SELECT level FROM logs WHERE level =",
        'SELECT level FROM logs WHERE level == "x"',
        'SELECT level FROM logs WHERE level <> "x"',
        "SELECT level FROM logs WHERE level = 'INFO'",
        'SELECT level FROM logs WHERE level = "unterminated',
        'SELECT level FROM logs WHERE level = "bad\\nescape"',
        "SELECT level FROM logs WHERE status = 1e3",
        "SELECT level FROM logs WHERE status = 01",
        "SELECT level FROM logs WHERE status = 1.",
        "SELECT level FROM logs WHERE status = .5",
        "SELECT level FROM logs WHERE status = +1",
        'SELECT level FROM logs WHERE (level = "INFO"',
        'SELECT level FROM logs WHERE level = "INFO")',
        'SELECT level FROM logs WHERE level = "INFO" AND',
        'SELECT level FROM logs WHERE level = "INFO" OR OR level = "x"',
        'SELECT level FROM logs WHERE "INFO" = level',
        "SELECT level FROM logs WHERE level = other",
        'SELECT level FROM logs WHERE level = "INFO" extra',
        "SELECT level FROM logs extra",
        "SELECT 1level FROM logs",
        "SELECT http. FROM logs",
        "SELECT .status FROM logs",
        "SELECT http..status FROM logs",
        "SELECT level FROM logs WHERE ()",
        'SELECT level FROM logs WHERE level = "a" ;',
    ],
)
def test_invalid_queries_error(query, sql):
    assert_error(query(sql))


# ---------------------------------------------------------------- semantics


def test_type_mismatch_is_false(query):
    # status "500" is a string; numeric compare must not match it
    out = assert_ok(query("SELECT level FROM logs WHERE status = 500"))
    assert out == []
    out = assert_ok(query('SELECT level FROM logs WHERE status = "500"'))
    assert out == [{"level": "ERROR"}]
    out = assert_ok(query("SELECT level FROM logs WHERE status > 100"))
    assert out == [{"level": "INFO"}, {"level": "WARN"}]


def test_not_equal_type_mismatch_is_false(make_file, query):
    f = make_file([{"v": 1}, {"v": "1"}, {"v": True}, {"v": None}, {}])
    out = assert_ok(query("SELECT v FROM logs WHERE v != 2", log_file=f))
    assert out == [{"v": 1}]
    out = assert_ok(query('SELECT v FROM logs WHERE v != "x"', log_file=f))
    assert out == [{"v": "1"}]
    out = assert_ok(query("SELECT v FROM logs WHERE v != false", log_file=f))
    assert out == [{"v": True}]


def test_string_lexicographic(make_file, query):
    f = make_file([{"s": "apple"}, {"s": "banana"}, {"s": "Banana"}, {"s": "b"}])
    out = assert_ok(query('SELECT s FROM logs WHERE s > "b"', log_file=f))
    assert out == [{"s": "banana"}]
    out = assert_ok(query('SELECT s FROM logs WHERE s <= "b"', log_file=f))
    assert out == [{"s": "apple"}, {"s": "Banana"}, {"s": "b"}]


def test_numeric_comparisons_all_ops(make_file, query):
    f = make_file([{"n": 1}, {"n": 2}, {"n": 3}])
    cases = {
        "=": [2],
        "!=": [1, 3],
        "<": [1],
        "<=": [1, 2],
        ">": [3],
        ">=": [2, 3],
    }
    for op, expected in cases.items():
        out = assert_ok(query(f"SELECT n FROM logs WHERE n {op} 2", log_file=f))
        assert out == [{"n": v} for v in expected], op


def test_int_float_compare_numerically(make_file, query):
    f = make_file(['{"n":10}', '{"n":9.5}', '{"n":10.0}'])
    out = assert_ok(query("SELECT n FROM logs WHERE n >= 10", log_file=f))
    assert len(out) == 2
    assert [r["n"] for r in out] == [10, 10.0]


def test_booleans_equality_only(make_file, query):
    f = make_file([{"b": True}, {"b": False}])
    assert assert_ok(query("SELECT b FROM logs WHERE b = true", log_file=f)) == [{"b": True}]
    assert assert_ok(query("SELECT b FROM logs WHERE b != true", log_file=f)) == [{"b": False}]
    for op in ["<", "<=", ">", ">="]:
        assert assert_ok(query(f"SELECT b FROM logs WHERE b {op} true", log_file=f)) == [], op
        assert assert_ok(query(f"SELECT b FROM logs WHERE b {op} false", log_file=f)) == [], op


def test_booleans_not_equal_to_numbers(make_file, query):
    f = make_file([{"b": True}, {"b": False}, {"b": 1}, {"b": 0}])
    assert assert_ok(query("SELECT b FROM logs WHERE b = 1", log_file=f)) == [{"b": 1}]
    assert assert_ok(query("SELECT b FROM logs WHERE b = 0", log_file=f)) == [{"b": 0}]
    assert assert_ok(query("SELECT b FROM logs WHERE b = true", log_file=f)) == [{"b": True}]
    assert assert_ok(query("SELECT b FROM logs WHERE b = false", log_file=f)) == [{"b": False}]
    assert assert_ok(query("SELECT b FROM logs WHERE b > 0", log_file=f)) == [{"b": 1}]


def test_not_null_matches_present_scalars(make_file, query):
    f = make_file(
        [
            {"id": 1, "v": 0},
            {"id": 2, "v": ""},
            {"id": 3, "v": False},
            {"id": 4, "v": None},
            {"id": 5},
            {"id": 6, "v": {"x": 1}},
            {"id": 7, "v": [1]},
            {"id": 8, "v": {}},
            {"id": 9, "v": []},
        ]
    )
    out = assert_ok(query("SELECT id FROM logs WHERE v != null", log_file=f))
    assert out == [{"id": 1}, {"id": 2}, {"id": 3}]
    out = assert_ok(query("SELECT id FROM logs WHERE v = null", log_file=f))
    assert out == [{"id": 4}, {"id": 5}]


def test_ordering_with_null_false(make_file, query):
    f = make_file([{"v": None}, {"v": 1}, {}, {"v": "a"}])
    for op in ["<", "<=", ">", ">="]:
        assert assert_ok(query(f"SELECT v FROM logs WHERE v {op} null", log_file=f)) == [], op


def test_missing_field_comparisons_false(query):
    out = assert_ok(query('SELECT level FROM logs WHERE nothere = "x"'))
    assert out == []
    out = assert_ok(query('SELECT level FROM logs WHERE nothere != "x"'))
    assert out == []
    out = assert_ok(query("SELECT level FROM logs WHERE nothere < 5"))
    assert out == []


def test_objects_arrays_not_comparable(make_file, query):
    f = make_file([{"o": {"a": 1}, "arr": [1, 2]}, {"o": "s", "arr": 1}])
    for op in ["=", "!=", "<", "<=", ">", ">="]:
        for lit in ["1", '"s"', "true"]:
            out = assert_ok(query(f"SELECT o FROM logs WHERE o {op} {lit}", log_file=f))
            assert {"o": {"a": 1}} not in out, (op, lit)
            out = assert_ok(query(f"SELECT arr FROM logs WHERE arr {op} {lit}", log_file=f))
            assert {"arr": [1, 2]} not in out, (op, lit)


def test_traversal_through_null_and_scalars(make_file, query):
    f = make_file(
        [
            {"id": 1, "http": None},
            {"id": 2, "http": 5},
            {"id": 3, "http": "str"},
            {"id": 4, "http": [{"status": 1}]},
            {"id": 5, "http": {"status": 1}},
            {"id": 6},
            {"id": 7, "http": True},
        ]
    )
    out = assert_ok(query("SELECT id, http.status FROM logs", log_file=f))
    assert out == [
        {"id": 1, "http.status": None},
        {"id": 2, "http.status": None},
        {"id": 3, "http.status": None},
        {"id": 4, "http.status": None},
        {"id": 5, "http.status": 1},
        {"id": 6, "http.status": None},
        {"id": 7, "http.status": None},
    ]
    out = assert_ok(query("SELECT id FROM logs WHERE http.status = null", log_file=f))
    assert out == [{"id": i} for i in [1, 2, 3, 4, 6, 7]]


def test_select_object_and_array_values(make_file, query):
    f = make_file([{"meta": {"tags": ["a"], "n": {"x": 1}}}])
    out = assert_ok(query("SELECT meta, meta.tags, meta.n FROM logs", log_file=f))
    assert out == [
        {"meta": {"tags": ["a"], "n": {"x": 1}}, "meta.tags": ["a"], "meta.n": {"x": 1}}
    ]


def test_select_star_preserves_record(make_file, query):
    rec = {"a": 1, "nested": {"deep": [1, {"x": None}]}, "f": 1.25, "s": "é", "b": False}
    f = make_file([rec])
    assert assert_ok(query("SELECT * FROM logs", log_file=f)) == [rec]


def test_dotted_and_plain_same_root_distinct(make_file, query):
    f = make_file([{"http": {"status": 200}}])
    out = assert_ok(query("SELECT http, http.status FROM logs", log_file=f))
    assert out == [{"http": {"status": 200}, "http.status": 200}]


def test_literal_key_with_dot_not_matched(make_file, query):
    # dotted refs traverse nesting; a flat key containing a dot is not traversed
    f = make_file([{"http.status": 200}])
    out = assert_ok(query("SELECT http.status FROM logs", log_file=f))
    assert out == [{"http.status": None}]


def test_left_to_right_mixed(query):
    # A OR B AND C OR D  ==  A OR (B AND C) OR D
    out = assert_ok(
        query(
            'SELECT level FROM logs WHERE level = "ERROR" OR level = "INFO" AND service = "web" OR level = "WARN"'
        )
    )
    assert out == [{"level": "ERROR"}, {"level": "WARN"}, {"level": "INFO"}]
