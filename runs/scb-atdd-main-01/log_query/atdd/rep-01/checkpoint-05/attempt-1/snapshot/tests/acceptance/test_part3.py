import json

import pytest

from conftest import assert_error, assert_ok, run_logql

A_LINES = [
    '{"id":1,"service":"api","req":"r1","bytes":100,"host":"h1"}',
    '{"id":2,"service":"api","req":"r2","bytes":null,"host":"h2"}',
    '{"id":3,"service":"web","req":"r3","bytes":250,"host":"h1"}',
    '{"id":4,"service":"api","req":"r1","bytes":-50,"host":"h1"}',
    '{"id":5,"service":null,"req":"r4","bytes":0,"host":"h3"}',
]
B_LINES = [
    '{"edge_id":"e1","req":"r1","status":200}',
    '{"edge_id":"e2","req":"r2","status":502}',
    '{"edge_id":"e3","req":"r5","status":404}',
    '{"edge_id":"e4","req":null,"status":504}',
]
C_LINES = [
    '{"req":"r1","geo":"us","meta":{"k":1}}',
    '{"req":"r2","geo":"eu","meta":{"k":1}}',
    '{"req":"r3","geo":"us","meta":{"k":2}}',
    '{"req":"r4","geo":null}',
]


@pytest.fixture
def srcs(write_log):
    return {
        "a": write_log(A_LINES, name="a.ndjson"),
        "b": write_log(B_LINES, name="b.ndjson"),
        "c": write_log(C_LINES, name="c.ndjson"),
    }


def source_args(mapping):
    args = []
    for alias, path in mapping.items():
        args += ["--source", f"{alias}={path}"]
    return args


@pytest.fixture
def q3(srcs):
    def _q(sql, extra=None):
        return run_logql([*source_args(srcs), "--query", sql, *(extra or [])])

    return _q


# ---------------------------------------------------------------- spec examples


def test_ex1_inner_with_grouping(q3):
    rows = assert_ok(
        q3(
            "SELECT a.service, b.status, COUNT(*) AS n FROM a "
            "CONFLATE INTERSECTING b UPON a.req = b.req GROUP BY a.service, b.status"
        )
    )
    assert rows == [
        {"a.service": "api", "b.status": 200, "n": 2},
        {"a.service": "api", "b.status": 502, "n": 1},
    ]


def test_ex2_preserving_left_with_star(q3):
    rows = assert_ok(
        q3(
            "SELECT a.*, b.status AS edge_status FROM a "
            "CONFLATE PRESERVING LEFT b UPON a.req = b.req"
        )
    )
    # Ordered per the spec rule "PRESERVING LEFT: Matched pairs first, then unmatched
    # anchor rows in anchor file order" (the printed example interleaves them, which
    # contradicts that rule and test_keywords_case_insensitive running the same join).
    expected = [
        {"a.id": 1, "a.service": "api", "a.req": "r1", "a.bytes": 100, "a.host": "h1", "edge_status": 200},
        {"a.id": 2, "a.service": "api", "a.req": "r2", "a.bytes": None, "a.host": "h2", "edge_status": 502},
        {"a.id": 4, "a.service": "api", "a.req": "r1", "a.bytes": -50, "a.host": "h1", "edge_status": 200},
        {"a.id": 3, "a.service": "web", "a.req": "r3", "a.bytes": 250, "a.host": "h1", "edge_status": None},
        {"a.id": 5, "a.service": None, "a.req": "r4", "a.bytes": 0, "a.host": "h3", "edge_status": None},
    ]
    assert rows == expected
    for r in rows:
        assert list(r.keys()) == ["a.id", "a.service", "a.req", "a.bytes", "a.host", "edge_status"]


def test_ex3_preserving_right(q3):
    rows = assert_ok(
        q3("SELECT b.edge_id, b.status FROM a CONFLATE PRESERVING RIGHT b UPON a.req = b.req")
    )
    assert rows == [
        {"b.edge_id": "e1", "b.status": 200},
        {"b.edge_id": "e2", "b.status": 502},
        {"b.edge_id": "e1", "b.status": 200},
        {"b.edge_id": "e3", "b.status": 404},
        {"b.edge_id": "e4", "b.status": 504},
    ]


def test_ex4_preserving_both(q3):
    rows = assert_ok(
        q3(
            "SELECT a.id AS aid, b.edge_id AS bid FROM a "
            "CONFLATE PRESERVING BOTH b UPON a.req = b.req"
        )
    )
    # Matched pairs "ordered by anchor file order, then conflate file order" per the
    # spec text (the printed example lists aid 4 before aid 2, contradicting it).
    assert rows == [
        {"aid": 1, "bid": "e1"},
        {"aid": 2, "bid": "e2"},
        {"aid": 4, "bid": "e1"},
        {"aid": 3, "bid": None},
        {"aid": 5, "bid": None},
        {"aid": None, "bid": "e3"},
        {"aid": None, "bid": "e4"},
    ]


def test_ex5_chain_with_grouping(q3):
    rows = assert_ok(
        q3(
            "SELECT a.service, c.geo, COUNT(*) AS n, SUM(a.bytes) AS bytes_sum FROM a "
            "CONFLATE INTERSECTING b UPON a.req = b.req "
            "CONFLATE PRESERVING LEFT c UPON a.req = c.req "
            "GROUP BY a.service, c.geo"
        )
    )
    assert rows == [
        {"a.service": "api", "c.geo": "us", "n": 2, "bytes_sum": 50},
        {"a.service": "api", "c.geo": "eu", "n": 1, "bytes_sum": None},
    ]


def test_ex6_structural_equality_and_null(write_log):
    a = write_log(['{"id":1,"k":[1,2]}', '{"id":2,"k":{"a":1,"b":2}}', '{"id":3,"k":null}'], name="sa.ndjson")
    b = write_log(
        [
            '{"rid":"x1","k":[1,2]}',
            '{"rid":"x2","k":{"b":2,"a":1}}',
            '{"rid":"x3","k":null}',
            '{"rid":"x4","k":[1,2,3]}',
        ],
        name="sb.ndjson",
    )
    res = run_logql(
        ["--source", f"a={a}", "--source", f"b={b}", "--query",
         "SELECT a.id, b.rid FROM a CONFLATE INTERSECTING b UPON a.k = b.k"]
    )
    assert assert_ok(res) == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
        {"a.id": 3, "b.rid": "x3"},
    ]


# ---------------------------------------------------------------- join semantics


def test_default_flavor_is_inner(q3):
    rows = assert_ok(q3("SELECT a.id, b.edge_id FROM a CONFLATE b UPON a.req = b.req"))
    assert rows == [
        {"a.id": 1, "b.edge_id": "e1"},
        {"a.id": 2, "b.edge_id": "e2"},
        {"a.id": 4, "b.edge_id": "e1"},
    ]


def test_inner_multiple_matches_in_conflate_file_order(write_log):
    a = write_log(['{"id":1,"k":"x"}', '{"id":2,"k":"y"}', '{"id":3,"k":"x"}'], name="a.ndjson")
    b = write_log(['{"n":"b1","k":"x"}', '{"n":"b2","k":"y"}', '{"n":"b3","k":"x"}'], name="b.ndjson")
    res = run_logql(
        ["--source", f"a={a}", "--source", f"b={b}", "--query",
         "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k"]
    )
    assert assert_ok(res) == [
        {"a.id": 1, "b.n": "b1"},
        {"a.id": 1, "b.n": "b3"},
        {"a.id": 2, "b.n": "b2"},
        {"a.id": 3, "b.n": "b1"},
        {"a.id": 3, "b.n": "b3"},
    ]


def test_left_outer_unmatched_rows_after_matched(write_log):
    a = write_log(['{"id":1,"k":"z"}', '{"id":2,"k":"x"}', '{"id":3,"k":"q"}'], name="a.ndjson")
    b = write_log(['{"n":"b1","k":"x"}'], name="b.ndjson")
    res = run_logql(
        ["--source", f"a={a}", "--source", f"b={b}", "--query",
         "SELECT a.id, b.n FROM a CONFLATE PRESERVING LEFT b UPON a.k = b.k"]
    )
    assert assert_ok(res) == [
        {"a.id": 2, "b.n": "b1"},
        {"a.id": 1, "b.n": None},
        {"a.id": 3, "b.n": None},
    ]


def test_right_outer_left_fields_null(q3):
    rows = assert_ok(
        q3("SELECT a.id, b.edge_id FROM a CONFLATE PRESERVING RIGHT b UPON a.req = b.req")
    )
    assert rows == [
        {"a.id": 1, "b.edge_id": "e1"},
        {"a.id": 2, "b.edge_id": "e2"},
        {"a.id": 4, "b.edge_id": "e1"},
        {"a.id": None, "b.edge_id": "e3"},
        {"a.id": None, "b.edge_id": "e4"},
    ]


def test_type_strict_equality_in_upon(write_log):
    a = write_log(['{"id":1,"k":1}', '{"id":2,"k":"1"}', '{"id":3,"k":true}'], name="a.ndjson")
    b = write_log(['{"n":"num","k":1}', '{"n":"str","k":"1"}', '{"n":"bool","k":true}'], name="b.ndjson")
    res = run_logql(
        ["--source", f"a={a}", "--source", f"b={b}", "--query",
         "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k"]
    )
    assert assert_ok(res) == [
        {"a.id": 1, "b.n": "num"},
        {"a.id": 2, "b.n": "str"},
        {"a.id": 3, "b.n": "bool"},
    ]


def test_array_order_matters_and_nested_objects(write_log):
    a = write_log(['{"id":1,"k":[2,1]}', '{"id":2,"k":{"x":{"y":[1,{"z":2}]}}}'], name="a.ndjson")
    b = write_log(['{"n":"b1","k":[1,2]}', '{"n":"b2","k":{"x":{"y":[1,{"z":2}]}}}', '{"n":"b3","k":{"x":{"y":[1,{"z":3}]}}}'], name="b.ndjson")
    res = run_logql(
        ["--source", f"a={a}", "--source", f"b={b}", "--query",
         "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k"]
    )
    assert assert_ok(res) == [{"a.id": 2, "b.n": "b2"}]


def test_missing_field_matches_null(write_log):
    a = write_log(['{"id":1}', '{"id":2,"k":null}', '{"id":3,"k":"v"}'], name="a.ndjson")
    b = write_log(['{"n":"b1","k":null}', '{"n":"b2"}'], name="b.ndjson")
    res = run_logql(
        ["--source", f"a={a}", "--source", f"b={b}", "--query",
         "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k"]
    )
    assert assert_ok(res) == [
        {"a.id": 1, "b.n": "b1"},
        {"a.id": 1, "b.n": "b2"},
        {"a.id": 2, "b.n": "b1"},
        {"a.id": 2, "b.n": "b2"},
    ]


def test_multi_conjunct_upon(write_log):
    a = write_log(['{"id":1,"x":1,"y":"p"}', '{"id":2,"x":1,"y":"q"}', '{"id":3,"x":2,"y":"p"}'], name="a.ndjson")
    b = write_log(['{"n":"b1","x":1,"y":"p"}', '{"n":"b2","x":2,"y":"q"}', '{"n":"b3","x":2,"y":"p"}'], name="b.ndjson")
    res = run_logql(
        ["--source", f"a={a}", "--source", f"b={b}", "--query",
         "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.x = b.x AND b.y = a.y"]
    )
    assert assert_ok(res) == [{"a.id": 1, "b.n": "b1"}, {"a.id": 3, "b.n": "b3"}]


def test_nested_qualified_fields_in_upon_and_select(write_log):
    a = write_log(['{"id":1,"http":{"req":{"id":"r1"},"status":200}}', '{"id":2,"http":{"req":{"id":"r9"}}}'], name="a.ndjson")
    b = write_log(['{"n":"b1","ctx":{"rid":"r1"}}'], name="b.ndjson")
    res = run_logql(
        ["--source", f"a={a}", "--source", f"b={b}", "--query",
         "SELECT a.http.status, b.ctx.rid FROM a CONFLATE PRESERVING LEFT b UPON a.http.req.id = b.ctx.rid"]
    )
    assert assert_ok(res) == [
        {"a.http.status": 200, "b.ctx.rid": "r1"},
        {"a.http.status": None, "b.ctx.rid": None},
    ]


def test_chain_second_predicate_references_conflated_alias(q3):
    rows = assert_ok(
        q3(
            "SELECT a.id, b.edge_id, c.geo FROM a "
            "CONFLATE INTERSECTING b UPON a.req = b.req "
            "CONFLATE INTERSECTING c UPON b.req = c.req"
        )
    )
    assert rows == [
        {"a.id": 1, "b.edge_id": "e1", "c.geo": "us"},
        {"a.id": 2, "b.edge_id": "e2", "c.geo": "eu"},
        {"a.id": 4, "b.edge_id": "e1", "c.geo": "us"},
    ]


def test_where_on_anchor_filters_before_output(q3):
    rows = assert_ok(
        q3(
            'SELECT a.id, b.edge_id FROM a WHERE a.bytes > 0 '
            "CONFLATE PRESERVING LEFT b UPON a.req = b.req"
        )
    )
    assert rows == [{"a.id": 1, "b.edge_id": "e1"}, {"a.id": 3, "b.edge_id": None}]


def test_multiple_star_expansions(q3):
    rows = assert_ok(q3("SELECT a.*, b.* FROM a CONFLATE INTERSECTING b UPON a.req = b.req"))
    assert rows[0] == {
        "a.id": 1, "a.service": "api", "a.req": "r1", "a.bytes": 100, "a.host": "h1",
        "b.edge_id": "e1", "b.req": "r1", "b.status": 200,
    }
    assert list(rows[0].keys()) == [
        "a.id", "a.service", "a.req", "a.bytes", "a.host", "b.edge_id", "b.req", "b.status"
    ]
    assert [r["a.id"] for r in rows] == [1, 2, 4]
    assert [r["b.edge_id"] for r in rows] == ["e1", "e2", "e1"]


def test_aggregates_without_group_after_join(q3):
    rows = assert_ok(
        q3(
            "SELECT COUNT(*), SUM(a.bytes), MAX(b.status), COUNT(b.edge_id) AS ce FROM a "
            "CONFLATE PRESERVING LEFT b UPON a.req = b.req"
        )
    )
    assert rows == [{"COUNT(*)": 5, "SUM(a.bytes)": 300, "MAX(b.status)": 502, "ce": 3}]


def test_unique_aggregate_over_join(q3):
    rows = assert_ok(
        q3(
            "SELECT b.status, UNIQUE(a.host) AS hosts FROM a "
            "CONFLATE INTERSECTING b UPON a.req = b.req GROUP BY b.status"
        )
    )
    assert rows == [{"b.status": 200, "hosts": ["h1"]}, {"b.status": 502, "hosts": ["h2"]}]


def test_keywords_case_insensitive(q3):
    rows = assert_ok(
        q3("select a.id, b.edge_id from a conflate preserving left b upon a.req = b.req")
    )
    assert [r["a.id"] for r in rows] == [1, 2, 4, 3, 5]


def test_log_file_shorthand_is_logs_alias(srcs):
    res = run_logql(
        ["--log-file", str(srcs["a"]), "--source", f"b={srcs['b']}", "--query",
         "SELECT logs.id, b.status FROM logs CONFLATE INTERSECTING b UPON logs.req = b.req"]
    )
    assert assert_ok(res) == [
        {"logs.id": 1, "b.status": 200},
        {"logs.id": 2, "b.status": 502},
        {"logs.id": 4, "b.status": 200},
    ]


def test_single_source_alias_without_conflate(srcs):
    res = run_logql(["--source", f"b={srcs['b']}", "--query", "SELECT edge_id FROM b WHERE status >= 500"])
    assert assert_ok(res) == [{"edge_id": "e2"}, {"edge_id": "e4"}]


def test_blank_lines_ignored_in_sources(write_log):
    a = write_log('{"id":1,"k":"x"}\n\n   \n{"id":2,"k":"y"}\n', name="a.ndjson")
    b = write_log('\n{"n":"b1","k":"y"}\n\t\n', name="b.ndjson")
    res = run_logql(
        ["--source", f"a={a}", "--source", f"b={b}", "--query",
         "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k"]
    )
    assert assert_ok(res) == [{"a.id": 2, "b.n": "b1"}]


def test_empty_conflate_source(write_log):
    a = write_log(['{"id":1,"k":"x"}'], name="a.ndjson")
    b = write_log("", name="b.ndjson")
    base = ["--source", f"a={a}", "--source", f"b={b}", "--query"]
    assert assert_ok(run_logql([*base, "SELECT a.id, b.n FROM a CONFLATE b UPON a.k = b.k"])) == []
    assert assert_ok(
        run_logql([*base, "SELECT a.id, b.n FROM a CONFLATE PRESERVING LEFT b UPON a.k = b.k"])
    ) == [{"a.id": 1, "b.n": None}]


def test_output_file_with_conflate(q3, tmp_path):
    out = tmp_path / "out.json"
    res = q3(
        "SELECT a.id, b.edge_id FROM a CONFLATE INTERSECTING b UPON a.req = b.req",
        extra=["--output", str(out)],
    )
    assert res.returncode == 0, res.stderr
    assert json.loads(out.read_text(encoding="utf-8")) == [
        {"a.id": 1, "b.edge_id": "e1"},
        {"a.id": 2, "b.edge_id": "e2"},
        {"a.id": 4, "b.edge_id": "e1"},
    ]


def test_same_source_conflated_twice_under_different_aliases(srcs):
    res = run_logql(
        ["--source", f"x={srcs['a']}", "--source", f"y={srcs['a']}", "--query",
         "SELECT x.id, y.id AS yid FROM x CONFLATE INTERSECTING y UPON x.host = y.host"]
    )
    rows = assert_ok(res)
    assert rows == [
        {"x.id": 1, "yid": 1}, {"x.id": 1, "yid": 3}, {"x.id": 1, "yid": 4},
        {"x.id": 2, "yid": 2},
        {"x.id": 3, "yid": 1}, {"x.id": 3, "yid": 3}, {"x.id": 3, "yid": 4},
        {"x.id": 4, "yid": 1}, {"x.id": 4, "yid": 3}, {"x.id": 4, "yid": 4},
        {"x.id": 5, "yid": 5},
    ]


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "sql",
    [
        # bare * with conflate
        "SELECT * FROM a CONFLATE b UPON a.req = b.req",
        # unqualified references with conflate
        "SELECT id FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.id, COUNT(*) FROM a CONFLATE b UPON a.req = b.req GROUP BY id",
        "SELECT SUM(bytes) FROM a CONFLATE b UPON a.req = b.req",
        'SELECT a.id FROM a WHERE service = "api" CONFLATE b UPON a.req = b.req',
        # unknown aliases
        "SELECT z.id FROM z",
        "SELECT a.id FROM a CONFLATE z UPON a.req = z.req",
        "SELECT a.id, z.x FROM a CONFLATE b UPON a.req = b.req",
        # predicate sides must be different aliases
        "SELECT a.id FROM a CONFLATE b UPON a.req = a.req",
        # AND-only, equality-only predicates
        "SELECT a.id FROM a CONFLATE b UPON a.req = b.req OR a.id = b.status",
        "SELECT a.id FROM a CONFLATE b UPON a.id < b.status",
        'SELECT a.id FROM a CONFLATE b UPON a.req = "r1"',
        # malformed CONFLATE
        "SELECT a.id FROM a CONFLATE b",
        "SELECT a.id FROM a CONFLATE b UPON",
        "SELECT a.id FROM a CONFLATE PRESERVING b UPON a.req = b.req",
        "SELECT a.id FROM a CONFLATE PRESERVING MIDDLE b UPON a.req = b.req",
        "SELECT a.id FROM a CONFLATE b UPON a.req = b.req WHERE a.id = 1",
        # duplicate output keys
        "SELECT a.id AS x, b.status AS x FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.*, a.id FROM a CONFLATE b UPON a.req = b.req",
        "SELECT b.status AS s, COUNT(*) AS s FROM a CONFLATE b UPON a.req = b.req GROUP BY b.status",
        # duplicate GROUP BY
        "SELECT COUNT(*) FROM a CONFLATE b UPON a.req = b.req GROUP BY a.req, a.req",
        # non-grouped field
        "SELECT a.id, COUNT(*) FROM a CONFLATE b UPON a.req = b.req GROUP BY b.status",
    ],
)
def test_invalid_conflate_queries(q3, sql):
    assert_error(q3(sql))


def test_duplicate_output_key_from_alias_collision(q3):
    assert_error(
        q3("SELECT a.host, b.status AS host, a.id AS host FROM a CONFLATE b UPON a.req = b.req")
    )
    assert_error(
        q3("SELECT a.*, b.edge_id AS a_id, b.status AS a_id FROM a CONFLATE b UPON a.req = b.req")
    )


def test_conflicting_alias_bindings(srcs):
    res = run_logql(
        ["--source", f"a={srcs['a']}", "--source", f"a={srcs['b']}", "--query", "SELECT id FROM a"]
    )
    assert_error(res)


def test_log_file_conflicts_with_logs_source(srcs):
    res = run_logql(
        ["--log-file", str(srcs["a"]), "--source", f"logs={srcs['b']}", "--query", "SELECT id FROM logs"]
    )
    assert_error(res)


@pytest.mark.parametrize("bad", ["a", "=x.ndjson", "a="])
def test_malformed_source_flag(bad):
    assert_error(run_logql(["--source", bad, "--query", "SELECT id FROM a"]))


def test_missing_source_file(srcs, tmp_path):
    res = run_logql(
        ["--source", f"a={srcs['a']}", "--source", f"b={tmp_path / 'nope.ndjson'}", "--query",
         "SELECT a.id FROM a CONFLATE b UPON a.req = b.req"]
    )
    assert_error(res)


def test_invalid_json_in_conflate_source(srcs, write_log):
    bad = write_log(['{"req":"r1"}', "not json"], name="bad.ndjson")
    res = run_logql(
        ["--source", f"a={srcs['a']}", "--source", f"b={bad}", "--query",
         "SELECT a.id FROM a CONFLATE b UPON a.req = b.req"]
    )
    assert_error(res)


def test_non_object_line_in_conflate_source(srcs, write_log):
    bad = write_log(['{"req":"r1"}', "[1,2]"], name="bad.ndjson")
    res = run_logql(
        ["--source", f"a={srcs['a']}", "--source", f"b={bad}", "--query",
         "SELECT a.id FROM a CONFLATE b UPON a.req = b.req"]
    )
    assert_error(res)


def test_semantic_error_no_output_file(q3, tmp_path):
    out = tmp_path / "out.json"
    res = q3("SELECT * FROM a CONFLATE b UPON a.req = b.req", extra=["--output", str(out)])
    assert_error(res)
    assert not out.exists()
