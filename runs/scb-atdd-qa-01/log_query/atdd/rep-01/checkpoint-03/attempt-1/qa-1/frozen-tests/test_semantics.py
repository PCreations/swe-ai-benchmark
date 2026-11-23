"""Filtering, comparison, null and projection semantics."""
import json

from conftest import SAMPLE_LINES, assert_ok


def q(run, path, query):
    return assert_ok(run(path, query))


# ---------- basic output shape ----------

def test_select_star_no_where_returns_all_unchanged(run, sample_file):
    assert q(run, sample_file, "SELECT * FROM logs") == SAMPLE_LINES


def test_empty_result_is_empty_array(run, sample_file):
    assert q(run, sample_file, 'SELECT level FROM logs WHERE level = "DEBUG"') == []


def test_empty_file_returns_empty_array(run, write_log):
    p = write_log("")
    assert q(run, p, "SELECT * FROM logs") == []


def test_blank_and_whitespace_lines_ignored(run, write_log):
    p = write_log('\n{"a":1}\n   \n\t\n{"a":2}\n\n')
    assert q(run, p, "SELECT a FROM logs") == [{"a": 1}, {"a": 2}]


def test_no_trailing_newline(run, write_log):
    p = write_log('{"a":1}\n{"a":2}')
    assert q(run, p, "SELECT a FROM logs") == [{"a": 1}, {"a": 2}]


def test_projection_only_contains_selected_keys(run, sample_file):
    out = q(run, sample_file, 'SELECT service FROM logs WHERE level = "ERROR"')
    assert out == [{"service": "api"}]
    assert list(out[0].keys()) == ["service"]


def test_unicode_roundtrip(run, write_log):
    p = write_log([{"msg": "héllo ✓ 日本"}, {"msg": "x"}])
    res = run(p, 'SELECT msg FROM logs WHERE msg = "héllo ✓ 日本"')
    assert res.returncode == 0
    assert json.loads(res.stdout.decode("utf-8")) == [{"msg": "héllo ✓ 日本"}]


def test_select_star_preserves_nested_structures(run, write_log):
    rec = {"a": {"b": [1, {"c": None}], "d": True}, "e": 1.5, "f": "s"}
    p = write_log([rec])
    assert q(run, p, "SELECT * FROM logs") == [rec]


def test_select_object_and_array_values(run, write_log):
    p = write_log([{"o": {"x": 1}, "arr": [1, 2]}])
    assert q(run, p, "SELECT o, arr FROM logs") == [{"o": {"x": 1}, "arr": [1, 2]}]


# ---------- field access ----------

def test_deep_dotted_access(run, write_log):
    p = write_log([{"a": {"b": {"c": 7}}}, {"a": {"b": {"c": 8}}}])
    assert q(run, p, "SELECT a.b.c FROM logs WHERE a.b.c = 8") == [{"a.b.c": 8}]


def test_traverse_through_null_number_string_array_is_null(run, write_log):
    p = write_log([
        {"id": 1, "http": None},
        {"id": 2, "http": 5},
        {"id": 3, "http": "str"},
        {"id": 4, "http": [{"status": 1}]},
        {"id": 5},
        {"id": 6, "http": {"status": 200}},
    ])
    out = q(run, p, "SELECT id, http.status FROM logs")
    assert out == [
        {"id": 1, "http.status": None},
        {"id": 2, "http.status": None},
        {"id": 3, "http.status": None},
        {"id": 4, "http.status": None},
        {"id": 5, "http.status": None},
        {"id": 6, "http.status": 200},
    ]
    out = q(run, p, "SELECT id FROM logs WHERE http.status = null")
    assert out == [{"id": i} for i in (1, 2, 3, 4, 5)]


def test_identifiers_case_sensitive(run, sample_file):
    out = q(run, sample_file, "SELECT Level FROM logs")
    assert out == [{"Level": None}] * 5
    assert q(run, sample_file, 'SELECT level FROM logs WHERE Level = "INFO"') == []


def test_underscore_and_digits_in_identifiers(run, write_log):
    p = write_log([{"_a1": {"b_2": 3}}])
    assert q(run, p, "SELECT _a1.b_2 FROM logs WHERE _a1.b_2 = 3") == [{"_a1.b_2": 3}]


def test_literal_dotted_key_not_matched_by_path(run, write_log):
    p = write_log([{"http.status": 200}])
    assert q(run, p, "SELECT http.status FROM logs") == [{"http.status": None}]


# ---------- comparisons ----------

def test_numeric_ordering_operators(run, write_log):
    p = write_log([{"n": v} for v in (1, 2, 3)])
    assert q(run, p, "SELECT n FROM logs WHERE n < 2") == [{"n": 1}]
    assert q(run, p, "SELECT n FROM logs WHERE n <= 2") == [{"n": 1}, {"n": 2}]
    assert q(run, p, "SELECT n FROM logs WHERE n > 2") == [{"n": 3}]
    assert q(run, p, "SELECT n FROM logs WHERE n >= 2") == [{"n": 2}, {"n": 3}]
    assert q(run, p, "SELECT n FROM logs WHERE n = 2") == [{"n": 2}]
    assert q(run, p, "SELECT n FROM logs WHERE n != 2") == [{"n": 1}, {"n": 3}]


def test_negative_and_decimal_numbers(run, write_log):
    p = write_log([{"n": -1.5}, {"n": 0}, {"n": 2.25}])
    assert q(run, p, "SELECT n FROM logs WHERE n < -1") == [{"n": -1.5}]
    assert q(run, p, "SELECT n FROM logs WHERE n = -1.5") == [{"n": -1.5}]
    assert q(run, p, "SELECT n FROM logs WHERE n > 0.5") == [{"n": 2.25}]
    assert q(run, p, "SELECT n FROM logs WHERE n = 0") == [{"n": 0}]


def test_int_and_float_compare_numerically(run, write_log):
    p = write_log([{"n": 200}, {"n": 200.0}, {"n": 10}])
    assert q(run, p, "SELECT n FROM logs WHERE n = 200.0") == [{"n": 200}, {"n": 200.0}]
    assert q(run, p, "SELECT n FROM logs WHERE n > 9.5") == [{"n": 200}, {"n": 200.0}, {"n": 10}]


def test_numbers_not_compared_as_strings(run, write_log):
    p = write_log([{"n": 9}, {"n": 10}, {"n": 100}])
    assert q(run, p, "SELECT n FROM logs WHERE n > 9") == [{"n": 10}, {"n": 100}]


def test_string_lexicographic_ordering(run, sample_file):
    assert q(run, sample_file, 'SELECT level FROM logs WHERE level > "INFO"') == [{"level": "WARN"}]
    assert q(run, sample_file, 'SELECT level FROM logs WHERE level < "INFO"') == [{"level": "ERROR"}]
    assert q(run, sample_file, 'SELECT level FROM logs WHERE level <= "ERROR"') == [{"level": "ERROR"}]


def test_string_ordering_is_not_numeric(run, write_log):
    p = write_log([{"s": "10"}, {"s": "9"}])
    assert q(run, p, 'SELECT s FROM logs WHERE s < "9"') == [{"s": "10"}]


def test_type_mismatch_is_false(run, sample_file):
    # status "500" is a string; numeric comparison must not match it
    assert q(run, sample_file, "SELECT level FROM logs WHERE status = 500") == []
    assert q(run, sample_file, 'SELECT level FROM logs WHERE status = "500"') == [{"level": "ERROR"}]
    assert q(run, sample_file, "SELECT level FROM logs WHERE status >= 200") == [
        {"level": "INFO"}, {"level": "WARN"}]
    # http.status "404" is a string
    assert q(run, sample_file, "SELECT level FROM logs WHERE http.status = 404") == []


def test_not_equal_with_type_mismatch_is_false(run, write_log):
    p = write_log([{"id": 1, "v": 1}, {"id": 2, "v": "1"}, {"id": 3, "v": 2}, {"id": 4}])
    assert q(run, p, "SELECT id FROM logs WHERE v != 1") == [{"id": 3}]
    assert q(run, p, 'SELECT id FROM logs WHERE v != "1"') == []


def test_boolean_equality(run, write_log):
    p = write_log([{"id": 1, "f": True}, {"id": 2, "f": False}, {"id": 3, "f": "true"}, {"id": 4, "f": 1}])
    assert q(run, p, "SELECT id FROM logs WHERE f = true") == [{"id": 1}]
    assert q(run, p, "SELECT id FROM logs WHERE f = false") == [{"id": 2}]
    assert q(run, p, "SELECT id FROM logs WHERE f != true") == [{"id": 2}]


def test_boolean_ordering_is_false(run, write_log):
    p = write_log([{"f": True}, {"f": False}])
    for op in ("<", "<=", ">", ">="):
        assert q(run, p, f"SELECT f FROM logs WHERE f {op} true") == []
        assert q(run, p, f"SELECT f FROM logs WHERE f {op} false") == []


# ---------- null handling ----------

def test_not_null_matches_present_scalars_only(run, write_log):
    p = write_log([
        {"id": 1, "v": 0},
        {"id": 2, "v": ""},
        {"id": 3, "v": False},
        {"id": 4, "v": None},
        {"id": 5},
        {"id": 6, "v": {"a": 1}},
        {"id": 7, "v": []},
        {"id": 8, "v": "x"},
    ])
    assert q(run, p, "SELECT id FROM logs WHERE v != null") == [
        {"id": 1}, {"id": 2}, {"id": 3}, {"id": 8}]
    assert q(run, p, "SELECT id FROM logs WHERE v = null") == [{"id": 4}, {"id": 5}]


def test_ordering_with_null_literal_is_false(run, write_log):
    p = write_log([{"v": None}, {"v": 1}, {}])
    for op in ("<", "<=", ">", ">="):
        assert q(run, p, f"SELECT v FROM logs WHERE v {op} null") == []


def test_missing_field_comparisons_false(run, sample_file):
    assert q(run, sample_file, "SELECT level FROM logs WHERE nope > 0") == []
    assert q(run, sample_file, 'SELECT level FROM logs WHERE nope = "x"') == []


def test_objects_and_arrays_not_comparable(run, write_log):
    p = write_log([{"o": {"a": 1}, "arr": [1]}])
    for field in ("o", "arr"):
        for lit in ("1", '"x"', "true", "false"):
            for op in ("=", "!=", "<", "<=", ">", ">="):
                assert q(run, p, f"SELECT {field} FROM logs WHERE {field} {op} {lit}") == []
        assert q(run, p, f"SELECT {field} FROM logs WHERE {field} != null") == []
        assert q(run, p, f"SELECT {field} FROM logs WHERE {field} = null") == []


# ---------- boolean logic ----------

def test_parentheses_override_precedence(run, sample_file):
    out = q(run, sample_file,
            'SELECT level FROM logs WHERE (level = "ERROR" OR level = "WARN") AND service = "worker"')
    assert out == [{"level": "WARN"}]


def test_and_chain(run, sample_file):
    out = q(run, sample_file,
            'SELECT service FROM logs WHERE level = "INFO" AND service = "api" AND http.status = "404"')
    assert out == [{"service": "api"}]


def test_or_chain(run, sample_file):
    out = q(run, sample_file,
            'SELECT level FROM logs WHERE level = "WARN" OR level = "ERROR" OR service = "web"')
    assert out == [{"level": "ERROR"}, {"level": "WARN"}, {"level": "INFO"}]


def test_and_before_or_on_left_side(run, sample_file):
    out = q(run, sample_file,
            'SELECT level FROM logs WHERE level = "INFO" AND service = "web" OR level = "WARN"')
    assert out == [{"level": "WARN"}, {"level": "INFO"}]


def test_nested_parentheses(run, sample_file):
    out = q(run, sample_file,
            'SELECT service FROM logs WHERE ((service = "api") AND (level = "INFO" OR (level = "ERROR")))')
    assert out == [{"service": "api"}, {"service": "api"}]


def test_redundant_parentheses_around_predicate(run, sample_file):
    assert q(run, sample_file, 'SELECT level FROM logs WHERE (((level = "WARN")))') == [{"level": "WARN"}]


# ---------- lexical ----------

def test_keywords_case_insensitive(run, sample_file):
    out = q(run, sample_file,
            'select level fRoM logs wHeRe level = "ERROR" or level = "WARN" AnD service = "worker"')
    assert out == [{"level": "ERROR"}, {"level": "WARN"}]


def test_literal_keywords_case_insensitive(run, write_log):
    p = write_log([{"id": 1, "f": True}, {"id": 2, "f": False}, {"id": 3, "f": None}])
    assert q(run, p, "SELECT id FROM logs WHERE f = TRUE") == [{"id": 1}]
    assert q(run, p, "SELECT id FROM logs WHERE f = False") == [{"id": 2}]
    assert q(run, p, "SELECT id FROM logs WHERE f = NULL") == [{"id": 3}]


def test_whitespace_flexibility(run, sample_file):
    out = q(run, sample_file, 'SELECT level,message FROM logs WHERE(level="ERROR")OR(status>=503)')
    assert out == [{"level": "ERROR", "message": "boom"}, {"level": "WARN", "message": None}]
    out = q(run, sample_file, '  SELECT\tlevel\n,\n  message\nFROM\n\tlogs\nWHERE\nlevel   =   "ERROR"  ')
    assert out == [{"level": "ERROR", "message": "boom"}]


def test_no_space_comparison_ops(run, write_log):
    p = write_log([{"n": 1}, {"n": 2}, {"n": 3}])
    assert q(run, p, "SELECT n FROM logs WHERE n<=2") == [{"n": 1}, {"n": 2}]
    assert q(run, p, "SELECT n FROM logs WHERE n!=2") == [{"n": 1}, {"n": 3}]
    assert q(run, p, "SELECT n FROM logs WHERE n>-1") == [{"n": 1}, {"n": 2}, {"n": 3}]


def test_string_escapes(run, write_log):
    p = write_log([{"s": 'a"b'}, {"s": "c\\d"}, {"s": "plain"}])
    assert q(run, p, r'SELECT s FROM logs WHERE s = "a\"b"') == [{"s": 'a"b'}]
    assert q(run, p, r'SELECT s FROM logs WHERE s = "c\\d"') == [{"s": "c\\d"}]


def test_string_literal_containing_keywords_and_symbols(run, write_log):
    p = write_log([{"s": "x OR y AND (z) = 1, FROM logs"}])
    out = q(run, p, 'SELECT s FROM logs WHERE s = "x OR y AND (z) = 1, FROM logs"')
    assert out == [{"s": "x OR y AND (z) = 1, FROM logs"}]


def test_empty_string_literal(run, write_log):
    p = write_log([{"s": ""}, {"s": "a"}])
    assert q(run, p, 'SELECT s FROM logs WHERE s = ""') == [{"s": ""}]


# ---------- CLI ----------

def test_output_file(run, sample_file, tmp_path):
    out_path = tmp_path / "out.json"
    res = run(sample_file, 'SELECT level FROM logs WHERE level = "WARN"', ["--output", str(out_path)])
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == b""
    assert json.loads(out_path.read_text(encoding="utf-8")) == [{"level": "WARN"}]


def test_output_file_empty_result(run, sample_file, tmp_path):
    out_path = tmp_path / "out.json"
    res = run(sample_file, 'SELECT level FROM logs WHERE level = "NOPE"', ["--output", str(out_path)])
    assert res.returncode == 0, res.stderr
    assert json.loads(out_path.read_text(encoding="utf-8")) == []


def test_stdout_is_only_json(run, sample_file):
    res = run(sample_file, "SELECT level FROM logs")
    assert res.returncode == 0
    assert isinstance(json.loads(res.stdout.decode("utf-8")), list)
