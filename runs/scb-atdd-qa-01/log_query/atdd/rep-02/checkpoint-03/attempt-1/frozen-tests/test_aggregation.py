"""Part 2: GROUP BY and aggregate functions."""
import json
from pathlib import Path

import pytest

from conftest import assert_error, assert_ok, run_logql

AGG_LOGS = Path(__file__).resolve().parent / "agg_logs.ndjson"


def q(sql, log_file=None):
    return run_logql("--log-file", log_file or AGG_LOGS, "--query", sql)


# ---------------------------------------------------------------- spec examples


def test_example1_global_aggregates():
    data = assert_ok(q(
        'SELECT COUNT(*) AS total, SUM(bytes) AS sum_bytes, AVG(latency_ms) AS avg_latency '
        'FROM logs WHERE level = "INFO"'
    ))
    assert len(data) == 1
    row = data[0]
    assert set(row) == {"total", "sum_bytes", "avg_latency"}
    assert row["total"] == 6
    assert row["sum_bytes"] == 800
    assert row["avg_latency"] == pytest.approx(8.7)


def test_example2_group_by_selected_keys():
    data = assert_ok(q("SELECT service, COUNT(*) AS n FROM logs WHERE bytes >= 0 GROUP BY service"))
    # The spec example lists api with n=3, but only one api row (bytes=100)
    # satisfies `bytes >= 0` under Part 1 rules (-50 < 0, "300" is a string,
    # null/missing compare false), so the consistent count is 1.
    assert data == [
        {"service": "api", "n": 1},
        {"service": "web", "n": 1},
        {"service": "worker", "n": 1},
        {"service": None, "n": 1},
    ]


def test_example3_count_field():
    data = assert_ok(q(
        "SELECT route, COUNT(bytes) AS has_bytes, COUNT(arr) AS has_arr, COUNT(obj) AS has_obj "
        "FROM logs GROUP BY route"
    ))
    assert data == [
        {"route": "/a", "has_bytes": 3, "has_arr": 1, "has_obj": 1},
        {"route": "/b", "has_bytes": 2, "has_arr": 0, "has_obj": 0},
        {"route": "/c", "has_bytes": 1, "has_arr": 0, "has_obj": 0},
    ]


def test_example4_min_max():
    data = assert_ok(q(
        "SELECT service, MIN(latency_ms) AS min_lat, MAX(latency_ms) AS max_lat FROM logs GROUP BY service"
    ))
    assert data == [
        {"service": "api", "min_lat": 7.5, "max_lat": 10},
        {"service": "web", "min_lat": 5, "max_lat": 5},
        {"service": "worker", "min_lat": None, "max_lat": None},
        {"service": None, "min_lat": 12, "max_lat": 12},
    ]


def test_example5_unique_hosts():
    data = assert_ok(q("SELECT route, UNIQUE(host) AS hosts FROM logs GROUP BY route"))
    assert data == [
        {"route": "/a", "hosts": ["h1", "h2"]},
        {"route": "/b", "hosts": ["h1", "h4"]},
        {"route": "/c", "hosts": ["h3"]},
    ]


def test_example6_unique_complex_values(make_logs):
    p = make_logs([
        '{"k":null}',
        '{"k":null}',
        '{"k":{"a":1,"b":2}}',
        '{"k":{"b":2,"a":1}}',
        '{"k":[1,2]}',
        '{"k":[1,2]}',
    ])
    res = q("SELECT UNIQUE(k) AS uniq FROM logs", p)
    data = assert_ok(res)
    assert data == [{"uniq": [None, {"a": 1, "b": 2}, [1, 2]]}]
    # first-seen representation is kept (key order a, b)
    obj = json.loads(res.stdout, object_pairs_hook=list)[0][0][1][1]
    assert [k for k, _ in obj] == ["a", "b"]


def test_dotted_group_by_complex_values_become_null(make_logs):
    p = make_logs([
        '{"s":{"sub":"x"}}',
        '{"s":{"sub":{}}}',
        '{"s":{"sub":"y"}}',
        '{"s":{"sub":[]}}',
        '{"s":{"sub":"x"}}',
        '{"s":{"sub":null}}',
        '{"s":null}',
        '{"t":"x"}',
        '{"s":{"sub":[1]}}',
        '{"s":{"sub":{"a":1}}}',
    ])
    data = assert_ok(q("SELECT s.sub AS sub, COUNT(*) AS n FROM logs GROUP BY s.sub", p))
    assert data == [
        {"sub": "x", "n": 2},
        {"sub": None, "n": 7},
        {"sub": "y", "n": 1},
    ]


# ---------------------------------------------------------------- naming


def test_default_canonical_names():
    data = assert_ok(q(
        "SELECT route, COUNT(*), COUNT(bytes), SUM(bytes), AVG(bytes), MIN(bytes), MAX(bytes), UNIQUE(host) "
        "FROM logs WHERE route = \"/b\" GROUP BY route"
    ))
    assert data == [{
        "route": "/b",
        "COUNT(*)": 2,
        "COUNT(bytes)": 2,
        "SUM(bytes)": 750,
        "AVG(bytes)": 375,
        "MIN(bytes)": 250,
        "MAX(bytes)": 500,
        "UNIQUE(host)": ["h1", "h4"],
    }]


def test_function_names_case_insensitive_canonical_uppercase():
    data = assert_ok(q("SELECT count(*), sUm(bytes), Max(latency_ms), unique(route) FROM logs"))
    assert data == [{
        "COUNT(*)": 8,
        "SUM(bytes)": 800,
        "MAX(latency_ms)": 12,
        "UNIQUE(route)": ["/a", "/b", "/c"],
    }]


def test_average_synonym_uses_avg_key():
    data = assert_ok(q("SELECT AVERAGE(bytes), average(latency_ms) AS a FROM logs WHERE route = \"/b\""))
    assert data == [{"AVG(bytes)": 375, "a": pytest.approx(8.5)}]


def test_dotted_argument_canonical_name(make_logs):
    p = make_logs(['{"http":{"status":200}}', '{"http":{"status":500}}'])
    data = assert_ok(q("SELECT max(http.status), MIN(http.status) AS lo FROM logs", p))
    assert data == [{"MAX(http.status)": 500, "lo": 200}]


def test_field_alias_and_dotted_key_default(make_logs):
    p = make_logs([
        '{"http":{"status":200},"svc":"a"}',
        '{"http":{"status":500},"svc":"a"}',
        '{"http":{"status":200},"svc":"b"}',
    ])
    data = assert_ok(q(
        "SELECT http.status, svc AS service, COUNT(*) AS n FROM logs GROUP BY svc, http.status", p
    ))
    assert data == [
        {"http.status": 200, "service": "a", "n": 1},
        {"http.status": 500, "service": "a", "n": 1},
        {"http.status": 200, "service": "b", "n": 1},
    ]


def test_group_by_key_not_selected():
    data = assert_ok(q("SELECT COUNT(*) AS n FROM logs GROUP BY route"))
    assert data == [{"n": 5}, {"n": 2}, {"n": 1}]


def test_keywords_case_insensitive():
    data = assert_ok(q("select route, count(*) as n from logs where level = \"INFO\" group by route"))
    assert data == [{"route": "/a", "n": 4}, {"route": "/b", "n": 2}]


# ---------------------------------------------------------------- grouping semantics


def test_multi_key_group_first_encountered_order():
    data = assert_ok(q("SELECT service, host, COUNT(*) AS n FROM logs GROUP BY service, host"))
    assert data == [
        {"service": "api", "host": "h1", "n": 3},
        {"service": "api", "host": "h2", "n": 2},
        {"service": "web", "host": "h1", "n": 1},
        {"service": "worker", "host": "h3", "n": 1},
        {"service": None, "host": "h4", "n": 1},
    ]


def test_group_keys_distinct_by_json_type(make_logs):
    p = make_logs([
        '{"k":1}',
        '{"k":true}',
        '{"k":"1"}',
        '{"k":0}',
        '{"k":false}',
        '{"k":null}',
        '{"k":1}',
        '{"k":false}',
        '{"k":"true"}',
        '{}',
    ])
    data = assert_ok(q("SELECT k, COUNT(*) AS n FROM logs GROUP BY k", p))
    assert data == [
        {"k": 1, "n": 2},
        {"k": True, "n": 1},
        {"k": "1", "n": 1},
        {"k": 0, "n": 1},
        {"k": False, "n": 2},
        {"k": None, "n": 2},
        {"k": "true", "n": 1},
    ]
    # Python's 1 == True, so double check the JSON types explicitly
    assert [type(r["k"]) for r in data[:5]] == [int, bool, str, int, bool]


def test_group_by_array_object_coerced_to_null(make_logs):
    p = make_logs([
        '{"k":[1,2],"v":1}',
        '{"k":"a","v":2}',
        '{"k":{"x":1},"v":3}',
        '{"k":null,"v":4}',
        '{"v":5}',
    ])
    data = assert_ok(q("SELECT k, SUM(v) AS s, COUNT(*) AS n FROM logs GROUP BY k", p))
    assert data == [{"k": None, "s": 13, "n": 4}, {"k": "a", "s": 2, "n": 1}]


def test_where_applied_before_grouping():
    data = assert_ok(q('SELECT service, SUM(bytes) AS s FROM logs WHERE route = "/a" GROUP BY service'))
    assert data == [{"service": "api", "s": 50}]


def test_group_by_with_no_matching_rows_returns_empty():
    data = assert_ok(q('SELECT service, COUNT(*) AS n FROM logs WHERE level = "NOPE" GROUP BY service'))
    assert data == []


def test_global_aggregates_on_empty_input():
    data = assert_ok(q(
        'SELECT COUNT(*) AS c, COUNT(bytes) AS cb, SUM(bytes) AS s, AVG(bytes) AS a, '
        'MIN(bytes) AS mn, MAX(bytes) AS mx FROM logs WHERE level = "NOPE"'
    ))
    assert data == [{"c": 0, "cb": 0, "s": None, "a": None, "mn": None, "mx": None}]


def test_global_aggregates_on_empty_file(make_logs):
    p = make_logs("")
    data = assert_ok(q("SELECT COUNT(*) AS c, SUM(x) AS s FROM logs", p))
    assert data == [{"c": 0, "s": None}]


# ---------------------------------------------------------------- aggregate semantics


def test_count_field_all_null_or_missing_is_zero(make_logs):
    p = make_logs(['{"x":null}', '{}', '{"y":1}'])
    data = assert_ok(q("SELECT COUNT(x) AS c, COUNT(*) AS all_rows FROM logs", p))
    assert data == [{"c": 0, "all_rows": 3}]


def test_count_field_counts_falsy_values(make_logs):
    p = make_logs(['{"x":0}', '{"x":false}', '{"x":""}', '{"x":[]}', '{"x":{}}', '{"x":null}'])
    data = assert_ok(q("SELECT COUNT(x) AS c FROM logs", p))
    assert data == [{"c": 5}]


def test_count_dotted_field(make_logs):
    p = make_logs(['{"a":{"b":1}}', '{"a":{"b":null}}', '{"a":1}', '{"a":{"b":[]}}'])
    data = assert_ok(q("SELECT COUNT(a.b) AS c FROM logs", p))
    assert data == [{"c": 2}]


def test_sum_avg_ignore_non_numeric(make_logs):
    p = make_logs([
        '{"x":1}', '{"x":2.5}', '{"x":"10"}', '{"x":true}', '{"x":false}',
        '{"x":null}', '{"x":[5]}', '{"x":{"v":5}}', '{}', '{"x":-0.5}',
    ])
    data = assert_ok(q("SELECT SUM(x) AS s, AVG(x) AS a FROM logs", p))
    assert data[0]["s"] == pytest.approx(3.0)
    assert data[0]["a"] == pytest.approx(1.0)


def test_sum_avg_null_when_no_numbers(make_logs):
    p = make_logs(['{"x":"1"}', '{"x":true}', '{"x":null}', '{}'])
    data = assert_ok(q("SELECT SUM(x) AS s, AVG(x) AS a FROM logs", p))
    assert data == [{"s": None, "a": None}]


def test_sum_of_integers_is_integer(make_logs):
    p = make_logs(['{"x":3}', '{"x":4}'])
    res = q("SELECT SUM(x) AS s, AVG(x) AS a FROM logs", p)
    data = assert_ok(res)
    assert data[0]["s"] == 7
    assert data[0]["a"] == pytest.approx(3.5)


def test_min_max_string_mode(make_logs):
    p = make_logs(['{"x":"pear"}', '{"x":"apple"}', '{"x":true}', '{"x":null}', '{"x":"zoo"}', '{"x":["a"]}'])
    data = assert_ok(q("SELECT MIN(x) AS mn, MAX(x) AS mx FROM logs", p))
    assert data == [{"mn": "apple", "mx": "zoo"}]


def test_min_max_string_lexicographic_not_numeric(make_logs):
    p = make_logs(['{"x":"10"}', '{"x":"9"}', '{"x":"100"}'])
    data = assert_ok(q("SELECT MIN(x) AS mn, MAX(x) AS mx FROM logs", p))
    assert data == [{"mn": "10", "mx": "9"}]


def test_min_max_numbers_take_precedence_over_strings(make_logs):
    p = make_logs(['{"x":"a"}', '{"x":3}', '{"x":"zzz"}', '{"x":-1.5}', '{"x":"0"}'])
    data = assert_ok(q("SELECT MIN(x) AS mn, MAX(x) AS mx FROM logs", p))
    assert data == [{"mn": -1.5, "mx": 3}]


def test_min_max_null_when_no_numbers_or_strings(make_logs):
    p = make_logs(['{"x":true}', '{"x":null}', '{"x":[1]}', '{"x":{"a":1}}', '{}'])
    data = assert_ok(q("SELECT MIN(x) AS mn, MAX(x) AS mx FROM logs", p))
    assert data == [{"mn": None, "mx": None}]


def test_min_max_mixed_int_float(make_logs):
    p = make_logs(['{"x":2}', '{"x":2.5}', '{"x":1.25}', '{"x":3}'])
    data = assert_ok(q("SELECT MIN(x) AS mn, MAX(x) AS mx FROM logs", p))
    assert data == [{"mn": 1.25, "mx": 3}]


def test_unique_deep_nested_equality(make_logs):
    p = make_logs([
        '{"k":{"a":{"x":1,"y":[1,{"p":1,"q":2}]},"b":2}}',
        '{"k":{"b":2,"a":{"y":[1,{"q":2,"p":1}],"x":1}}}',
        '{"k":[2,1]}',
        '{"k":[1,2]}',
        '{"k":[1,2]}',
        '{"k":"s"}',
        '{"k":"s"}',
    ])
    data = assert_ok(q("SELECT UNIQUE(k) AS u FROM logs", p))
    assert data == [{"u": [
        {"a": {"x": 1, "y": [1, {"p": 1, "q": 2}]}, "b": 2},
        [2, 1],
        [1, 2],
        "s",
    ]}]


def test_unique_distinguishes_json_types(make_logs):
    p = make_logs(['{"k":1}', '{"k":true}', '{"k":"1"}', '{"k":0}', '{"k":false}', '{"k":1}', '{"k":true}'])
    data = assert_ok(q("SELECT UNIQUE(k) AS u FROM logs", p))
    u = data[0]["u"]
    assert u == [1, True, "1", 0, False]
    assert [type(v) for v in u] == [int, bool, str, int, bool]


def test_unique_per_group():
    data = assert_ok(q("SELECT host, UNIQUE(service) AS s FROM logs GROUP BY host"))
    assert data == [
        {"host": "h1", "s": ["api", "web"]},
        {"host": "h2", "s": ["api"]},
        {"host": "h3", "s": ["worker"]},
        {"host": "h4", "s": [None]},
    ]


def test_same_field_multiple_aggregates_with_aliases():
    data = assert_ok(q("SELECT COUNT(bytes) AS a, COUNT(*) AS b, SUM(bytes) AS c FROM logs"))
    assert data == [{"a": 6, "b": 8, "c": 800}]


def test_output_file_with_aggregates(tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(
        "--log-file", AGG_LOGS,
        "--query", "SELECT COUNT(*) AS n FROM logs",
        "--output", out,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == ""
    assert json.loads(out.read_text(encoding="utf-8")) == [{"n": 8}]


def test_non_aggregate_query_unchanged():
    data = assert_ok(q('SELECT service FROM logs WHERE route = "/b"'))
    assert data == [{"service": "web"}, {"service": None}]


def test_large_group_by(make_logs):
    lines = [json.dumps({"g": f"g{i % 7}", "v": i}) for i in range(20000)]
    p = make_logs(lines)
    data = assert_ok(q("SELECT g, COUNT(*) AS n, SUM(v) AS s, MAX(v) AS mx FROM logs GROUP BY g", p))
    expected = []
    for r in range(7):
        vals = list(range(r, 20000, 7))
        expected.append({"g": f"g{r}", "n": len(vals), "s": sum(vals), "mx": max(vals)})
    assert data == expected


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "sql",
    [
        # SELECT * with aggregates
        "SELECT *, COUNT(*) FROM logs",
        "SELECT COUNT(*), * FROM logs",
        # non-aggregate without GROUP BY when aggregates present
        "SELECT level, COUNT(*) FROM logs",
        "SELECT COUNT(*), level FROM logs",
        # non-aggregate not in GROUP BY
        "SELECT level, COUNT(*) FROM logs GROUP BY service",
        "SELECT level, service, COUNT(*) FROM logs GROUP BY level",
        "SELECT http.status, COUNT(*) FROM logs GROUP BY http",
        # duplicate output keys
        "SELECT COUNT(*), COUNT(*) FROM logs",
        "SELECT COUNT(*) AS n, SUM(bytes) AS n FROM logs",
        "SELECT level, COUNT(*) AS level FROM logs GROUP BY level",
        "SELECT level AS n, COUNT(*) AS n FROM logs GROUP BY level",
        "SELECT AVG(x), AVERAGE(x) FROM logs",
        "SELECT SUM(x), sum(x) FROM logs",
        "SELECT COUNT(*) AS x, SUM(y) AS x FROM logs GROUP BY level",
        # duplicate GROUP BY fields
        "SELECT level, COUNT(*) FROM logs GROUP BY level, level",
        "SELECT COUNT(*) FROM logs GROUP BY a.b, a.b",
        # syntax errors
        "SELECT COUNT() FROM logs",
        "SELECT SUM(*) FROM logs",
        "SELECT AVG(*) FROM logs",
        "SELECT UNIQUE(*) FROM logs",
        "SELECT SUM(bytes FROM logs",
        "SELECT SUM bytes FROM logs",
        "SELECT SUM(1) FROM logs",
        'SELECT SUM("bytes") FROM logs',
        "SELECT SUM(a, b) FROM logs",
        "SELECT SUM(SUM(a)) FROM logs",
        "SELECT MEDIAN(x) FROM logs",
        "SELECT COUNT(*) AS FROM logs",
        "SELECT COUNT(*) AS 1x FROM logs",
        "SELECT COUNT(*) FROM logs GROUP BY",
        "SELECT COUNT(*) FROM logs GROUP level",
        "SELECT COUNT(*) FROM logs BY level",
        "SELECT level, COUNT(*) FROM logs GROUP BY level,",
        "SELECT level, COUNT(*) FROM logs GROUP BY level extra",
        'SELECT level, COUNT(*) FROM logs GROUP BY level WHERE level = "INFO"',
        "SELECT COUNT(*) FROM logs GROUP BY *",
        "SELECT COUNT(*) FROM logs GROUP BY COUNT(*)",
    ],
)
def test_invalid_aggregate_queries(sql):
    assert_error(q(sql))
