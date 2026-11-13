import json

import pytest

from conftest import assert_error, assert_ok, run_logql

LOGS2 = [
    '{"level":"INFO","service":"api","bytes":100,"latency_ms":10,"route":"/a","host":"h1"}',
    '{"level":"ERROR","service":"api","bytes":null,"latency_ms":"11","route":"/a","host":"h2"}',
    '{"level":"INFO","service":"web","bytes":250,"latency_ms":5,"route":"/b","host":"h1"}',
    '{"level":"INFO","service":"api","bytes":-50,"latency_ms":7.5,"route":"/a","host":"h1"}',
    '{"level":"WARN","service":"worker","bytes":0,"latency_ms":null,"route":"/c","host":"h3","meta":{"tags":["x"]}}',
    '{"level":"INFO","service":"api","bytes":"300","latency_ms":9,"route":"/a","host":"h2"}',
    '{"level":"INFO","service":"api","route":"/a","host":"h1","obj":{"k":1},"arr":[1,2]}',
    '{"level":"INFO","service":null,"bytes":500,"latency_ms":12,"route":"/b","host":"h4"}',
]


@pytest.fixture
def logs2(write_log):
    return write_log(LOGS2, name="logs2.ndjson")


@pytest.fixture
def q2(logs2):
    def _q(sql, log=None):
        return run_logql(["--log-file", str(log or logs2), "--query", sql])

    return _q


# ---------------------------------------------------------------- spec examples


def test_ex1_global_aggregates(q2):
    rows = assert_ok(
        q2(
            'SELECT COUNT(*) AS total, SUM(bytes) AS sum_bytes, AVG(latency_ms) AS avg_latency '
            'FROM logs WHERE level = "INFO"'
        )
    )
    assert len(rows) == 1
    r = rows[0]
    assert set(r) == {"total", "sum_bytes", "avg_latency"}
    assert r["total"] == 6
    assert r["sum_bytes"] == 800
    assert r["avg_latency"] == pytest.approx(8.7)


def test_ex2_group_by_selected_keys(q2):
    rows = assert_ok(q2("SELECT service, COUNT(*) AS n FROM logs WHERE bytes >= 0 GROUP BY service"))
    # The spec's printed api count (3) contradicts Part 1 WHERE rules, which the
    # spec says still apply: type mismatches ("300" >= 0) and null/missing are
    # false, leaving only bytes=100 for api. Accept either the rule-consistent
    # counts or the literal spec output (as done for example 7). Order is fixed.
    if rows == [
        {"service": "api", "n": 1},
        {"service": "web", "n": 1},
        {"service": "worker", "n": 1},
        {"service": None, "n": 1},
    ]:
        return
    assert rows == [
        {"service": "api", "n": 3},
        {"service": "web", "n": 1},
        {"service": "worker", "n": 1},
        {"service": None, "n": 1},
    ]


def test_ex3_count_field(q2):
    rows = assert_ok(
        q2(
            "SELECT route, COUNT(bytes) AS has_bytes, COUNT(arr) AS has_arr, COUNT(obj) AS has_obj "
            "FROM logs GROUP BY route"
        )
    )
    assert rows == [
        {"route": "/a", "has_bytes": 3, "has_arr": 1, "has_obj": 1},
        {"route": "/b", "has_bytes": 2, "has_arr": 0, "has_obj": 0},
        {"route": "/c", "has_bytes": 1, "has_arr": 0, "has_obj": 0},
    ]


def test_ex4_min_max(q2):
    rows = assert_ok(
        q2(
            "SELECT service, MIN(latency_ms) AS min_lat, MAX(latency_ms) AS max_lat "
            "FROM logs GROUP BY service"
        )
    )
    assert rows == [
        {"service": "api", "min_lat": 7.5, "max_lat": 10},
        {"service": "web", "min_lat": 5, "max_lat": 5},
        {"service": "worker", "min_lat": None, "max_lat": None},
        {"service": None, "min_lat": 12, "max_lat": 12},
    ]


def test_ex5_unique_hosts(q2):
    rows = assert_ok(q2("SELECT route, UNIQUE(host) AS hosts FROM logs GROUP BY route"))
    assert rows == [
        {"route": "/a", "hosts": ["h1", "h2"]},
        {"route": "/b", "hosts": ["h1", "h4"]},
        {"route": "/c", "hosts": ["h3"]},
    ]


def test_ex6_unique_deep_equality(write_log, q2):
    log = write_log(
        [
            '{"k":null}',
            '{"k":null}',
            '{"k":{"a":1,"b":2}}',
            '{"k":{"b":2,"a":1}}',
            '{"k":[1,2]}',
            '{"k":[1,2]}',
        ]
    )
    res = q2("SELECT UNIQUE(k) AS uniq FROM logs", log=log)
    rows = assert_ok(res)
    assert rows == [{"uniq": [None, {"a": 1, "b": 2}, [1, 2]]}]
    # first-seen representation preserved (key order a, b)
    assert '"a": 1, "b": 2' in res.stdout or '"a":1,"b":2' in res.stdout


def test_ex7_dotted_group_by_complex_as_null(write_log, q2):
    log = write_log(
        ['{"s":{"sub":"x"}}', '{"s":{"sub":"y"}}', '{"s":{}}', '{"s":[]}', '{"s":null}', '{"t":"x"}']
    )
    rows = assert_ok(q2("SELECT s.sub AS sub, COUNT(*) AS n FROM logs GROUP BY s.sub", log=log))
    # The spec's printed counts (x:2, null:3) don't match its own input
    # (only one row has s.sub == "x"); accept either the literal spec output
    # or the counts consistent with the stated rules. Group order is fixed.
    assert rows == [{"sub": "x", "n": 1}, {"sub": "y", "n": 1}, {"sub": None, "n": 4}] or rows == [
        {"sub": "x", "n": 2},
        {"sub": "y", "n": 1},
        {"sub": None, "n": 3},
    ]


def test_ex7_group_by_object_valued_field_is_null(write_log, q2):
    log = write_log(['{"g":{"a":1}}', '{"g":[1]}', '{"g":null}', '{"x":1}', '{"g":"s"}', '{"g":{}}'])
    rows = assert_ok(q2("SELECT g, COUNT(*) AS n FROM logs GROUP BY g", log=log))
    assert rows == [{"g": None, "n": 5}, {"g": "s", "n": 1}]


# ---------------------------------------------------------------- naming


def test_default_agg_names(q2):
    rows = assert_ok(
        q2(
            "SELECT COUNT(*), COUNT(bytes), SUM(bytes), AVG(bytes), MIN(bytes), MAX(bytes), "
            "UNIQUE(service) FROM logs"
        )
    )
    assert len(rows) == 1
    assert set(rows[0]) == {
        "COUNT(*)",
        "COUNT(bytes)",
        "SUM(bytes)",
        "AVG(bytes)",
        "MIN(bytes)",
        "MAX(bytes)",
        "UNIQUE(service)",
    }
    r = rows[0]
    assert r["COUNT(*)"] == 8
    assert r["COUNT(bytes)"] == 6
    assert r["SUM(bytes)"] == 800
    assert r["AVG(bytes)"] == pytest.approx(160)
    assert r["MIN(bytes)"] == -50
    assert r["MAX(bytes)"] == 500
    assert r["UNIQUE(service)"] == ["api", "web", "worker", None]


def test_function_names_case_insensitive_canonical_upper(q2):
    rows = assert_ok(q2("select count(*), sum(bytes), Max(bytes), unique(route) from logs"))
    assert set(rows[0]) == {"COUNT(*)", "SUM(bytes)", "MAX(bytes)", "UNIQUE(route)"}
    assert rows[0]["COUNT(*)"] == 8


def test_average_synonym_uses_avg_key(q2):
    rows = assert_ok(q2('SELECT AVERAGE(latency_ms) FROM logs WHERE level = "INFO"'))
    assert set(rows[0]) == {"AVG(latency_ms)"}
    assert rows[0]["AVG(latency_ms)"] == pytest.approx(8.7)


def test_average_lowercase_synonym(q2):
    rows = assert_ok(q2("SELECT average(bytes) AS a FROM logs"))
    assert rows[0]["a"] == pytest.approx(160)


def test_dotted_argument_default_name(write_log, q2):
    log = write_log(['{"h":{"s":1}}', '{"h":{"s":4}}'])
    rows = assert_ok(q2("SELECT SUM(h.s), MAX(h.s) FROM logs", log=log))
    assert rows == [{"SUM(h.s)": 5, "MAX(h.s)": 4}]


def test_group_field_default_name_is_dotted_text(write_log, q2):
    log = write_log(['{"h":{"s":"a"}}', '{"h":{"s":"b"}}', '{"h":{"s":"a"}}'])
    rows = assert_ok(q2("SELECT h.s, COUNT(*) FROM logs GROUP BY h.s", log=log))
    assert rows == [{"h.s": "a", "COUNT(*)": 2}, {"h.s": "b", "COUNT(*)": 1}]


def test_group_field_alias(q2):
    rows = assert_ok(q2("SELECT route AS r, COUNT(*) AS c FROM logs GROUP BY route"))
    assert rows == [{"r": "/a", "c": 5}, {"r": "/b", "c": 2}, {"r": "/c", "c": 1}]


def test_as_keyword_case_insensitive(q2):
    rows = assert_ok(q2("SELECT route as r, COUNT(*) As c FROM logs group by route"))
    assert rows == [{"r": "/a", "c": 5}, {"r": "/b", "c": 2}, {"r": "/c", "c": 1}]


def test_alias_on_plain_select_without_aggregates(q2):
    rows = assert_ok(q2('SELECT service AS s, host FROM logs WHERE level = "WARN"'))
    assert rows == [{"s": "worker", "host": "h3"}]


def test_same_field_twice_with_distinct_aliases(q2):
    rows = assert_ok(q2('SELECT host AS a, host AS b FROM logs WHERE level = "WARN"'))
    assert rows == [{"a": "h3", "b": "h3"}]


def test_same_agg_twice_with_distinct_aliases(q2):
    rows = assert_ok(q2("SELECT COUNT(*) AS a, COUNT(*) AS b FROM logs"))
    assert rows == [{"a": 8, "b": 8}]


# ---------------------------------------------------------------- grouping


def test_group_by_not_all_keys_selected(q2):
    rows = assert_ok(q2("SELECT COUNT(*) AS n FROM logs GROUP BY route"))
    assert rows == [{"n": 5}, {"n": 2}, {"n": 1}]


def test_group_by_multiple_fields(q2):
    rows = assert_ok(q2("SELECT route, host, COUNT(*) AS n FROM logs GROUP BY route, host"))
    assert rows == [
        {"route": "/a", "host": "h1", "n": 3},
        {"route": "/a", "host": "h2", "n": 2},
        {"route": "/b", "host": "h1", "n": 1},
        {"route": "/c", "host": "h3", "n": 1},
        {"route": "/b", "host": "h4", "n": 1},
    ]


def test_group_by_multiple_select_subset(q2):
    rows = assert_ok(q2("SELECT host, COUNT(*) AS n FROM logs GROUP BY route, host"))
    assert rows == [
        {"host": "h1", "n": 3},
        {"host": "h2", "n": 2},
        {"host": "h1", "n": 1},
        {"host": "h3", "n": 1},
        {"host": "h4", "n": 1},
    ]


def test_group_keys_types_distinct(write_log, q2):
    log = write_log(
        [
            '{"k":1}',
            '{"k":true}',
            '{"k":"1"}',
            '{"k":0}',
            '{"k":false}',
            '{"k":null}',
            '{"k":"true"}',
            '{"k":1}',
            '{"k":true}',
            '{}',
            '{"k":""}',
        ]
    )
    res = q2("SELECT k, COUNT(*) AS n FROM logs GROUP BY k", log=log)
    assert res.returncode == 0, res.stderr
    rows = res.json()
    assert len(rows) == 8
    kinds = [(type(r["k"]).__name__, r["k"], r["n"]) for r in rows]
    assert kinds == [
        ("int", 1, 2),
        ("bool", True, 2),
        ("str", "1", 1),
        ("int", 0, 1),
        ("bool", False, 1),
        ("NoneType", None, 2),
        ("str", "true", 1),
        ("str", "", 1),
    ]


def test_group_key_int_and_float_equal_number(write_log, q2):
    log = write_log(['{"k":1}', '{"k":1.0}', '{"k":2}'])
    rows = assert_ok(q2("SELECT COUNT(*) AS n FROM logs GROUP BY k", log=log))
    assert rows == [{"n": 2}, {"n": 1}]


def test_missing_and_null_group_together(write_log, q2):
    log = write_log(['{"k":null}', '{"x":1}', '{"k":"a"}'])
    rows = assert_ok(q2("SELECT k, COUNT(*) AS n FROM logs GROUP BY k", log=log))
    assert rows == [{"k": None, "n": 2}, {"k": "a", "n": 1}]


def test_group_by_empty_input_gives_empty_array(q2):
    rows = assert_ok(q2('SELECT service, COUNT(*) AS n FROM logs WHERE level = "NOPE" GROUP BY service'))
    assert rows == []


def test_global_aggregates_empty_input(q2):
    rows = assert_ok(
        q2(
            'SELECT COUNT(*) AS c, COUNT(bytes) AS cb, SUM(bytes) AS s, AVG(bytes) AS a, '
            'MIN(bytes) AS mn, MAX(bytes) AS mx, UNIQUE(bytes) AS u FROM logs WHERE level = "NOPE"'
        )
    )
    assert len(rows) == 1
    r = rows[0]
    assert r["c"] == 0
    assert r["cb"] == 0
    assert r["s"] is None
    assert r["a"] is None
    assert r["mn"] is None
    assert r["mx"] is None
    assert r["u"] == []


def test_global_aggregates_empty_file(write_log, q2):
    log = write_log("")
    rows = assert_ok(q2("SELECT COUNT(*) AS c FROM logs", log=log))
    assert rows == [{"c": 0}]


def test_where_applied_before_grouping(q2):
    rows = assert_ok(q2('SELECT host, COUNT(*) AS n FROM logs WHERE route = "/a" GROUP BY host'))
    assert rows == [{"host": "h1", "n": 3}, {"host": "h2", "n": 2}]


def test_group_order_first_encountered_after_filter(q2):
    rows = assert_ok(q2('SELECT host, COUNT(*) AS n FROM logs WHERE level != "INFO" GROUP BY host'))
    assert rows == [{"host": "h2", "n": 1}, {"host": "h3", "n": 1}]


# ---------------------------------------------------------------- aggregate semantics


def test_count_field_counts_complex_not_null(write_log, q2):
    log = write_log(['{"v":null}', '{}', '{"v":[]}', '{"v":{}}', '{"v":0}', '{"v":false}', '{"v":""}'])
    rows = assert_ok(q2("SELECT COUNT(v) AS c, COUNT(*) AS t FROM logs", log=log))
    assert rows == [{"c": 5, "t": 7}]


def test_count_field_all_null_is_zero(write_log, q2):
    log = write_log(['{"v":null}', '{}'])
    rows = assert_ok(q2("SELECT COUNT(v) AS c FROM logs", log=log))
    assert rows == [{"c": 0}]


def test_sum_avg_ignore_non_numeric(write_log, q2):
    log = write_log(
        ['{"v":1}', '{"v":"2"}', '{"v":true}', '{"v":[3]}', '{"v":{"a":4}}', '{"v":null}', '{}', '{"v":2.5}']
    )
    rows = assert_ok(q2("SELECT SUM(v) AS s, AVG(v) AS a FROM logs", log=log))
    assert rows[0]["s"] == pytest.approx(3.5)
    assert rows[0]["a"] == pytest.approx(1.75)


def test_sum_avg_null_when_no_numbers(write_log, q2):
    log = write_log(['{"v":"1"}', '{"v":true}', '{"v":null}', '{}'])
    rows = assert_ok(q2("SELECT SUM(v) AS s, AVG(v) AS a FROM logs", log=log))
    assert rows == [{"s": None, "a": None}]


def test_sum_of_ints_is_integer(write_log, q2):
    log = write_log(['{"v":1}', '{"v":2}'])
    res = q2("SELECT SUM(v) AS s FROM logs", log=log)
    rows = assert_ok(res)
    assert rows == [{"s": 3}]


def test_min_max_strings_when_no_numbers(write_log, q2):
    log = write_log(['{"v":"banana"}', '{"v":"apple"}', '{"v":"cherry"}', '{"v":true}', '{"v":null}'])
    rows = assert_ok(q2("SELECT MIN(v) AS mn, MAX(v) AS mx FROM logs", log=log))
    assert rows == [{"mn": "apple", "mx": "cherry"}]


def test_min_max_string_lexicographic_not_numeric(write_log, q2):
    log = write_log(['{"v":"10"}', '{"v":"9"}', '{"v":"Z"}', '{"v":"a"}'])
    rows = assert_ok(q2("SELECT MIN(v) AS mn, MAX(v) AS mx FROM logs", log=log))
    assert rows == [{"mn": "10", "mx": "a"}]


def test_min_max_numbers_take_priority_over_strings(write_log, q2):
    log = write_log(['{"v":"a"}', '{"v":5}', '{"v":"zzz"}', '{"v":-2.5}', '{"v":"0"}'])
    rows = assert_ok(q2("SELECT MIN(v) AS mn, MAX(v) AS mx FROM logs", log=log))
    assert rows == [{"mn": -2.5, "mx": 5}]


def test_min_max_ignore_bool_and_complex(write_log, q2):
    log = write_log(['{"v":true}', '{"v":[1]}', '{"v":{"a":1}}', '{"v":false}'])
    rows = assert_ok(q2("SELECT MIN(v) AS mn, MAX(v) AS mx FROM logs", log=log))
    assert rows == [{"mn": None, "mx": None}]


def test_min_max_bool_not_treated_as_number(write_log, q2):
    log = write_log(['{"v":true}', '{"v":3}', '{"v":false}'])
    rows = assert_ok(q2("SELECT MIN(v) AS mn, MAX(v) AS mx FROM logs", log=log))
    assert rows == [{"mn": 3, "mx": 3}]


def test_sum_ignores_booleans(write_log, q2):
    log = write_log(['{"v":true}', '{"v":3}', '{"v":true}'])
    rows = assert_ok(q2("SELECT SUM(v) AS s, AVG(v) AS a FROM logs", log=log))
    assert rows[0]["s"] == 3
    assert rows[0]["a"] == pytest.approx(3)


def test_unique_type_distinct(write_log, q2):
    log = write_log(['{"v":1}', '{"v":true}', '{"v":"1"}', '{"v":1}', '{"v":0}', '{"v":false}', '{"v":true}'])
    res = q2("SELECT UNIQUE(v) AS u FROM logs", log=log)
    u = assert_ok(res)[0]["u"]
    assert [(type(x).__name__, x) for x in u] == [
        ("int", 1),
        ("bool", True),
        ("str", "1"),
        ("int", 0),
        ("bool", False),
    ]


def test_unique_missing_treated_as_null(write_log, q2):
    log = write_log(['{"v":"a"}', '{}', '{"v":null}', '{"v":"a"}'])
    u = assert_ok(q2("SELECT UNIQUE(v) AS u FROM logs", log=log))[0]["u"]
    assert u == ["a", None]


def test_unique_arrays_order_matters_and_nested_objects(write_log, q2):
    log = write_log(
        [
            '{"v":[1,2]}',
            '{"v":[2,1]}',
            '{"v":{"a":{"x":1,"y":[1,{"p":1,"q":2}]},"b":2}}',
            '{"v":{"b":2,"a":{"y":[1,{"q":2,"p":1}],"x":1}}}',
            '{"v":[{"a":1,"b":2}]}',
            '{"v":[{"b":2,"a":1}]}',
            '{"v":[]}',
            '{"v":{}}',
        ]
    )
    u = assert_ok(q2("SELECT UNIQUE(v) AS u FROM logs", log=log))[0]["u"]
    assert u == [
        [1, 2],
        [2, 1],
        {"a": {"x": 1, "y": [1, {"p": 1, "q": 2}]}, "b": 2},
        [{"a": 1, "b": 2}],
        [],
        {},
    ]


def test_unique_preserves_first_seen_key_order(write_log, q2):
    log = write_log(['{"v":{"b":2,"a":1}}', '{"v":{"a":1,"b":2}}'])
    res = q2("SELECT UNIQUE(v) AS u FROM logs", log=log)
    assert assert_ok(res) == [{"u": [{"b": 2, "a": 1}]}]
    out = json.loads(res.stdout)
    assert list(out[0]["u"][0].keys()) == ["b", "a"]


def test_unique_per_group(q2):
    rows = assert_ok(q2("SELECT service, UNIQUE(route) AS r FROM logs GROUP BY service"))
    assert rows == [
        {"service": "api", "r": ["/a"]},
        {"service": "web", "r": ["/b"]},
        {"service": "worker", "r": ["/c"]},
        {"service": None, "r": ["/b"]},
    ]


def test_aggregate_over_dotted_missing_path(write_log, q2):
    log = write_log(['{"a":{"b":1}}', '{"a":5}', '{"a":{"b":"x"}}', '{"a":{"b":2}}'])
    rows = assert_ok(q2("SELECT COUNT(a.b) AS c, SUM(a.b) AS s, UNIQUE(a.b) AS u FROM logs", log=log))
    assert rows == [{"c": 3, "s": 3, "u": [1, None, "x", 2]}]


def test_grouped_aggregate_output_to_file(logs2, tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(
        [
            "--log-file",
            str(logs2),
            "--query",
            "SELECT route, COUNT(*) AS n FROM logs GROUP BY route",
            "--output",
            str(out),
        ]
    )
    assert res.returncode == 0, res.stderr
    assert json.loads(out.read_text(encoding="utf-8")) == [
        {"route": "/a", "n": 5},
        {"route": "/b", "n": 2},
        {"route": "/c", "n": 1},
    ]


def test_large_file_grouping(write_log, q2):
    lines = []
    for i in range(20000):
        lines.append(json.dumps({"g": f"g{i % 7}", "v": i}))
    log = write_log(lines)
    rows = assert_ok(q2("SELECT g, COUNT(*) AS n, SUM(v) AS s, MAX(v) AS mx FROM logs GROUP BY g", log=log))
    expected = []
    for k in range(7):
        vals = [i for i in range(20000) if i % 7 == k]
        expected.append({"g": f"g{k}", "n": len(vals), "s": sum(vals), "mx": max(vals)})
    assert rows == expected


def test_whitespace_in_agg_call(q2):
    rows = assert_ok(q2("SELECT COUNT( * ) AS c, SUM( bytes ) AS s FROM logs"))
    assert rows == [{"c": 8, "s": 800}]


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "sql",
    [
        # SELECT * with aggregates
        "SELECT *, COUNT(*) FROM logs",
        # non-aggregate field not in GROUP BY
        "SELECT level, COUNT(*) FROM logs",
        "SELECT level, COUNT(*) FROM logs GROUP BY service",
        "SELECT level, service, COUNT(*) FROM logs GROUP BY level",
        # duplicate output keys
        "SELECT COUNT(*), COUNT(*) FROM logs",
        "SELECT COUNT(*) AS n, SUM(bytes) AS n FROM logs",
        "SELECT level, COUNT(*) AS level FROM logs GROUP BY level",
        "SELECT level AS x, service AS x FROM logs",
        "SELECT level, service AS level FROM logs",
        "SELECT AVG(bytes), AVERAGE(bytes) FROM logs",
        "SELECT SUM(bytes) AS s, bytes AS s FROM logs GROUP BY bytes",
        # duplicate GROUP BY fields
        "SELECT level, COUNT(*) FROM logs GROUP BY level, level",
        "SELECT COUNT(*) FROM logs GROUP BY a.b, level, a.b",
        # syntax errors
        "SELECT COUNT() FROM logs",
        "SELECT SUM(*) FROM logs",
        "SELECT AVG(*) FROM logs",
        "SELECT MIN(*) FROM logs",
        "SELECT UNIQUE(*) FROM logs",
        "SELECT COUNT(a, b) FROM logs",
        "SELECT COUNT(*  FROM logs",
        "SELECT SUM(bytes FROM logs",
        "SELECT MEDIAN(bytes) FROM logs",
        "SELECT SUM(COUNT(*)) FROM logs",
        'SELECT SUM("x") FROM logs',
        "SELECT SUM(1) FROM logs",
        "SELECT COUNT(*) AS FROM logs",
        "SELECT COUNT(*) AS 1x FROM logs",
        'SELECT COUNT(*) AS "n" FROM logs',
        "SELECT COUNT(*) AS a.b FROM logs",
        "SELECT level AS FROM logs",
        "SELECT COUNT(*) FROM logs GROUP BY",
        "SELECT COUNT(*) FROM logs GROUP level",
        "SELECT COUNT(*) FROM logs GROUP BY level,",
        "SELECT COUNT(*) FROM logs GROUP BY *",
        "SELECT COUNT(*) FROM logs GROUP BY COUNT(*)",
        'SELECT COUNT(*) FROM logs GROUP BY level WHERE level = "INFO"',
        "SELECT COUNT(*) FROM logs GROUP BY level HAVING COUNT(*) > 1",
        "SELECT COUNT(*) FROM logs GROUP BY level ORDER BY level",
        "SELECT COUNT(*) FROM logs WHERE COUNT(*) > 1",
        "SELECT COUNT(*) FROM logs GROUP BY level extra",
    ],
)
def test_invalid_aggregate_queries(q2, sql):
    assert_error(q2(sql))


def test_semantic_error_does_not_write_output(logs2, tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(
        ["--log-file", str(logs2), "--query", "SELECT level, COUNT(*) FROM logs", "--output", str(out)]
    )
    assert_error(res)
    assert not out.exists()
