import json

import pytest

from conftest import SAMPLE_LINES, assert_error, assert_ok, run_logql

SAMPLE = [json.loads(l) for l in SAMPLE_LINES]


# ---------------------------------------------------------------- spec examples


def test_example1_basic_projection(query):
    assert assert_ok(query("SELECT level, message FROM logs")) == [
        {"level": "INFO", "message": "ok"},
        {"level": "ERROR", "message": "boom"},
        {"level": "WARN", "message": None},
        {"level": "INFO", "message": None},
        {"level": "INFO", "message": None},
    ]


def test_example2_select_star_numeric_filter(query):
    assert assert_ok(query("SELECT * FROM logs WHERE http.status >= 500")) == [
        SAMPLE[1],
        SAMPLE[2],
    ]


def test_example3_and_binds_tighter_than_or(query):
    res = query(
        'SELECT level FROM logs WHERE level = "ERROR" OR level = "WARN" AND service = "worker"'
    )
    assert assert_ok(res) == [{"level": "ERROR"}, {"level": "WARN"}]


def test_example4_null_equality(query):
    assert assert_ok(query("SELECT service FROM logs WHERE message = null")) == [
        {"service": "worker"},
        {"service": "api"},
        {"service": "web"},
    ]


def test_example5_dotted_selection(query):
    res = query('SELECT http.status, meta.tags FROM logs WHERE level = "INFO"')
    assert assert_ok(res) == [
        {"http.status": 200, "meta.tags": None},
        {"http.status": "404", "meta.tags": None},
        {"http.status": None, "meta.tags": ["a", "b"]},
    ]


# ---------------------------------------------------------------- basics


def test_select_star_no_where_returns_all_unchanged(query):
    assert assert_ok(query("SELECT * FROM logs")) == SAMPLE


def test_empty_result_is_empty_array(query):
    res = query('SELECT level FROM logs WHERE level = "DEBUG"')
    assert assert_ok(res) == []


def test_projection_has_only_selected_keys(query):
    rows = assert_ok(query('SELECT service FROM logs WHERE level = "ERROR"'))
    assert rows == [{"service": "api"}]
    assert list(rows[0].keys()) == ["service"]


def test_selecting_object_field(query):
    rows = assert_ok(query('SELECT http FROM logs WHERE level = "WARN"'))
    assert rows == [{"http": {"status": 503}}]


def test_stdout_is_valid_json_only(query):
    res = query("SELECT level FROM logs")
    assert res.returncode == 0
    json.loads(res.stdout)  # whole stdout must parse


def test_blank_and_whitespace_lines_ignored(write_log, query):
    text = '\n{"a":1}\n   \n\t\n{"a":2}\n\n  \t \n{"a":3}'
    log = write_log(text)
    assert assert_ok(query("SELECT a FROM logs", log=log)) == [
        {"a": 1},
        {"a": 2},
        {"a": 3},
    ]


def test_empty_file_gives_empty_array(write_log, query):
    log = write_log("")
    assert assert_ok(query("SELECT * FROM logs", log=log)) == []


def test_unicode_values_round_trip(write_log, query):
    log = write_log([{"msg": "héllo ✓ 日本"}, {"msg": "x"}])
    res = query('SELECT msg FROM logs WHERE msg = "héllo ✓ 日本"', log=log)
    assert assert_ok(res) == [{"msg": "héllo ✓ 日本"}]


def test_output_file(sample_log, tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(
        [
            "--log-file",
            str(sample_log),
            "--query",
            'SELECT level FROM logs WHERE level = "WARN"',
            "--output",
            str(out),
        ]
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert json.loads(out.read_text(encoding="utf-8")) == [{"level": "WARN"}]


def test_output_file_error_goes_to_stderr(sample_log, tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(
        [
            "--log-file",
            str(sample_log),
            "--query",
            "SELECT level FROM nope",
            "--output",
            str(out),
        ]
    )
    assert_error(res)


def test_args_in_any_order(sample_log):
    res = run_logql(
        ["--query", 'SELECT level FROM logs WHERE level = "WARN"', "--log-file", str(sample_log)]
    )
    assert assert_ok(res) == [{"level": "WARN"}]


# ---------------------------------------------------------------- parsing


def test_keywords_case_insensitive(query):
    res = query('select level from logs where level = "WARN" Or level = "ERROR" aNd status = "500"')
    assert assert_ok(res) == [{"level": "ERROR"}, {"level": "WARN"}]


def test_literal_keywords_case_insensitive(write_log, query):
    log = write_log([{"f": True, "n": None}, {"f": False, "n": 1}])
    assert assert_ok(query("SELECT f FROM logs WHERE f = TRUE", log=log)) == [{"f": True}]
    assert assert_ok(query("SELECT f FROM logs WHERE f = False", log=log)) == [{"f": False}]
    assert assert_ok(query("SELECT f FROM logs WHERE n = NULL", log=log)) == [{"f": True}]


def test_identifiers_case_sensitive(write_log, query):
    log = write_log([{"Level": "A", "level": "b"}])
    assert assert_ok(query("SELECT Level, level FROM logs", log=log)) == [
        {"Level": "A", "level": "b"}
    ]
    assert assert_ok(query("SELECT LEVEL FROM logs", log=log)) == [{"LEVEL": None}]
    assert assert_ok(query('SELECT level FROM logs WHERE LEVEL = "b"', log=log)) == []


def test_flexible_whitespace(query):
    res = query('  SELECT\tlevel ,message   FROM\n logs   WHERE(level="ERROR")  ')
    assert assert_ok(res) == [{"level": "ERROR", "message": "boom"}]


def test_no_whitespace_around_operators(query):
    res = query("SELECT level FROM logs WHERE http.status>=500")
    assert assert_ok(res) == [{"level": "ERROR"}, {"level": "WARN"}]


def test_parentheses_override_precedence(query):
    res = query(
        'SELECT level FROM logs WHERE (level = "ERROR" OR level = "WARN") AND service = "worker"'
    )
    assert assert_ok(res) == [{"level": "WARN"}]


def test_nested_parentheses(query):
    res = query(
        'SELECT level FROM logs WHERE ((level = "INFO") AND ((service = "api") OR (service = "web")))'
    )
    assert assert_ok(res) == [{"level": "INFO"}, {"level": "INFO"}]


def test_chained_and_or(query):
    res = query(
        'SELECT service FROM logs WHERE level = "INFO" AND service != null AND service = "web" '
        'OR level = "WARN" OR level = "ERROR" AND status = 1'
    )
    assert assert_ok(res) == [{"service": "worker"}, {"service": "web"}]


def test_or_with_and_on_left(query):
    res = query('SELECT level FROM logs WHERE service = "api" AND level = "INFO" OR level = "WARN"')
    assert assert_ok(res) == [{"level": "WARN"}, {"level": "INFO"}]


def test_string_escapes(write_log, query):
    log = write_log([{"s": 'say "hi"'}, {"s": "back\\slash"}, {"s": "plain"}])
    assert assert_ok(query(r'SELECT s FROM logs WHERE s = "say \"hi\""', log=log)) == [
        {"s": 'say "hi"'}
    ]
    assert assert_ok(query(r'SELECT s FROM logs WHERE s = "back\\slash"', log=log)) == [
        {"s": "back\\slash"}
    ]


def test_string_with_keywords_and_symbols_inside(write_log, query):
    log = write_log([{"s": "a AND b OR (c) >= 'd', FROM logs"}, {"s": "z"}])
    res = query("SELECT s FROM logs WHERE s = \"a AND b OR (c) >= 'd', FROM logs\"", log=log)
    assert assert_ok(res) == [{"s": "a AND b OR (c) >= 'd', FROM logs"}]


def test_negative_and_decimal_numbers(write_log, query):
    log = write_log([{"v": -5}, {"v": -1.5}, {"v": 0}, {"v": 2.25}, {"v": 10}])
    assert assert_ok(query("SELECT v FROM logs WHERE v < -1.5", log=log)) == [{"v": -5}]
    assert assert_ok(query("SELECT v FROM logs WHERE v <= -1.5", log=log)) == [
        {"v": -5},
        {"v": -1.5},
    ]
    assert assert_ok(query("SELECT v FROM logs WHERE v > 0 AND v < 3.0", log=log)) == [
        {"v": 2.25}
    ]
    assert assert_ok(query("SELECT v FROM logs WHERE v = 0", log=log)) == [{"v": 0}]


def test_int_and_float_compare_numerically(write_log, query):
    log = write_log('{"v":200}\n{"v":200.0}\n{"v":200.5}\n')
    rows = assert_ok(query("SELECT v FROM logs WHERE v = 200", log=log))
    assert len(rows) == 2
    rows = assert_ok(query("SELECT v FROM logs WHERE v = 200.0", log=log))
    assert len(rows) == 2


def test_deep_dotted_reference(write_log, query):
    log = write_log(
        [
            {"a": {"b": {"c": 1}}},
            {"a": {"b": {"c": 2}}},
            {"a": {"b": 5}},
            {"a": None},
        ]
    )
    res = query("SELECT a.b.c FROM logs WHERE a.b.c >= 1", log=log)
    assert assert_ok(res) == [{"a.b.c": 1}, {"a.b.c": 2}]
    res = query("SELECT a.b.c FROM logs", log=log)
    assert assert_ok(res) == [{"a.b.c": 1}, {"a.b.c": 2}, {"a.b.c": None}, {"a.b.c": None}]


def test_underscore_and_digits_in_identifiers(write_log, query):
    log = write_log([{"_x1": {"y_2": "ok"}}])
    assert assert_ok(query('SELECT _x1.y_2 FROM logs WHERE _x1.y_2 = "ok"', log=log)) == [
        {"_x1.y_2": "ok"}
    ]


# ---------------------------------------------------------------- semantics


def test_traversal_through_non_object_is_null(write_log, query):
    log = write_log(
        [
            {"id": 1, "http": None},
            {"id": 2, "http": 7},
            {"id": 3, "http": "str"},
            {"id": 4, "http": [1, 2]},
            {"id": 5},
            {"id": 6, "http": {"status": 1}},
        ]
    )
    rows = assert_ok(query("SELECT id, http.status FROM logs WHERE http.status = null", log=log))
    assert rows == [
        {"id": 1, "http.status": None},
        {"id": 2, "http.status": None},
        {"id": 3, "http.status": None},
        {"id": 4, "http.status": None},
        {"id": 5, "http.status": None},
    ]


def test_type_mismatch_is_false(query):
    # status is 200 (number), "500" (string), 503 (number), missing, missing
    assert assert_ok(query("SELECT level FROM logs WHERE status = 500")) == []
    assert assert_ok(query('SELECT level FROM logs WHERE status = "500"')) == [{"level": "ERROR"}]
    assert assert_ok(query("SELECT level FROM logs WHERE status > 100")) == [
        {"level": "INFO"},
        {"level": "WARN"},
    ]


def test_not_equal_with_type_mismatch_is_false(query):
    # status != 200: only numeric status values different from 200 match
    assert assert_ok(query("SELECT level FROM logs WHERE status != 200")) == [{"level": "WARN"}]


def test_not_equal_string(query):
    res = query('SELECT level FROM logs WHERE level != "INFO"')
    assert assert_ok(res) == [{"level": "ERROR"}, {"level": "WARN"}]


def test_string_lexicographic_ordering(write_log, query):
    log = write_log([{"s": "apple"}, {"s": "banana"}, {"s": "Banana"}, {"s": "b"}, {"s": "c"}])
    assert assert_ok(query('SELECT s FROM logs WHERE s < "b"', log=log)) == [
        {"s": "apple"},
        {"s": "Banana"},
    ]
    assert assert_ok(query('SELECT s FROM logs WHERE s >= "b"', log=log)) == [
        {"s": "banana"},
        {"s": "b"},
        {"s": "c"},
    ]


def test_booleans_equality_only(write_log, query):
    log = write_log([{"id": 1, "f": True}, {"id": 2, "f": False}, {"id": 3}])
    assert assert_ok(query("SELECT id FROM logs WHERE f = true", log=log)) == [{"id": 1}]
    assert assert_ok(query("SELECT id FROM logs WHERE f != true", log=log)) == [{"id": 2}]
    assert assert_ok(query("SELECT id FROM logs WHERE f = false", log=log)) == [{"id": 2}]
    for op in ("<", "<=", ">", ">="):
        assert assert_ok(query(f"SELECT id FROM logs WHERE f {op} false", log=log)) == [], op
        assert assert_ok(query(f"SELECT id FROM logs WHERE f {op} true", log=log)) == [], op


def test_booleans_do_not_equal_numbers(write_log, query):
    log = write_log([{"id": 1, "f": True}, {"id": 2, "f": False}, {"id": 3, "f": 1}, {"id": 4, "f": 0}])
    assert assert_ok(query("SELECT id FROM logs WHERE f = 1", log=log)) == [{"id": 3}]
    assert assert_ok(query("SELECT id FROM logs WHERE f = 0", log=log)) == [{"id": 4}]
    assert assert_ok(query("SELECT id FROM logs WHERE f = true", log=log)) == [{"id": 1}]
    assert assert_ok(query("SELECT id FROM logs WHERE f = false", log=log)) == [{"id": 2}]
    assert assert_ok(query("SELECT id FROM logs WHERE f >= 0", log=log)) == [{"id": 3}, {"id": 4}]
    assert assert_ok(query("SELECT id FROM logs WHERE f != 1", log=log)) == [{"id": 4}]


def test_not_null_matches_only_present_scalars(write_log, query):
    log = write_log(
        [
            {"id": 1, "v": 0},
            {"id": 2, "v": ""},
            {"id": 3, "v": False},
            {"id": 4, "v": None},
            {"id": 5},
            {"id": 6, "v": {"a": 1}},
            {"id": 7, "v": []},
            {"id": 8, "v": [1]},
            {"id": 9, "v": {}},
        ]
    )
    assert assert_ok(query("SELECT id FROM logs WHERE v != null", log=log)) == [
        {"id": 1},
        {"id": 2},
        {"id": 3},
    ]
    assert assert_ok(query("SELECT id FROM logs WHERE v = null", log=log)) == [
        {"id": 4},
        {"id": 5},
    ]


def test_ordering_with_null_is_false(write_log, query):
    log = write_log([{"id": 1, "v": None}, {"id": 2}, {"id": 3, "v": 1}, {"id": 4, "v": "x"}])
    for op in ("<", "<=", ">", ">="):
        assert assert_ok(query(f"SELECT id FROM logs WHERE v {op} null", log=log)) == [], op


def test_missing_field_compared_to_value_is_false(query):
    # message missing on rows 3/4 and null on row 5; none should match != "ok"
    assert assert_ok(query('SELECT level FROM logs WHERE message != "ok"')) == [
        {"level": "ERROR"}
    ]
    assert assert_ok(query('SELECT level FROM logs WHERE message < "zzz"')) == [
        {"level": "INFO"},
        {"level": "ERROR"},
    ]


def test_objects_and_arrays_not_comparable(write_log, query):
    log = write_log(
        [
            {"id": 1, "v": {"a": 1}},
            {"id": 2, "v": [1, 2]},
            {"id": 3, "v": "[1, 2]"},
            {"id": 4, "v": 1},
        ]
    )
    for lit in ('"[1, 2]"', "1", "true", "false", '"x"'):
        for op in ("=", "!=", "<", "<=", ">", ">="):
            rows = assert_ok(query(f"SELECT id FROM logs WHERE v {op} {lit}", log=log))
            ids = {r["id"] for r in rows}
            assert 1 not in ids and 2 not in ids, (op, lit, rows)
    # meta is an object on one sample row: neither = null nor != null matches it
    assert assert_ok(query('SELECT level FROM logs WHERE meta != null')) == []


def test_object_field_equals_null_false_when_present(query):
    rows = assert_ok(query("SELECT level FROM logs WHERE http = null"))
    assert rows == [{"level": "INFO"}]  # only last row lacks http


def test_dotted_into_array_is_null(write_log, query):
    log = write_log([{"meta": {"tags": ["a", "b"]}}])
    assert assert_ok(query("SELECT meta.tags.length FROM logs", log=log)) == [
        {"meta.tags.length": None}
    ]


def test_select_star_preserves_nested_and_types(write_log, query):
    rec = {"a": [1, {"b": None}], "c": {"d": {"e": True}}, "f": 1.5, "g": "s", "h": False}
    log = write_log([rec])
    assert assert_ok(query("SELECT * FROM logs WHERE f = 1.5", log=log)) == [rec]


def test_dotted_key_and_plain_key_distinct(write_log, query):
    log = write_log([{"a": {"b": 1}, "a.b": 2}])
    rows = assert_ok(query("SELECT a.b, a FROM logs", log=log))
    assert rows == [{"a.b": 1, "a": {"b": 1}}]


def test_preserves_input_order(write_log, query):
    log = write_log([{"n": i} for i in [5, 3, 9, 1, 7]])
    assert assert_ok(query("SELECT n FROM logs WHERE n > 2", log=log)) == [
        {"n": 5},
        {"n": 3},
        {"n": 9},
        {"n": 7},
    ]


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "SELECT",
        "SELECT FROM logs",
        "SELECT level FROM",
        "SELECT level FROM other",
        "SELECT level FROM LOGS",
        "SELECT level FROM logs WHERE",
        "SELECT level, FROM logs",
        "SELECT level level FROM logs",
        "SELECT level FROM logs WHERE level",
        'SELECT level FROM logs WHERE level = ',
        'SELECT level FROM logs WHERE = "INFO"',
        'SELECT level FROM logs WHERE level == "INFO"',
        'SELECT level FROM logs WHERE level <> "INFO"',
        "SELECT level FROM logs WHERE level = 'INFO'",
        'SELECT level FROM logs WHERE level = "INFO',
        'SELECT level FROM logs WHERE level = "a\\nb"',
        'SELECT level FROM logs WHERE (level = "INFO"',
        'SELECT level FROM logs WHERE level = "INFO")',
        'SELECT level FROM logs WHERE level = "INFO" AND',
        'SELECT level FROM logs WHERE OR level = "INFO"',
        'SELECT level FROM logs WHERE level = "INFO" extra',
        'SELECT level FROM logs extra',
        'SELECT level FROM logs WHERE "INFO" = level',
        'SELECT level FROM logs WHERE level = INFO',
        "SELECT level FROM logs WHERE status = 1e3",
        "SELECT level FROM logs WHERE status = 007",
        "SELECT level FROM logs WHERE status = .5",
        "SELECT level FROM logs WHERE status = 5.",
        "SELECT level FROM logs WHERE status = +5",
        "SELECT level FROM logs WHERE ()",
        "SELECT level, level FROM logs",
        "SELECT http.status, level, http.status FROM logs",
        "SELECT *, level FROM logs",
        "SELECT level FROM logs WHERE a. = 1",
        "SELECT .a FROM logs",
        "SELECT 1abc FROM logs",
        "SELECT level FROM logs WHERE level = null = null",
        "SELECT level FROM logs WHERE NOT level = null",
        "SELECT level FROM logs GROUP BY level",
        "SELECT level FROM logs ORDER BY level",
        "FROM logs SELECT level",
        "SELECT level FROM logs;",
    ],
)
def test_invalid_query_errors(query, sql):
    assert_error(query(sql))


def test_missing_log_file_arg(sample_log):
    assert run_logql(["--query", "SELECT * FROM logs"]).returncode != 0


def test_missing_query_arg(sample_log):
    assert run_logql(["--log-file", str(sample_log)]).returncode != 0


def test_nonexistent_log_file(tmp_path):
    res = run_logql(
        ["--log-file", str(tmp_path / "does_not_exist.ndjson"), "--query", "SELECT * FROM logs"]
    )
    assert_error(res)


def test_invalid_json_line_errors(write_log, query):
    log = write_log('{"a":1}\n{not json}\n{"a":2}\n')
    assert_error(query("SELECT a FROM logs", log=log))


def test_error_does_not_write_output_file(sample_log, tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(
        ["--log-file", str(sample_log), "--query", "SELECT level, level FROM logs", "--output", str(out)]
    )
    assert_error(res)
