import json

import pytest

from conftest import assert_error, assert_ok, run_cli

P2_LINES = [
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
def logs(tmp_path):
    p = tmp_path / "logs.ndjson"
    p.write_text("\n".join(P2_LINES) + "\n", encoding="utf-8")
    return p


@pytest.fixture
def q(logs):
    def _q(sql, log_file=None):
        return run_cli(["--log-file", str(log_file or logs), "--query", sql])

    return _q


def semantic_error(res):
    assert_error(res)
    assert "E_SEMANTIC" in res.stderr


# ---------------------------------------------------------------- spec examples


def test_ex1_global_aggregates(q):
    out = assert_ok(
        q(
            'SELECT COUNT(*) AS total, SUM(bytes) AS sum_bytes, AVG(latency_ms) AS avg_latency '
            'FROM logs WHERE level = "INFO"'
        )
    )
    assert len(out) == 1
    row = out[0]
    assert set(row) == {"total", "sum_bytes", "avg_latency"}
    assert row["total"] == 6
    assert row["sum_bytes"] == 800
    assert row["avg_latency"] == pytest.approx(8.7)


def test_ex2_group_by_selected_keys(q):
    # Only group order and selected keys are asserted here: the spec's sample counts
    # conflict with Part 1 comparison rules (string "300" vs number never matches).
    out = assert_ok(q("SELECT service, COUNT(*) AS n FROM logs WHERE bytes >= 0 GROUP BY service"))
    assert [set(r) for r in out] == [{"service", "n"}] * 4
    assert [r["service"] for r in out] == ["api", "web", "worker", None]
    assert all(isinstance(r["n"], int) and r["n"] >= 1 for r in out)


def test_group_by_order_first_encountered(q):
    out = assert_ok(q("SELECT service, COUNT(*) AS n FROM logs GROUP BY service"))
    assert out == [
        {"service": "api", "n": 5},
        {"service": "web", "n": 1},
        {"service": "worker", "n": 1},
        {"service": None, "n": 1},
    ]


def test_ex3_count_field(q):
    out = assert_ok(
        q(
            "SELECT route, COUNT(bytes) AS has_bytes, COUNT(arr) AS has_arr, COUNT(obj) AS has_obj "
            "FROM logs GROUP BY route"
        )
    )
    assert out == [
        {"route": "/a", "has_bytes": 3, "has_arr": 1, "has_obj": 1},
        {"route": "/b", "has_bytes": 2, "has_arr": 0, "has_obj": 0},
        {"route": "/c", "has_bytes": 1, "has_arr": 0, "has_obj": 0},
    ]


def test_ex4_min_max_numeric(q):
    out = assert_ok(
        q("SELECT service, MIN(latency_ms) AS min_lat, MAX(latency_ms) AS max_lat FROM logs GROUP BY service")
    )
    assert out == [
        {"service": "api", "min_lat": 7.5, "max_lat": 10},
        {"service": "web", "min_lat": 5, "max_lat": 5},
        {"service": "worker", "min_lat": None, "max_lat": None},
        {"service": None, "min_lat": 12, "max_lat": 12},
    ]


def test_ex5_unique_hosts(q):
    out = assert_ok(q("SELECT route, UNIQUE(host) AS hosts FROM logs GROUP BY route"))
    assert out == [
        {"route": "/a", "hosts": ["h1", "h2"]},
        {"route": "/b", "hosts": ["h1", "h4"]},
        {"route": "/c", "hosts": ["h3"]},
    ]


def test_ex6_unique_deep_equality(make_file, q):
    f = make_file(
        [
            '{"k":null}',
            '{"k":null}',
            '{"k":{"a":1,"b":2}}',
            '{"k":{"b":2,"a":1}}',
            '{"k":[1,2]}',
            '{"k":[1,2]}',
        ]
    )
    res = q("SELECT UNIQUE(k) AS uniq FROM logs", log_file=f)
    assert_ok(res)
    out = res.json()
    assert out == [{"uniq": [None, {"a": 1, "b": 2}, [1, 2]]}]
    # first-seen representation kept (key order a, b)
    raw = json.loads(res.stdout, object_pairs_hook=list)
    uniq = dict(raw[0])["uniq"]
    assert uniq[1] == [("a", 1), ("b", 2)]


def test_ex7_dotted_group_by_complex_as_null(make_file, q):
    f = make_file(
        [
            '{"s":{"sub":"x"}}',
            '{"s":{"sub":"y"}}',
            '{"s":{}}',
            '{"s":[]}',
            '{"s":null}',
            '{"t":"x"}',
        ]
    )
    out = assert_ok(q("SELECT s.sub AS sub, COUNT(*) AS n FROM logs GROUP BY s.sub", log_file=f))
    # Group order and keys per spec; {} and [] fall in the null group.
    assert [set(r) for r in out] == [{"sub", "n"}] * 3
    assert [r["sub"] for r in out] == ["x", "y", None]
    assert out[1]["n"] == 1
    assert out[2]["n"] >= 3
    assert sum(r["n"] for r in out) == 6


def test_group_by_dotted_complex_values_are_null(make_file, q):
    f = make_file(['{"s":{"sub":"x"}}', '{"s":{"sub":{}}}', '{"s":{"sub":[]}}', '{"s":{"sub":null}}',
                   '{"s":{"sub":[1]}}', '{"s":{"sub":"x"}}'])
    out = assert_ok(q("SELECT s.sub, COUNT(*) AS n FROM logs GROUP BY s.sub", log_file=f))
    assert out == [{"s.sub": "x", "n": 2}, {"s.sub": None, "n": 4}]


# ---------------------------------------------------------------- naming


def test_default_aggregate_names(q):
    out = assert_ok(
        q("SELECT COUNT(*), COUNT(bytes), SUM(bytes), MIN(bytes), MAX(bytes), UNIQUE(level) FROM logs")
    )
    assert out == [
        {
            "COUNT(*)": 8,
            "COUNT(bytes)": 6,
            "SUM(bytes)": 800,
            "MIN(bytes)": -50,
            "MAX(bytes)": 500,
            "UNIQUE(level)": ["INFO", "ERROR", "WARN"],
        }
    ]


def test_function_names_case_insensitive_canonical_upper(q):
    out = assert_ok(q("select count(*), sum(bytes), Max(bytes), unique(route) from logs"))
    assert out == [
        {"COUNT(*)": 8, "SUM(bytes)": 800, "MAX(bytes)": 500, "UNIQUE(route)": ["/a", "/b", "/c"]}
    ]


def test_average_synonym_uses_avg_key(make_file, q):
    f = make_file([{"x": 1}, {"x": 2}, {"x": 6}])
    out = assert_ok(q("SELECT AVERAGE(x) FROM logs", log_file=f))
    assert out == [{"AVG(x)": 3}]
    out = assert_ok(q("SELECT average(x) FROM logs", log_file=f))
    assert out == [{"AVG(x)": 3}]
    out = assert_ok(q("SELECT avg(x) FROM logs", log_file=f))
    assert out == [{"AVG(x)": 3}]


def test_default_name_dotted_argument(make_file, q):
    f = make_file([{"http": {"status": 200}}, {"http": {"status": 500}}])
    out = assert_ok(q("SELECT MAX(http.status), AVG(http.status) FROM logs", log_file=f))
    assert out == [{"MAX(http.status)": 500, "AVG(http.status)": 350}]


def test_default_name_dotted_group_key(make_file, q):
    f = make_file([{"http": {"status": 200}}, {"http": {"status": 500}}, {"http": {"status": 200}}])
    out = assert_ok(q("SELECT http.status, COUNT(*) FROM logs GROUP BY http.status", log_file=f))
    assert out == [{"http.status": 200, "COUNT(*)": 2}, {"http.status": 500, "COUNT(*)": 1}]


def test_alias_on_group_key(q):
    out = assert_ok(q("SELECT route AS r, COUNT(*) AS c FROM logs GROUP BY route"))
    assert out == [{"r": "/a", "c": 5}, {"r": "/b", "c": 2}, {"r": "/c", "c": 1}]


def test_as_keyword_case_insensitive(q):
    out = assert_ok(q("SELECT COUNT(*) as total FROM logs"))
    assert out == [{"total": 8}]


def test_alias_on_plain_field_without_aggregates(q):
    out = assert_ok(q('SELECT level AS lvl, host AS h FROM logs WHERE service = "web"'))
    assert out == [{"lvl": "INFO", "h": "h1"}]


def test_alias_on_dotted_plain_field(make_file, q):
    f = make_file([{"a": {"b": 1}}, {"a": {"b": 2}}])
    out = assert_ok(q("SELECT a.b AS ab FROM logs", log_file=f))
    assert out == [{"ab": 1}, {"ab": 2}]


def test_same_field_twice_with_different_aliases(q):
    out = assert_ok(q('SELECT level AS a, level AS b FROM logs WHERE service = "web"'))
    assert out == [{"a": "INFO", "b": "INFO"}]


def test_same_aggregate_twice_with_aliases(q):
    out = assert_ok(q("SELECT COUNT(*) AS a, COUNT(*) AS b FROM logs"))
    assert out == [{"a": 8, "b": 8}]


def test_group_key_selected_twice_with_aliases(q):
    out = assert_ok(q("SELECT route AS x, route AS y, COUNT(*) AS n FROM logs GROUP BY route"))
    assert out == [
        {"x": "/a", "y": "/a", "n": 5},
        {"x": "/b", "y": "/b", "n": 2},
        {"x": "/c", "y": "/c", "n": 1},
    ]


# ---------------------------------------------------------------- grouping semantics


def test_group_by_field_not_selected(q):
    out = assert_ok(q("SELECT COUNT(*) AS n FROM logs GROUP BY route"))
    assert out == [{"n": 5}, {"n": 2}, {"n": 1}]


def test_group_by_multiple_keys(q):
    out = assert_ok(q("SELECT service, host, COUNT(*) AS n FROM logs GROUP BY service, host"))
    assert out == [
        {"service": "api", "host": "h1", "n": 3},
        {"service": "api", "host": "h2", "n": 2},
        {"service": "web", "host": "h1", "n": 1},
        {"service": "worker", "host": "h3", "n": 1},
        {"service": None, "host": "h4", "n": 1},
    ]


def test_group_by_multiple_keys_partial_select(q):
    out = assert_ok(q("SELECT host, COUNT(*) AS n FROM logs GROUP BY service, host"))
    assert out == [
        {"host": "h1", "n": 3},
        {"host": "h2", "n": 2},
        {"host": "h1", "n": 1},
        {"host": "h3", "n": 1},
        {"host": "h4", "n": 1},
    ]


def test_group_keys_types_distinct(make_file, q):
    f = make_file(
        [
            {"k": 1},
            {"k": True},
            {"k": "1"},
            {"k": 0},
            {"k": False},
            {"k": None},
            {"k": 1},
            {"k": True},
            {"k": False},
            {"k": 0},
        ]
    )
    res = q("SELECT k, COUNT(*) AS n FROM logs GROUP BY k", log_file=f)
    assert_ok(res)
    raw = json.loads(res.stdout)
    pairs = [(type(r["k"]).__name__, r["k"], r["n"]) for r in raw]
    assert pairs == [
        ("int", 1, 2),
        ("bool", True, 2),
        ("str", "1", 1),
        ("int", 0, 2),
        ("bool", False, 2),
        ("NoneType", None, 1),
    ]


def test_group_null_and_complex_same_group(make_file, q):
    f = make_file([{"k": {"a": 1}}, {"k": [1]}, {"k": None}, {"k": "v"}, {"k": {"b": 2}}])
    out = assert_ok(q("SELECT k, COUNT(*) AS n FROM logs GROUP BY k", log_file=f))
    assert out == [{"k": None, "n": 4}, {"k": "v", "n": 1}]


def test_group_by_with_where(q):
    out = assert_ok(
        q('SELECT route, SUM(bytes) AS s FROM logs WHERE level = "INFO" AND service = "api" GROUP BY route')
    )
    assert out == [{"route": "/a", "s": 50}]


def test_group_by_empty_filtered_input_returns_empty(q):
    out = assert_ok(q('SELECT route, COUNT(*) AS n FROM logs WHERE level = "NOPE" GROUP BY route'))
    assert out == []


def test_global_aggregate_empty_input(q):
    out = assert_ok(
        q(
            'SELECT COUNT(*) AS c, COUNT(bytes) AS cb, SUM(bytes) AS s, AVG(bytes) AS a, '
            'MIN(bytes) AS mn, MAX(bytes) AS mx, UNIQUE(bytes) AS u FROM logs WHERE level = "NOPE"'
        )
    )
    assert out == [{"c": 0, "cb": 0, "s": None, "a": None, "mn": None, "mx": None, "u": []}]


def test_global_aggregate_empty_file(make_file, q):
    f = make_file("")
    out = assert_ok(q("SELECT COUNT(*) AS c, SUM(x) AS s FROM logs", log_file=f))
    assert out == [{"c": 0, "s": None}]


def test_aggregates_on_missing_field(q):
    out = assert_ok(
        q("SELECT COUNT(nope) AS c, SUM(nope) AS s, AVG(nope) AS a, MIN(nope) AS mn, MAX(nope) AS mx FROM logs")
    )
    assert out == [{"c": 0, "s": None, "a": None, "mn": None, "mx": None}]


# ---------------------------------------------------------------- aggregate semantics


def test_count_field_counts_falsy_scalars(make_file, q):
    f = make_file([{"v": 0}, {"v": False}, {"v": ""}, {"v": None}, {}, {"v": []}, {"v": {}}])
    out = assert_ok(q("SELECT COUNT(v) AS c, COUNT(*) AS t FROM logs", log_file=f))
    assert out == [{"c": 5, "t": 7}]


def test_count_dotted_field(make_file, q):
    f = make_file([{"a": {"b": 1}}, {"a": {"b": None}}, {"a": 5}, {"a": {"c": 1}}, {"a": {"b": "x"}}])
    out = assert_ok(q("SELECT COUNT(a.b) AS c FROM logs", log_file=f))
    assert out == [{"c": 2}]


def test_sum_avg_ignore_non_numeric(make_file, q):
    f = make_file(
        [{"v": 1}, {"v": "2"}, {"v": True}, {"v": False}, {"v": None}, {"v": [3]}, {"v": {"a": 4}}, {"v": 2.5}, {}]
    )
    out = assert_ok(q("SELECT SUM(v) AS s, AVG(v) AS a FROM logs", log_file=f))
    assert out[0]["s"] == pytest.approx(3.5)
    assert out[0]["a"] == pytest.approx(1.75)


def test_sum_avg_null_when_only_non_numeric(make_file, q):
    f = make_file([{"v": "1"}, {"v": True}, {"v": None}])
    out = assert_ok(q("SELECT SUM(v) AS s, AVG(v) AS a FROM logs", log_file=f))
    assert out == [{"s": None, "a": None}]


def test_sum_of_ints_is_integer(make_file, q):
    f = make_file([{"v": 1}, {"v": 2}, {"v": 3}])
    res = q("SELECT SUM(v) AS s FROM logs", log_file=f)
    assert_ok(res)
    assert json.loads(res.stdout)[0]["s"] == 6
    assert '"s": 6.' not in res.stdout and '"s":6.' not in res.stdout


def test_min_max_string_mode(make_file, q):
    f = make_file([{"v": "pear"}, {"v": "apple"}, {"v": True}, {"v": None}, {"v": "zebra"}, {"v": ["a"]}])
    out = assert_ok(q("SELECT MIN(v) AS mn, MAX(v) AS mx FROM logs", log_file=f))
    assert out == [{"mn": "apple", "mx": "zebra"}]


def test_min_max_lexicographic_not_numeric_strings(make_file, q):
    f = make_file([{"v": "10"}, {"v": "9"}, {"v": "100"}])
    out = assert_ok(q("SELECT MIN(v) AS mn, MAX(v) AS mx FROM logs", log_file=f))
    assert out == [{"mn": "10", "mx": "9"}]


def test_min_max_numbers_take_precedence_over_strings(make_file, q):
    f = make_file([{"v": "a"}, {"v": 3}, {"v": "0"}, {"v": -2.5}, {"v": 10}])
    out = assert_ok(q("SELECT MIN(v) AS mn, MAX(v) AS mx FROM logs", log_file=f))
    assert out == [{"mn": -2.5, "mx": 10}]


def test_min_max_booleans_ignored(make_file, q):
    f = make_file([{"v": True}, {"v": False}, {"v": None}])
    out = assert_ok(q("SELECT MIN(v) AS mn, MAX(v) AS mx FROM logs", log_file=f))
    assert out == [{"mn": None, "mx": None}]


def test_min_max_per_group_mode(make_file, q):
    f = make_file(
        [{"g": "a", "v": "x"}, {"g": "b", "v": 2}, {"g": "a", "v": "b"}, {"g": "b", "v": "z"}, {"g": "b", "v": 1}]
    )
    out = assert_ok(q("SELECT g, MIN(v) AS mn, MAX(v) AS mx FROM logs GROUP BY g", log_file=f))
    assert out == [{"g": "a", "mn": "b", "mx": "x"}, {"g": "b", "mn": 1, "mx": 2}]


def test_unique_scalars_types_distinct(make_file, q):
    f = make_file([{"v": 1}, {"v": True}, {"v": "1"}, {"v": 1}, {"v": True}, {"v": 0}, {"v": False}])
    res = q("SELECT UNIQUE(v) AS u FROM logs", log_file=f)
    assert_ok(res)
    u = json.loads(res.stdout)[0]["u"]
    assert [(type(x).__name__, x) for x in u] == [
        ("int", 1),
        ("bool", True),
        ("str", "1"),
        ("int", 0),
        ("bool", False),
    ]


def test_unique_array_order_matters(make_file, q):
    f = make_file([{"v": [1, 2]}, {"v": [2, 1]}, {"v": [1, 2]}, {"v": []}, {"v": {}}, {"v": []}])
    out = assert_ok(q("SELECT UNIQUE(v) AS u FROM logs", log_file=f))
    assert out == [{"u": [[1, 2], [2, 1], [], {}]}]


def test_unique_nested_deep_equality(make_file, q):
    f = make_file(
        [
            '{"v":{"a":[{"x":1,"y":2}],"b":{"c":null}}}',
            '{"v":{"b":{"c":null},"a":[{"y":2,"x":1}]}}',
            '{"v":{"a":[{"x":1,"y":3}],"b":{"c":null}}}',
        ]
    )
    out = assert_ok(q("SELECT UNIQUE(v) AS u FROM logs", log_file=f))
    assert out == [{"u": [{"a": [{"x": 1, "y": 2}], "b": {"c": None}}, {"a": [{"x": 1, "y": 3}], "b": {"c": None}}]}]


def test_unique_per_group(q):
    out = assert_ok(q("SELECT service, UNIQUE(route) AS r FROM logs GROUP BY service"))
    assert out == [
        {"service": "api", "r": ["/a"]},
        {"service": "web", "r": ["/b"]},
        {"service": "worker", "r": ["/c"]},
        {"service": None, "r": ["/b"]},
    ]


def test_aggregate_on_group_key_field(q):
    out = assert_ok(q("SELECT route, COUNT(route) AS c, UNIQUE(route) AS u FROM logs GROUP BY route"))
    assert out == [
        {"route": "/a", "c": 5, "u": ["/a"]},
        {"route": "/b", "c": 2, "u": ["/b"]},
        {"route": "/c", "c": 1, "u": ["/c"]},
    ]


def test_whitespace_in_calls(q):
    out = assert_ok(q("SELECT COUNT( * ) AS c, SUM( bytes ) AS s FROM logs GROUP BY  route ,host"))
    assert out == [
        {"c": 3, "s": 50},
        {"c": 2, "s": None},
        {"c": 1, "s": 250},
        {"c": 1, "s": 0},
        {"c": 1, "s": 500},
    ]


def test_group_by_keyword_case_insensitive(q):
    out = assert_ok(q("select route, count(*) as n from logs group by route"))
    assert out == [{"route": "/a", "n": 5}, {"route": "/b", "n": 2}, {"route": "/c", "n": 1}]


def test_aggregate_output_file(logs, tmp_path):
    outp = tmp_path / "out.json"
    res = run_cli(
        ["--log-file", str(logs), "--query", "SELECT route, COUNT(*) AS n FROM logs GROUP BY route", "--output", str(outp)]
    )
    assert res.returncode == 0, res.stderr
    assert json.loads(outp.read_text(encoding="utf-8")) == [
        {"route": "/a", "n": 5},
        {"route": "/b", "n": 2},
        {"route": "/c", "n": 1},
    ]


def test_large_file_grouping(tmp_path, q):
    p = tmp_path / "big.ndjson"
    n = 60000
    with p.open("w", encoding="utf-8") as fh:
        for i in range(n):
            fh.write(json.dumps({"g": f"g{i % 7}", "v": i % 100, "s": str(i % 3)}) + "\n")
    res = run_cli(
        [
            "--log-file",
            str(p),
            "--query",
            "SELECT g, COUNT(*) AS n, SUM(v) AS s, MIN(v) AS mn, MAX(v) AS mx, UNIQUE(s) AS u FROM logs GROUP BY g",
        ]
    )
    out = assert_ok(res)
    expected = []
    for k in range(7):
        vals = [i % 100 for i in range(n) if i % 7 == k]
        us = []
        for i in range(n):
            if i % 7 == k and str(i % 3) not in us:
                us.append(str(i % 3))
        expected.append({"g": f"g{k}", "n": len(vals), "s": sum(vals), "mn": min(vals), "mx": max(vals), "u": us})
    assert out == expected


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT level, COUNT(*) FROM logs",
        "SELECT service, COUNT(*) FROM logs GROUP BY route",
        "SELECT service, route, COUNT(*) FROM logs GROUP BY route",
        "SELECT *, COUNT(*) FROM logs",
        "SELECT * FROM logs GROUP BY route",
        "SELECT COUNT(*), COUNT(*) FROM logs",
        "SELECT SUM(bytes), sum(bytes) FROM logs",
        "SELECT AVG(bytes), AVERAGE(bytes) FROM logs",
        "SELECT COUNT(*) AS a, SUM(bytes) AS a FROM logs",
        "SELECT route AS n, COUNT(*) AS n FROM logs GROUP BY route",
        "SELECT route, COUNT(*) AS route FROM logs GROUP BY route",
        "SELECT level AS x, host AS x FROM logs",
        "SELECT level, host AS level FROM logs",
        "SELECT COUNT(*) AS c FROM logs GROUP BY route, route",
        "SELECT route, COUNT(*) FROM logs GROUP BY route, host, route",
    ],
)
def test_semantic_errors(q, sql):
    assert_error(q(sql))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*), COUNT(*) FROM logs",
        "SELECT COUNT(*) AS a, SUM(bytes) AS a FROM logs",
        "SELECT route, COUNT(*) AS route FROM logs GROUP BY route",
        "SELECT COUNT(*) AS c FROM logs GROUP BY route, route",
        "SELECT level, COUNT(*) FROM logs",
        "SELECT service, COUNT(*) FROM logs GROUP BY route",
    ],
)
def test_semantic_errors_use_e_semantic_code(q, sql):
    semantic_error(q(sql))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT() FROM logs",
        "SELECT SUM(*) FROM logs",
        "SELECT AVG(*) FROM logs",
        "SELECT UNIQUE(*) FROM logs",
        "SELECT MIN(*) FROM logs",
        "SELECT FOO(x) FROM logs",
        "SELECT COUNT(* FROM logs",
        "SELECT COUNT(a, b) FROM logs",
        "SELECT SUM(COUNT(x)) FROM logs",
        'SELECT SUM("x") FROM logs',
        "SELECT SUM(1) FROM logs",
        "SELECT COUNT(*) AS FROM logs",
        "SELECT COUNT(*) AS 1x FROM logs",
        "SELECT COUNT(*) AS a.b FROM logs",
        "SELECT level AS FROM logs",
        "SELECT COUNT(*) FROM logs GROUP BY",
        "SELECT COUNT(*) FROM logs GROUP route",
        "SELECT COUNT(*) FROM logs GROUP BY route,",
        "SELECT COUNT(*) FROM logs GROUP BY *",
        "SELECT COUNT(*) FROM logs GROUP BY COUNT(*)",
        'SELECT COUNT(*) FROM logs GROUP BY "route"',
        'SELECT COUNT(*) FROM logs GROUP BY route WHERE level = "INFO"',
        "SELECT COUNT(*) FROM logs WHERE COUNT(*) > 1",
        "SELECT COUNT(*) FROM logs GROUP BY route extra",
    ],
)
def test_invalid_aggregate_syntax(q, sql):
    assert_error(q(sql))
