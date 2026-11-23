"""Part 2: GROUP BY and aggregate functions."""
import json

import pytest

from conftest import assert_error, assert_ok

SPEC_LOGS = [
    {"level": "INFO", "service": "api", "bytes": 100, "latency_ms": 10, "route": "/a", "host": "h1"},
    {"level": "ERROR", "service": "api", "bytes": None, "latency_ms": "11", "route": "/a", "host": "h2"},
    {"level": "INFO", "service": "web", "bytes": 250, "latency_ms": 5, "route": "/b", "host": "h1"},
    {"level": "INFO", "service": "api", "bytes": -50, "latency_ms": 7.5, "route": "/a", "host": "h1"},
    {"level": "WARN", "service": "worker", "bytes": 0, "latency_ms": None, "route": "/c", "host": "h3",
     "meta": {"tags": ["x"]}},
    {"level": "INFO", "service": "api", "bytes": "300", "latency_ms": 9, "route": "/a", "host": "h2"},
    {"level": "INFO", "service": "api", "route": "/a", "host": "h1", "obj": {"k": 1}, "arr": [1, 2]},
    {"level": "INFO", "service": None, "bytes": 500, "latency_ms": 12, "route": "/b", "host": "h4"},
]


@pytest.fixture
def spec_logs(write_log):
    return write_log(SPEC_LOGS)


def q(run, path, query, extra=None):
    return assert_ok(run(path, query, extra))


# ---------------------------------------------------------------- spec examples

def test_example1_global_aggregates(run, spec_logs):
    out = q(run, spec_logs,
            'SELECT COUNT(*) AS total, SUM(bytes) AS sum_bytes, AVG(latency_ms) AS avg_latency '
            'FROM logs WHERE level = "INFO"')
    assert len(out) == 1
    assert set(out[0].keys()) == {"total", "sum_bytes", "avg_latency"}
    assert out[0]["total"] == 6
    assert out[0]["sum_bytes"] == 800
    assert out[0]["avg_latency"] == pytest.approx(8.7)


def test_example2_group_by_selected_key(run, spec_logs):
    out = q(run, spec_logs, "SELECT service, COUNT(*) AS n FROM logs WHERE bytes >= 0 GROUP BY service")
    # The spec example shows api=3, which contradicts the Part 1 WHERE rules on
    # its own data: of the api rows (100, null, -50, "300", missing) only 100
    # satisfies a numeric `>= 0`. The expectation follows the stated rules.
    assert out == [
        {"service": "api", "n": 1},
        {"service": "web", "n": 1},
        {"service": "worker", "n": 1},
        {"service": None, "n": 1},
    ]


def test_example3_count_field(run, spec_logs):
    out = q(run, spec_logs,
            "SELECT route, COUNT(bytes) AS has_bytes, COUNT(arr) AS has_arr, COUNT(obj) AS has_obj "
            "FROM logs GROUP BY route")
    assert out == [
        {"route": "/a", "has_bytes": 3, "has_arr": 1, "has_obj": 1},
        {"route": "/b", "has_bytes": 2, "has_arr": 0, "has_obj": 0},
        {"route": "/c", "has_bytes": 1, "has_arr": 0, "has_obj": 0},
    ]


def test_example4_min_max(run, spec_logs):
    out = q(run, spec_logs,
            "SELECT service, MIN(latency_ms) AS min_lat, MAX(latency_ms) AS max_lat FROM logs GROUP BY service")
    assert out == [
        {"service": "api", "min_lat": 7.5, "max_lat": 10},
        {"service": "web", "min_lat": 5, "max_lat": 5},
        {"service": "worker", "min_lat": None, "max_lat": None},
        {"service": None, "min_lat": 12, "max_lat": 12},
    ]


def test_example5_unique_hosts(run, spec_logs):
    out = q(run, spec_logs, "SELECT route, UNIQUE(host) AS hosts FROM logs GROUP BY route")
    assert out == [
        {"route": "/a", "hosts": ["h1", "h2"]},
        {"route": "/b", "hosts": ["h1", "h4"]},
        {"route": "/c", "hosts": ["h3"]},
    ]


def test_example6_unique_deep_equality(run, write_log):
    p = write_log('{"k":null}\n{"k":null}\n{"k":{"a":1,"b":2}}\n{"k":{"b":2,"a":1}}\n{"k":[1,2]}\n{"k":[1,2]}\n')
    out = q(run, p, "SELECT UNIQUE(k) AS uniq FROM logs")
    assert out == [{"uniq": [None, {"a": 1, "b": 2}, [1, 2]]}]


def test_example7_dotted_group_by_complex_as_null(run, write_log):
    p = write_log('{"s":{"sub":"x"}}\n{"s":{"sub":"y"}}\n{"s":{}}\n{"s":[]}\n{"s":null}\n{"t":"x"}\n')
    out = q(run, p, "SELECT s.sub AS sub, COUNT(*) AS n FROM logs GROUP BY s.sub")
    # The spec example shows x=2/null=3, but only one row has s.sub == "x";
    # {"t":"x"} has no s.sub so it resolves to null (Part 1 dotted access).
    assert out == [{"sub": "x", "n": 1}, {"sub": "y", "n": 1}, {"sub": None, "n": 4}]


# ---------------------------------------------------------------- naming

def test_default_aggregate_names(run, spec_logs):
    out = q(run, spec_logs,
            "SELECT COUNT(*), COUNT(bytes), SUM(bytes), MIN(bytes), MAX(bytes), UNIQUE(level) FROM logs")
    assert out == [{
        "COUNT(*)": 8,
        "COUNT(bytes)": 6,
        "SUM(bytes)": 800,
        "MIN(bytes)": -50,
        "MAX(bytes)": 500,
        "UNIQUE(level)": ["INFO", "ERROR", "WARN"],
    }]


def test_function_names_case_insensitive_and_uppercased(run, spec_logs):
    out = q(run, spec_logs, "SELECT count(*), sum(bytes), Max(bytes), unique(route) FROM logs")
    assert out == [{
        "COUNT(*)": 8,
        "SUM(bytes)": 800,
        "MAX(bytes)": 500,
        "UNIQUE(route)": ["/a", "/b", "/c"],
    }]


def test_average_synonym_canonical_avg(run, write_log):
    p = write_log([{"x": 1}, {"x": 2}, {"x": 6}])
    out = q(run, p, "SELECT AVERAGE(x) FROM logs")
    assert len(out) == 1 and list(out[0].keys()) == ["AVG(x)"]
    assert out[0]["AVG(x)"] == pytest.approx(3)


def test_lowercase_average_and_avg_default_names(run, write_log):
    p = write_log([{"x": 1}, {"x": 2}])
    out = q(run, p, "SELECT average(x) AS a, avg(x) FROM logs")
    assert set(out[0].keys()) == {"a", "AVG(x)"}
    assert out[0]["a"] == pytest.approx(1.5)
    assert out[0]["AVG(x)"] == pytest.approx(1.5)


def test_dotted_argument_default_name(run, write_log):
    p = write_log([{"http": {"status": 200}}, {"http": {"status": 500}}])
    out = q(run, p, "SELECT max(http.status) FROM logs")
    assert out == [{"MAX(http.status)": 500}]


def test_group_key_default_name_is_field_text(run, write_log):
    p = write_log([{"a": {"b": 1}}, {"a": {"b": 1}}, {"a": {"b": 2}}])
    out = q(run, p, "SELECT a.b, COUNT(*) AS n FROM logs GROUP BY a.b")
    assert out == [{"a.b": 1, "n": 2}, {"a.b": 2, "n": 1}]


def test_field_alias_without_aggregates(run, spec_logs):
    out = q(run, spec_logs, 'SELECT level AS lvl, host FROM logs WHERE service = "web"')
    assert out == [{"lvl": "INFO", "host": "h1"}]


def test_field_alias_with_group_by(run, spec_logs):
    out = q(run, spec_logs, "SELECT level AS lvl, COUNT(*) AS c FROM logs GROUP BY level")
    assert out == [{"lvl": "INFO", "c": 6}, {"lvl": "ERROR", "c": 1}, {"lvl": "WARN", "c": 1}]


def test_lowercase_keywords_group_by_and_as(run, spec_logs):
    out = q(run, spec_logs, "select level as lvl, count(*) as c from logs group by level")
    assert out == [{"lvl": "INFO", "c": 6}, {"lvl": "ERROR", "c": 1}, {"lvl": "WARN", "c": 1}]


# ---------------------------------------------------------------- grouping

def test_group_by_unselected_key(run, spec_logs):
    out = q(run, spec_logs, "SELECT COUNT(*) AS n FROM logs GROUP BY level")
    assert out == [{"n": 6}, {"n": 1}, {"n": 1}]


def test_group_by_multiple_keys(run, spec_logs):
    out = q(run, spec_logs, "SELECT service, host, COUNT(*) AS n FROM logs GROUP BY service, host")
    assert out == [
        {"service": "api", "host": "h1", "n": 3},
        {"service": "api", "host": "h2", "n": 2},
        {"service": "web", "host": "h1", "n": 1},
        {"service": "worker", "host": "h3", "n": 1},
        {"service": None, "host": "h4", "n": 1},
    ]


def test_group_by_multiple_keys_selecting_subset(run, spec_logs):
    out = q(run, spec_logs, "SELECT host, COUNT(*) AS n FROM logs GROUP BY service, host")
    assert out == [
        {"host": "h1", "n": 3},
        {"host": "h2", "n": 2},
        {"host": "h1", "n": 1},
        {"host": "h3", "n": 1},
        {"host": "h4", "n": 1},
    ]


def test_group_keys_types_are_distinct(run, write_log):
    p = write_log([
        {"k": 1}, {"k": True}, {"k": "1"}, {"k": 0}, {"k": False}, {"k": None},
        {"k": 1}, {"k": True}, {"k": 0}, {"k": False}, {"k": "1"},
    ])
    out = q(run, p, "SELECT k, COUNT(*) AS n FROM logs GROUP BY k")
    assert len(out) == 6
    pairs = [(json.dumps(r["k"]), r["n"]) for r in out]
    assert pairs == [("1", 2), ("true", 2), ('"1"', 2), ("0", 2), ("false", 2), ("null", 1)]


def test_group_by_missing_null_array_object_merge(run, write_log):
    p = write_log([{"k": [1]}, {"k": "a"}, {"k": {"x": 1}}, {}, {"k": None}, {"k": "a"}])
    out = q(run, p, "SELECT k, COUNT(*) AS n FROM logs GROUP BY k")
    assert out == [{"k": None, "n": 4}, {"k": "a", "n": 2}]


def test_group_by_empty_input_returns_empty_array(run, write_log):
    p = write_log([{"level": "INFO"}])
    out = q(run, p, 'SELECT level, COUNT(*) AS n FROM logs WHERE level = "NONE" GROUP BY level')
    assert out == []


def test_where_applied_before_grouping(run, spec_logs):
    out = q(run, spec_logs,
            'SELECT route, COUNT(*) AS n FROM logs WHERE level = "INFO" AND service = "api" GROUP BY route')
    # INFO+api rows: #1, #4, #6, #7 (all route /a)
    assert out == [{"route": "/a", "n": 4}]


# ---------------------------------------------------------------- aggregate semantics

def test_global_aggregates_on_empty_input(run, write_log):
    p = write_log([{"x": 1}])
    out = q(run, p,
            'SELECT COUNT(*) AS c, COUNT(x) AS cx, SUM(x) AS s, AVG(x) AS a, MIN(x) AS mn, MAX(x) AS mx '
            'FROM logs WHERE x = 99')
    assert out == [{"c": 0, "cx": 0, "s": None, "a": None, "mn": None, "mx": None}]


def test_global_aggregates_on_empty_file(run, write_log):
    p = write_log("")
    out = q(run, p, "SELECT COUNT(*) AS c FROM logs")
    assert out == [{"c": 0}]


def test_count_field_counts_falsy_values(run, write_log):
    p = write_log([{"x": 0}, {"x": False}, {"x": ""}, {"x": []}, {"x": {}}, {"x": None}, {}])
    out = q(run, p, "SELECT COUNT(x) AS c, COUNT(*) AS all FROM logs")
    assert out == [{"c": 5, "all": 7}]


def test_count_dotted_field(run, write_log):
    p = write_log([{"a": {"b": 1}}, {"a": {"b": None}}, {"a": 5}, {"a": {"c": 1}}, {"a": {"b": "x"}}])
    out = q(run, p, "SELECT COUNT(a.b) AS c FROM logs")
    assert out == [{"c": 2}]


def test_sum_ignores_booleans_strings_and_complex(run, write_log):
    p = write_log([{"x": 2}, {"x": True}, {"x": "5"}, {"x": [1]}, {"x": {"a": 1}}, {"x": None}, {}, {"x": 3}])
    out = q(run, p, "SELECT SUM(x) AS s, AVG(x) AS a FROM logs")
    assert out[0]["s"] == 5
    assert out[0]["a"] == pytest.approx(2.5)


def test_sum_avg_null_when_no_numbers(run, write_log):
    p = write_log([{"x": "1"}, {"x": True}, {"x": None}, {}])
    out = q(run, p, "SELECT SUM(x) AS s, AVG(x) AS a FROM logs")
    assert out == [{"s": None, "a": None}]


def test_sum_with_floats(run, write_log):
    p = write_log([{"x": 1.5}, {"x": 2.5}, {"x": 1}])
    out = q(run, p, "SELECT SUM(x) AS s FROM logs")
    assert out[0]["s"] == pytest.approx(5.0)


def test_min_max_string_mode(run, write_log):
    p = write_log([{"x": "banana"}, {"x": "apple"}, {"x": True}, {"x": None}, {"x": "cherry"}, {"x": ["a"]}])
    out = q(run, p, "SELECT MIN(x) AS mn, MAX(x) AS mx FROM logs")
    assert out == [{"mn": "apple", "mx": "cherry"}]


def test_min_max_lexicographic_not_numeric_for_strings(run, write_log):
    p = write_log([{"x": "10"}, {"x": "9"}, {"x": "100"}])
    out = q(run, p, "SELECT MIN(x) AS mn, MAX(x) AS mx FROM logs")
    assert out == [{"mn": "10", "mx": "9"}]


def test_min_max_numbers_take_precedence_over_strings(run, write_log):
    p = write_log([{"x": "zzz"}, {"x": 5}, {"x": "aaa"}, {"x": -2}, {"x": 3.5}])
    out = q(run, p, "SELECT MIN(x) AS mn, MAX(x) AS mx FROM logs")
    assert out == [{"mn": -2, "mx": 5}]


def test_min_max_ignore_booleans(run, write_log):
    p = write_log([{"x": True}, {"x": False}, {"x": 7}])
    out = q(run, p, "SELECT MIN(x) AS mn, MAX(x) AS mx FROM logs")
    assert out == [{"mn": 7, "mx": 7}]


def test_min_max_null_when_only_booleans_and_complex(run, write_log):
    p = write_log([{"x": True}, {"x": {"a": 1}}, {"x": [1]}, {"x": None}])
    out = q(run, p, "SELECT MIN(x) AS mn, MAX(x) AS mx FROM logs")
    assert out == [{"mn": None, "mx": None}]


def test_unique_preserves_first_seen_representation(run, write_log):
    p = write_log('{"k":{"b":2,"a":1}}\n{"k":{"a":1,"b":2}}\n')
    res = run(p, "SELECT UNIQUE(k) AS u FROM logs")
    out = assert_ok(res)
    assert out == [{"u": [{"b": 2, "a": 1}]}]
    assert list(out[0]["u"][0].keys()) == ["b", "a"]


def test_unique_arrays_order_sensitive(run, write_log):
    p = write_log([{"k": [1, 2]}, {"k": [2, 1]}, {"k": [1, 2]}, {"k": [[1], {"a": 1}]}, {"k": [[1], {"a": 1}]}])
    out = q(run, p, "SELECT UNIQUE(k) AS u FROM logs")
    assert out == [{"u": [[1, 2], [2, 1], [[1], {"a": 1}]]}]


def test_unique_nested_objects_key_order_ignored(run, write_log):
    p = write_log('{"k":{"o":{"x":1,"y":[1,{"p":1,"q":2}]}}}\n{"k":{"o":{"y":[1,{"q":2,"p":1}],"x":1}}}\n')
    out = q(run, p, "SELECT UNIQUE(k) AS u FROM logs")
    assert out == [{"u": [{"o": {"x": 1, "y": [1, {"p": 1, "q": 2}]}}]}]


def test_unique_json_types_distinct(run, write_log):
    p = write_log([{"k": 1}, {"k": True}, {"k": "1"}, {"k": 0}, {"k": False}, {"k": 1}, {"k": False}])
    out = q(run, p, "SELECT UNIQUE(k) AS u FROM logs")
    assert json.dumps(out[0]["u"]) == '[1, true, "1", 0, false]'


def test_unique_per_group(run, spec_logs):
    out = q(run, spec_logs, "SELECT service, UNIQUE(level) AS lv FROM logs GROUP BY service")
    assert out == [
        {"service": "api", "lv": ["INFO", "ERROR"]},
        {"service": "web", "lv": ["INFO"]},
        {"service": "worker", "lv": ["WARN"]},
        {"service": None, "lv": ["INFO"]},
    ]


def test_same_field_multiple_aggregates(run, write_log):
    p = write_log([{"g": "a", "x": 1}, {"g": "a", "x": 3}, {"g": "b", "x": 10}])
    out = q(run, p, "SELECT g, COUNT(x), SUM(x), MIN(x), MAX(x), AVG(x) FROM logs GROUP BY g")
    assert len(out) == 2
    assert out[0]["g"] == "a" and out[0]["COUNT(x)"] == 2 and out[0]["SUM(x)"] == 4
    assert out[0]["MIN(x)"] == 1 and out[0]["MAX(x)"] == 3 and out[0]["AVG(x)"] == pytest.approx(2)
    assert out[1]["g"] == "b" and out[1]["COUNT(x)"] == 1 and out[1]["SUM(x)"] == 10
    assert out[1]["MIN(x)"] == 10 and out[1]["MAX(x)"] == 10 and out[1]["AVG(x)"] == pytest.approx(10)


def test_aggregates_written_to_output_file(run, spec_logs, tmp_path):
    out_path = tmp_path / "out.json"
    res = run(spec_logs, "SELECT route, COUNT(*) AS n FROM logs GROUP BY route", ["--output", str(out_path)])
    assert res.returncode == 0, res.stderr
    assert json.loads(out_path.read_text(encoding="utf-8")) == [
        {"route": "/a", "n": 5}, {"route": "/b", "n": 2}, {"route": "/c", "n": 1},
    ]


def test_large_file_grouping(run, write_log):
    lines = []
    for i in range(60000):
        lines.append(json.dumps({"g": f"g{i % 7}", "v": i % 100, "s": str(i)}))
    p = write_log("\n".join(lines) + "\n")
    out = q(run, p, "SELECT g, COUNT(*) AS n, SUM(v) AS s, MIN(v) AS mn, MAX(v) AS mx FROM logs GROUP BY g")
    assert [r["g"] for r in out] == [f"g{i}" for i in range(7)]
    for k, r in enumerate(out):
        idx = [i for i in range(60000) if i % 7 == k]
        assert r["n"] == len(idx)
        assert r["s"] == sum(i % 100 for i in idx)
        assert r["mn"] == 0 and r["mx"] == 99


# ---------------------------------------------------------------- semantic errors

INVALID_AGG_QUERIES = [
    "SELECT *, COUNT(*) FROM logs",
    "SELECT COUNT(*), * FROM logs",
    "SELECT level, COUNT(*) FROM logs",
    "SELECT level, COUNT(*) FROM logs GROUP BY service",
    "SELECT level, service, COUNT(*) FROM logs GROUP BY level",
    "SELECT COUNT(*), COUNT(*) FROM logs",
    "SELECT COUNT(*) AS n, SUM(bytes) AS n FROM logs",
    "SELECT level, COUNT(*) AS level FROM logs GROUP BY level",
    "SELECT AVG(bytes), AVERAGE(bytes) FROM logs",
    "SELECT level AS x, host AS x FROM logs",
    "SELECT level, level AS level FROM logs",
    "SELECT level, COUNT(*) FROM logs GROUP BY level, level",
    "SELECT COUNT(*) FROM logs GROUP BY level, host, level",
    "SELECT COUNT() FROM logs",
    "SELECT SUM(*) FROM logs",
    "SELECT AVG(*) FROM logs",
    "SELECT UNIQUE(*) FROM logs",
    "SELECT MIN(*) FROM logs",
    "SELECT MEDIAN(bytes) FROM logs",
    "SELECT SUM(bytes, latency_ms) FROM logs",
    "SELECT SUM(COUNT(bytes)) FROM logs",
    'SELECT SUM("x") FROM logs',
    "SELECT SUM(1) FROM logs",
    "SELECT SUM(bytes FROM logs",
    "SELECT COUNT(*) FROM logs GROUP BY",
    "SELECT COUNT(*) FROM logs GROUP level",
    "SELECT COUNT(*) FROM logs GROUP BY level,",
    "SELECT COUNT(*) FROM logs GROUP BY COUNT(*)",
    'SELECT COUNT(*) FROM logs GROUP BY "level"',
    "SELECT COUNT(*) AS FROM logs",
    "SELECT level AS FROM logs",
    "SELECT COUNT(*) AS a.b FROM logs",
    'SELECT COUNT(*) FROM logs GROUP BY level WHERE level = "INFO"',
    "SELECT COUNT(*) FROM logs WHERE COUNT(*) > 1",
]


@pytest.mark.parametrize("query", INVALID_AGG_QUERIES)
def test_invalid_aggregate_queries(spec_logs, query):
    from conftest import run_raw
    res = run_raw(["--log-file", spec_logs, "--query", query])
    assert_error(res)
