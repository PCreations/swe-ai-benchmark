"""Filtering, comparison and projection semantics."""
import pytest

from conftest import assert_ok, run_logql


# ---------- input handling ----------

def test_blank_and_whitespace_lines_ignored(make_logs, query):
    p = make_logs('{"a":1}\n\n   \n\t\n{"a":2}\n  \n')
    assert assert_ok(query("SELECT a FROM logs", p)) == [{"a": 1}, {"a": 2}]


def test_empty_file_returns_empty_array(make_logs, query):
    p = make_logs("")
    assert assert_ok(query("SELECT * FROM logs", p)) == []


def test_no_matches_returns_empty_array(query):
    assert assert_ok(query('SELECT level FROM logs WHERE level = "DEBUG"')) == []


def test_select_star_returns_records_unchanged(make_logs, query):
    recs = [
        {"a": 1, "b": {"c": [1, 2, {"d": None}]}, "e": True, "f": 1.5},
        {"x": "héllo ✓", "nested": {"deep": {"deeper": "v"}}},
    ]
    p = make_logs(recs)
    assert assert_ok(query("SELECT * FROM logs", p)) == recs


def test_output_is_valid_utf8_json_with_unicode(make_logs, query):
    p = make_logs([{"msg": "café ☕ 日本"}])
    res = query("SELECT msg FROM logs", p)
    assert res.returncode == 0
    res.stdout_bytes.decode("utf-8")
    assert res.json() == [{"msg": "café ☕ 日本"}]


# ---------- output file ----------

def test_output_option_writes_file_not_stdout(example_logs, tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(
        "--log-file", example_logs,
        "--query", 'SELECT level FROM logs WHERE level = "WARN"',
        "--output", out,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    import json
    assert json.loads(out.read_text(encoding="utf-8")) == [{"level": "WARN"}]


def test_arguments_any_order(example_logs):
    res = run_logql("--query", "SELECT level FROM logs WHERE status = 503",
                    "--log-file", example_logs)
    assert assert_ok(res) == [{"level": "WARN"}]


# ---------- field access ----------

def test_missing_field_projects_as_null(query):
    data = assert_ok(query("SELECT nope, http.nope FROM logs WHERE level = \"WARN\""))
    assert data == [{"nope": None, "http.nope": None}]


def test_traversal_through_null_and_scalars_is_null(make_logs, query):
    p = make_logs([
        {"id": 1, "http": None},
        {"id": 2, "http": 5},
        {"id": 3, "http": "str"},
        {"id": 4, "http": [1, 2]},
        {"id": 5, "http": {"status": 7}},
    ])
    data = assert_ok(query("SELECT id, http.status FROM logs", p))
    assert data == [
        {"id": 1, "http.status": None},
        {"id": 2, "http.status": None},
        {"id": 3, "http.status": None},
        {"id": 4, "http.status": None},
        {"id": 5, "http.status": 7},
    ]
    data = assert_ok(query("SELECT id FROM logs WHERE http.status = null", p))
    assert data == [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}]


def test_deep_dotted_reference(make_logs, query):
    p = make_logs([{"a": {"b": {"c": {"d": 42}}}}, {"a": {"b": 1}}])
    data = assert_ok(query("SELECT a.b.c.d FROM logs WHERE a.b.c.d = 42", p))
    assert data == [{"a.b.c.d": 42}]


def test_select_object_value(make_logs, query):
    p = make_logs([{"http": {"status": 200, "m": "GET"}}])
    data = assert_ok(query("SELECT http FROM logs", p))
    assert data == [{"http": {"status": 200, "m": "GET"}}]


def test_identifiers_case_sensitive(make_logs, query):
    p = make_logs([{"Level": "A", "level": "b"}])
    assert assert_ok(query("SELECT Level FROM logs", p)) == [{"Level": "A"}]
    assert assert_ok(query('SELECT level FROM logs WHERE Level = "A"', p)) == [{"level": "b"}]
    assert assert_ok(query('SELECT level FROM logs WHERE LEVEL = null', p)) == [{"level": "b"}]


def test_underscore_and_digit_identifiers(make_logs, query):
    p = make_logs([{"_x1": {"y_2": 3}}])
    assert assert_ok(query("SELECT _x1.y_2 FROM logs WHERE _x1.y_2 = 3", p)) == [{"_x1.y_2": 3}]


# ---------- numeric comparisons ----------

NUMS = [{"n": v} for v in [-5, -0.5, 0, 1, 2.5, 10, 100]]


@pytest.mark.parametrize(
    "cond,expected",
    [
        ("n = 10", [10]),
        ("n != 10", [-5, -0.5, 0, 1, 2.5, 100]),
        ("n < 1", [-5, -0.5, 0]),
        ("n <= 1", [-5, -0.5, 0, 1]),
        ("n > 2.5", [10, 100]),
        ("n >= 2.5", [2.5, 10, 100]),
        ("n < -0.5", [-5]),
        ("n = -5", [-5]),
        ("n = 0", [0]),
        ("n > 9", [10, 100]),  # numeric, not lexicographic
    ],
)
def test_numeric_comparisons(make_logs, query, cond, expected):
    p = make_logs(NUMS)
    data = assert_ok(query(f"SELECT n FROM logs WHERE {cond}", p))
    assert [r["n"] for r in data] == expected


def test_int_and_float_compare_numerically(make_logs, query):
    p = make_logs('{"n": 200}\n{"n": 200.0}\n{"n": 200.5}\n')
    data = assert_ok(query("SELECT n FROM logs WHERE n = 200.0", p))
    assert [r["n"] for r in data] == [200, 200]
    data = assert_ok(query("SELECT n FROM logs WHERE n = 200", p))
    assert [r["n"] for r in data] == [200, 200]


# ---------- string comparisons ----------

def test_string_lexicographic(make_logs, query):
    p = make_logs([{"s": v} for v in ["apple", "banana", "Cherry", "10", "9", ""]])
    data = assert_ok(query('SELECT s FROM logs WHERE s > "9"', p))
    assert [r["s"] for r in data] == ["apple", "banana", "Cherry"]
    data = assert_ok(query('SELECT s FROM logs WHERE s < "b"', p))
    assert [r["s"] for r in data] == ["apple", "Cherry", "10", "9", ""]
    data = assert_ok(query('SELECT s FROM logs WHERE s >= "banana"', p))
    assert [r["s"] for r in data] == ["banana"]
    data = assert_ok(query('SELECT s FROM logs WHERE s <= "10"', p))
    assert [r["s"] for r in data] == ["10", ""]
    data = assert_ok(query('SELECT s FROM logs WHERE s = ""', p))
    assert [r["s"] for r in data] == [""]


def test_string_escapes(make_logs, query):
    p = make_logs([{"s": 'say "hi"'}, {"s": "back\\slash"}, {"s": "plain"}])
    data = assert_ok(query(r'SELECT s FROM logs WHERE s = "say \"hi\""', p))
    assert data == [{"s": 'say "hi"'}]
    data = assert_ok(query(r'SELECT s FROM logs WHERE s = "back\\slash"', p))
    assert data == [{"s": "back\\slash"}]


def test_string_literal_with_keywords_and_symbols(make_logs, query):
    p = make_logs([{"s": "a AND b OR (c) = 'd', >= FROM"}])
    data = assert_ok(query('SELECT s FROM logs WHERE s = "a AND b OR (c) = \'d\', >= FROM"', p))
    assert len(data) == 1


# ---------- type mismatches ----------

def test_type_mismatch_is_false(query):
    # "status" is the string "500" in record 2; numeric comparison must not match it
    data = assert_ok(query("SELECT level FROM logs WHERE status = 500"))
    assert data == []
    data = assert_ok(query('SELECT level FROM logs WHERE status = "500"'))
    assert data == [{"level": "ERROR"}]


def test_type_mismatch_not_equal_is_false(query):
    # != with mismatched types is also false: only numeric statuses != 200 match
    data = assert_ok(query("SELECT level FROM logs WHERE status != 200"))
    assert data == [{"level": "WARN"}]


def test_number_vs_string_ordering_mismatch(query):
    data = assert_ok(query('SELECT level FROM logs WHERE http.status > "0"'))
    assert data == [{"level": "INFO"}]  # only the string "404"


def test_bool_not_equal_to_number(make_logs, query):
    p = make_logs([{"v": True}, {"v": 1}, {"v": False}, {"v": 0}])
    data = assert_ok(query("SELECT v FROM logs WHERE v = 1", p))
    assert data == [{"v": 1}]
    data = assert_ok(query("SELECT v FROM logs WHERE v = 0", p))
    assert data == [{"v": 0}]
    data = assert_ok(query("SELECT v FROM logs WHERE v = true", p))
    assert data == [{"v": True}]
    data = assert_ok(query("SELECT v FROM logs WHERE v != false", p))
    assert data == [{"v": True}]


# ---------- booleans ----------

def test_boolean_equality_and_ordering(make_logs, query):
    p = make_logs([{"id": 1, "ok": True}, {"id": 2, "ok": False}, {"id": 3}])
    assert assert_ok(query("SELECT id FROM logs WHERE ok = true", p)) == [{"id": 1}]
    assert assert_ok(query("SELECT id FROM logs WHERE ok = false", p)) == [{"id": 2}]
    assert assert_ok(query("SELECT id FROM logs WHERE ok != true", p)) == [{"id": 2}]
    for op in ["<", "<=", ">", ">="]:
        assert assert_ok(query(f"SELECT id FROM logs WHERE ok {op} true", p)) == []
        assert assert_ok(query(f"SELECT id FROM logs WHERE ok {op} false", p)) == []


# ---------- null handling ----------

def test_null_semantics(make_logs, query):
    p = make_logs([
        {"id": 1, "v": None},
        {"id": 2},
        {"id": 3, "v": 0},
        {"id": 4, "v": ""},
        {"id": 5, "v": False},
        {"id": 6, "v": {"k": 1}},
        {"id": 7, "v": []},
        {"id": 8, "v": "x"},
    ])
    ids = lambda d: [r["id"] for r in d]
    assert ids(assert_ok(query("SELECT id FROM logs WHERE v = null", p))) == [1, 2]
    assert ids(assert_ok(query("SELECT id FROM logs WHERE v != null", p))) == [3, 4, 5, 8]
    for op in ["<", "<=", ">", ">="]:
        assert assert_ok(query(f"SELECT id FROM logs WHERE v {op} null", p)) == []


def test_null_field_vs_non_null_literal_is_false(make_logs, query):
    p = make_logs([{"id": 1, "v": None}, {"id": 2}])
    for lit in ['"x"', "1", "true", "false"]:
        assert assert_ok(query(f"SELECT id FROM logs WHERE v = {lit}", p)) == []
        assert assert_ok(query(f"SELECT id FROM logs WHERE v != {lit}", p)) == []


# ---------- objects and arrays ----------

def test_objects_and_arrays_not_comparable(make_logs, query):
    p = make_logs([{"id": 1, "o": {"a": 1}, "arr": [1, 2]}, {"id": 2, "o": {}, "arr": []}])
    for field in ["o", "arr"]:
        assert assert_ok(query(f"SELECT id FROM logs WHERE {field} = null", p)) == []
        assert assert_ok(query(f"SELECT id FROM logs WHERE {field} != null", p)) == []
        for op in ["=", "!=", "<", "<=", ">", ">="]:
            for lit in ["1", '"a"', "true", "0"]:
                assert assert_ok(query(f"SELECT id FROM logs WHERE {field} {op} {lit}", p)) == []


def test_meta_tags_array_example(query):
    assert assert_ok(query("SELECT service FROM logs WHERE meta.tags = null")) == [
        {"service": None}, {"service": "api"}, {"service": "worker"}, {"service": "api"}
    ]
    assert assert_ok(query("SELECT service FROM logs WHERE meta.tags != null")) == []
    assert assert_ok(query("SELECT service FROM logs WHERE meta = null")) == [
        {"service": None}, {"service": "api"}, {"service": "worker"}, {"service": "api"}
    ]


# ---------- boolean logic ----------

def test_parentheses_override_precedence(query):
    data = assert_ok(
        query('SELECT level FROM logs WHERE (level = "ERROR" OR level = "WARN") AND service = "worker"')
    )
    assert data == [{"level": "WARN"}]


def test_and_before_or_left_side(query):
    data = assert_ok(
        query('SELECT service FROM logs WHERE level = "INFO" AND service = "web" OR level = "WARN"')
    )
    assert data == [{"service": "worker"}, {"service": "web"}]


def test_chained_and_or(query):
    data = assert_ok(query(
        'SELECT level FROM logs WHERE level = "INFO" AND service = "api" AND http.status = "404"'
    ))
    assert data == [{"level": "INFO"}]
    data = assert_ok(query(
        'SELECT level, service FROM logs WHERE service = "web" OR service = "worker" OR level = "ERROR"'
    ))
    assert data == [
        {"level": "ERROR", "service": "api"},
        {"level": "WARN", "service": "worker"},
        {"level": "INFO", "service": "web"},
    ]


def test_nested_parentheses(query):
    data = assert_ok(query(
        'SELECT level FROM logs WHERE ((level = "INFO") AND ((service = "api") OR (service = "web")))'
    ))
    assert data == [{"level": "INFO"}, {"level": "INFO"}]


# ---------- lexical flexibility ----------

def test_keywords_case_insensitive(make_logs, query):
    p = make_logs([{"a": 1, "b": True, "c": None}, {"a": 2, "b": False, "c": 3}])
    data = assert_ok(query("select a from logs where b = TRUE or c = NULL", p))
    assert data == [{"a": 1}]
    data = assert_ok(query("SeLeCt a FrOm logs WhErE a = 2 AnD b = False", p))
    assert data == [{"a": 2}]
    data = assert_ok(query("Select * From logs Where c != Null", p))
    assert data == [{"a": 2, "b": False, "c": 3}]


def test_whitespace_flexibility(query):
    data = assert_ok(query('  SELECT   level ,message   FROM   logs  WHERE(level="ERROR"OR level  =  "WARN")  '))
    assert data == [{"level": "ERROR", "message": "boom"}, {"level": "WARN", "message": None}]


def test_no_whitespace_around_operators(make_logs, query):
    p = make_logs([{"n": 5}, {"n": -3}])
    assert assert_ok(query("SELECT n FROM logs WHERE n>=5", p)) == [{"n": 5}]
    assert assert_ok(query("SELECT n FROM logs WHERE n<-1", p)) == [{"n": -3}]
    assert assert_ok(query("SELECT n FROM logs WHERE n!=5", p)) == [{"n": -3}]
    assert assert_ok(query("SELECT n FROM logs WHERE n<=-3", p)) == [{"n": -3}]


def test_tabs_and_newlines_as_whitespace(query):
    data = assert_ok(query('SELECT\tlevel\nFROM logs\n\tWHERE level = "WARN"'))
    assert data == [{"level": "WARN"}]


def test_projection_order_independent_of_record(make_logs, query):
    p = make_logs([{"a": 1, "b": 2, "c": 3}])
    assert assert_ok(query("SELECT c, a FROM logs", p)) == [{"c": 3, "a": 1}]
