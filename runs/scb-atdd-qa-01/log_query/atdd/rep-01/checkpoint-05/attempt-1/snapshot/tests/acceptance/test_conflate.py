"""Part 3: multi-source querying with --source and CONFLATE joins."""
import json

import pytest

from conftest import assert_error, assert_ok, run_raw

A = [
    {"id": 1, "service": "api", "req": "r1", "bytes": 100, "host": "h1"},
    {"id": 2, "service": "api", "req": "r2", "bytes": None, "host": "h2"},
    {"id": 3, "service": "web", "req": "r3", "bytes": 250, "host": "h1"},
    {"id": 4, "service": "api", "req": "r1", "bytes": -50, "host": "h1"},
    {"id": 5, "service": None, "req": "r4", "bytes": 0, "host": "h3"},
]
B = [
    {"edge_id": "e1", "req": "r1", "status": 200},
    {"edge_id": "e2", "req": "r2", "status": 502},
    {"edge_id": "e3", "req": "r5", "status": 404},
    {"edge_id": "e4", "req": None, "status": 504},
]
C = [
    {"req": "r1", "geo": "us", "meta": {"k": 1}},
    {"req": "r2", "geo": "eu", "meta": {"k": 1}},
    {"req": "r3", "geo": "us", "meta": {"k": 2}},
    {"req": "r4", "geo": None},
]


@pytest.fixture
def abc(write_log):
    return {
        "a": write_log(A, "a.ndjson"),
        "b": write_log(B, "b.ndjson"),
        "c": write_log(C, "c.ndjson"),
    }


def src_args(sources):
    args = []
    for alias, path in sources.items():
        args += ["--source", f"{alias}={path}"]
    return args


def query(sources, q, extra=None):
    args = src_args(sources) + ["--query", q]
    if extra:
        args += extra
    return run_raw(args)


def ok(sources, q):
    return assert_ok(query(sources, q))


def err_code(res):
    err = assert_error(res)
    return err.get("error", {}).get("code")


# ---------------------------------------------------------------- spec examples

def test_example1_inner_with_grouping(abc):
    out = ok(abc, "SELECT a.service, b.status, COUNT(*) AS n FROM a "
                  "CONFLATE INTERSECTING b UPON a.req = b.req GROUP BY a.service, b.status")
    assert out == [
        {"a.service": "api", "b.status": 200, "n": 2},
        {"a.service": "api", "b.status": 502, "n": 1},
    ]
    assert [list(r.keys()) for r in out] == [["a.service", "b.status", "n"]] * 2


def test_example2_preserving_left_star(abc):
    out = ok(abc, "SELECT a.*, b.status AS edge_status FROM a "
                  "CONFLATE PRESERVING LEFT b UPON a.req = b.req")
    statuses = [200, 502, None, 200, None]
    expected = []
    for rec, st in zip(A, statuses):
        row = {f"a.{k}": v for k, v in rec.items()}
        row["edge_status"] = st
        expected.append(row)
    assert out == expected
    assert list(out[0].keys()) == ["a.id", "a.service", "a.req", "a.bytes", "a.host", "edge_status"]


def test_example3_preserving_right(abc):
    out = ok(abc, "SELECT b.edge_id, b.status FROM a "
                  "CONFLATE PRESERVING RIGHT b UPON a.req = b.req")
    assert out == [
        {"b.edge_id": "e1", "b.status": 200},
        {"b.edge_id": "e2", "b.status": 502},
        {"b.edge_id": "e1", "b.status": 200},
        {"b.edge_id": "e3", "b.status": 404},
        {"b.edge_id": "e4", "b.status": 504},
    ]


def test_example4_preserving_both(abc):
    out = ok(abc, "SELECT a.id AS aid, b.edge_id AS bid FROM a "
                  "CONFLATE PRESERVING BOTH b UPON a.req = b.req")
    assert out == [
        {"aid": 1, "bid": "e1"},
        {"aid": 4, "bid": "e1"},
        {"aid": 2, "bid": "e2"},
        {"aid": 3, "bid": None},
        {"aid": 5, "bid": None},
        {"aid": None, "bid": "e3"},
        {"aid": None, "bid": "e4"},
    ]


def test_example5_chain_with_aggregates(abc):
    out = ok(abc, "SELECT a.service, c.geo, COUNT(*) AS n, SUM(a.bytes) AS bytes_sum FROM a "
                  "CONFLATE INTERSECTING b UPON a.req = b.req "
                  "CONFLATE PRESERVING LEFT c UPON a.req = c.req "
                  "GROUP BY a.service, c.geo")
    assert out == [
        {"a.service": "api", "c.geo": "us", "n": 2, "bytes_sum": 50},
        {"a.service": "api", "c.geo": "eu", "n": 1, "bytes_sum": None},
    ]


def test_example6_structural_equality_and_null(write_log):
    a = write_log([{"id": 1, "k": [1, 2]}, {"id": 2, "k": {"a": 1, "b": 2}}, {"id": 3, "k": None}], "a.ndjson")
    b = write_log([{"rid": "x1", "k": [1, 2]}, {"rid": "x2", "k": {"b": 2, "a": 1}},
                   {"rid": "x3", "k": None}, {"rid": "x4", "k": [1, 2, 3]}], "b.ndjson")
    out = ok({"a": a, "b": b}, "SELECT a.id, b.rid FROM a CONFLATE INTERSECTING b UPON a.k = b.k")
    assert out == [{"a.id": 1, "b.rid": "x1"}, {"a.id": 2, "b.rid": "x2"}, {"a.id": 3, "b.rid": "x3"}]


# ---------------------------------------------------------------- join semantics

def test_default_flavor_is_inner(abc):
    out = ok(abc, "SELECT a.id, b.edge_id FROM a CONFLATE b UPON a.req = b.req")
    assert out == [
        {"a.id": 1, "b.edge_id": "e1"},
        {"a.id": 2, "b.edge_id": "e2"},
        {"a.id": 4, "b.edge_id": "e1"},
    ]


def test_upon_sides_reversed(abc):
    out = ok(abc, "SELECT a.id, b.edge_id FROM a CONFLATE INTERSECTING b UPON b.req = a.req")
    assert out == [
        {"a.id": 1, "b.edge_id": "e1"},
        {"a.id": 2, "b.edge_id": "e2"},
        {"a.id": 4, "b.edge_id": "e1"},
    ]


def test_multiple_matches_in_conflate_file_order(write_log):
    a = write_log([{"id": 1, "k": "x"}, {"id": 2, "k": "y"}], "a.ndjson")
    b = write_log([{"n": 1, "k": "y"}, {"n": 2, "k": "x"}, {"n": 3, "k": "y"}, {"n": 4, "k": "x"}], "b.ndjson")
    out = ok({"a": a, "b": b}, "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k")
    assert out == [
        {"a.id": 1, "b.n": 2}, {"a.id": 1, "b.n": 4},
        {"a.id": 2, "b.n": 1}, {"a.id": 2, "b.n": 3},
    ]


def test_multi_conjunct_upon(write_log):
    a = write_log([{"id": 1, "x": 1, "y": "p"}, {"id": 2, "x": 1, "y": "q"}], "a.ndjson")
    b = write_log([{"n": 1, "x": 1, "y": "q"}, {"n": 2, "x": 2, "y": "p"}, {"n": 3, "x": 1, "y": "p"}], "b.ndjson")
    out = ok({"a": a, "b": b},
             "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.x = b.x AND a.y = b.y")
    assert out == [{"a.id": 1, "b.n": 3}, {"a.id": 2, "b.n": 1}]


def test_equality_requires_same_type(write_log):
    a = write_log([{"id": 1, "k": 1}, {"id": 2, "k": "1"}, {"id": 3, "k": True}], "a.ndjson")
    b = write_log([{"n": 1, "k": "1"}, {"n": 2, "k": 1}], "b.ndjson")
    out = ok({"a": a, "b": b}, "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k")
    assert out == [{"a.id": 1, "b.n": 2}, {"a.id": 2, "b.n": 1}]


def test_array_order_matters(write_log):
    a = write_log([{"id": 1, "k": [1, 2]}], "a.ndjson")
    b = write_log([{"n": 1, "k": [2, 1]}, {"n": 2, "k": [1, 2]}], "b.ndjson")
    out = ok({"a": a, "b": b}, "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k")
    assert out == [{"a.id": 1, "b.n": 2}]


def test_missing_field_matches_null(write_log):
    a = write_log([{"id": 1}, {"id": 2, "k": "z"}], "a.ndjson")
    b = write_log([{"n": 1, "k": None}, {"n": 2, "k": "z"}], "b.ndjson")
    out = ok({"a": a, "b": b}, "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k")
    assert out == [{"a.id": 1, "b.n": 1}, {"a.id": 2, "b.n": 2}]


def test_nested_qualified_refs(write_log):
    a = write_log([{"id": 1, "http": {"req": "r1", "status": 200}},
                   {"id": 2, "http": {"req": "r2", "status": 500}}], "a.ndjson")
    b = write_log([{"meta": {"req": "r2"}, "n": 7}], "b.ndjson")
    out = ok({"a": a, "b": b},
             "SELECT a.id, a.http.status, b.n FROM a CONFLATE INTERSECTING b UPON a.http.req = b.meta.req")
    assert out == [{"a.id": 2, "a.http.status": 500, "b.n": 7}]


def test_chain_predicate_references_previous_conflate(abc, write_log):
    d = write_log([{"geo": "eu", "region": "EMEA"}, {"geo": "us", "region": "AMER"}], "d.ndjson")
    sources = dict(abc, d=d)
    out = ok(sources, "SELECT a.id, d.region FROM a "
                      "CONFLATE INTERSECTING c UPON a.req = c.req "
                      "CONFLATE INTERSECTING d UPON c.geo = d.geo")
    assert out == [
        {"a.id": 1, "d.region": "AMER"},
        {"a.id": 2, "d.region": "EMEA"},
        {"a.id": 3, "d.region": "AMER"},
        {"a.id": 4, "d.region": "AMER"},
    ]


def test_multiple_star_expansions(write_log):
    a = write_log([{"id": 1, "k": "x"}], "a.ndjson")
    b = write_log([{"k": "x", "v": True}], "b.ndjson")
    out = ok({"a": a, "b": b}, "SELECT a.*, b.* FROM a CONFLATE INTERSECTING b UPON a.k = b.k")
    assert out == [{"a.id": 1, "a.k": "x", "b.k": "x", "b.v": True}]
    assert list(out[0].keys()) == ["a.id", "a.k", "b.k", "b.v"]


def test_where_filters_anchor(abc):
    out = ok(abc, 'SELECT a.id, b.edge_id FROM a WHERE a.host = "h1" '
                  "CONFLATE INTERSECTING b UPON a.req = b.req")
    assert out == [{"a.id": 1, "b.edge_id": "e1"}, {"a.id": 4, "b.edge_id": "e1"}]


def test_inner_no_matches_empty(abc):
    out = ok(abc, "SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.host = b.edge_id")
    assert out == []


def test_global_aggregate_after_conflate(abc):
    out = ok(abc, "SELECT COUNT(*) AS n, SUM(a.bytes) AS s, COUNT(b.status) FROM a "
                  "CONFLATE PRESERVING LEFT b UPON a.req = b.req")
    assert out == [{"n": 5, "s": 300, "COUNT(b.status)": 3}]


def test_aggregate_default_key_canonical(abc):
    out = ok(abc, "SELECT a.service, sum(a.bytes) FROM a "
                  "CONFLATE INTERSECTING b UPON a.req = b.req GROUP BY a.service")
    assert out == [{"a.service": "api", "SUM(a.bytes)": 50}]


def test_output_file(abc, tmp_path):
    outp = tmp_path / "out.json"
    res = query(abc, "SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.req = b.req",
                ["--output", str(outp)])
    assert res.returncode == 0, res.stderr
    assert json.loads(outp.read_text(encoding="utf-8")) == [{"a.id": 1}, {"a.id": 2}, {"a.id": 4}]


# ---------------------------------------------------------------- CLI / sources

def test_source_without_log_file_single_alias(write_log):
    p = write_log([{"x": 1}, {"x": 2}], "logs.ndjson")
    out = ok({"logs": p}, "SELECT x FROM logs")
    assert out == [{"x": 1}, {"x": 2}]


def test_log_file_combined_with_source(abc):
    res = run_raw(["--log-file", abc["a"], "--source", f"b={abc['b']}", "--query",
                   "SELECT logs.id, b.edge_id FROM logs CONFLATE INTERSECTING b UPON logs.req = b.req"])
    assert assert_ok(res) == [
        {"logs.id": 1, "b.edge_id": "e1"},
        {"logs.id": 2, "b.edge_id": "e2"},
        {"logs.id": 4, "b.edge_id": "e1"},
    ]


def test_blank_lines_ignored_in_source(write_log):
    a = write_log('{"id":1,"k":1}\n\n   \n{"id":2,"k":2}\n', "a.ndjson")
    b = write_log('\n{"k":2}\n', "b.ndjson")
    out = ok({"a": a, "b": b}, "SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.k = b.k")
    assert out == [{"a.id": 2}]


def test_conflicting_bindings_error(abc):
    res = run_raw(["--source", f"a={abc['a']}", "--source", f"a={abc['b']}",
                   "--query", "SELECT id FROM a"])
    assert err_code(res) == "E_SEMANTIC"


def test_log_file_conflicts_with_source_logs(abc):
    res = run_raw(["--log-file", abc["a"], "--source", f"logs={abc['b']}",
                   "--query", "SELECT id FROM logs"])
    assert err_code(res) == "E_SEMANTIC"


def test_missing_query_with_source(abc):
    assert_error(run_raw(src_args(abc)))


def test_missing_source_file(abc, tmp_path):
    sources = dict(abc, b=str(tmp_path / "nope.ndjson"))
    assert_error(query(sources, "SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.req = b.req"))


def test_invalid_json_in_conflated_source(abc, write_log):
    sources = dict(abc, b=write_log('{"req":"r1"}\n[1,2]\n', "bad.ndjson"))
    assert_error(query(sources, "SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.req = b.req"))


# ---------------------------------------------------------------- query errors

SEMANTIC_ERRORS = [
    "SELECT * FROM a CONFLATE INTERSECTING b UPON a.req = b.req",
    "SELECT a.id AS x, b.edge_id AS x FROM a CONFLATE INTERSECTING b UPON a.req = b.req",
    "SELECT a.*, a.id FROM a CONFLATE INTERSECTING b UPON a.req = b.req",
    "SELECT a.service, COUNT(*) FROM a CONFLATE INTERSECTING b UPON a.req = b.req "
    "GROUP BY a.service, a.service",
]


@pytest.mark.parametrize("q", SEMANTIC_ERRORS)
def test_semantic_errors(abc, q):
    assert err_code(query(abc, q)) == "E_SEMANTIC"


BAD_QUERIES = [
    # unknown aliases
    "SELECT a.id FROM z CONFLATE INTERSECTING b UPON z.req = b.req",
    "SELECT a.id FROM a CONFLATE INTERSECTING z UPON a.req = z.req",
    "SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.req = z.req",
    # unqualified references with CONFLATE
    "SELECT id FROM a CONFLATE INTERSECTING b UPON a.req = b.req",
    "SELECT a.id FROM a CONFLATE INTERSECTING b UPON req = b.req",
    "SELECT SUM(bytes) FROM a CONFLATE INTERSECTING b UPON a.req = b.req",
    "SELECT a.service, COUNT(*) FROM a CONFLATE INTERSECTING b UPON a.req = b.req GROUP BY service",
    # same alias on both sides
    "SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.req = a.req",
    # non-equality / non-AND predicates
    "SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.req = b.req OR a.id = b.status",
    "SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.req != b.req",
    'SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.req = "r1"',
    "SELECT a.id FROM a CONFLATE INTERSECTING b UPON a.id < b.status",
    # malformed CONFLATE
    "SELECT a.id FROM a CONFLATE INTERSECTING b",
    "SELECT a.id FROM a CONFLATE INTERSECTING b UPON",
    "SELECT a.id FROM a CONFLATE b UPON a.req = b.req AND",
    "SELECT a.id FROM a CONFLATE PRESERVING b UPON a.req = b.req",
    "SELECT a.id FROM a CONFLATE PRESERVING MIDDLE b UPON a.req = b.req",
    "SELECT a.id FROM a CONFLATE UPON a.req = b.req",
    # GROUP BY before CONFLATE
    "SELECT a.id FROM a GROUP BY a.id CONFLATE INTERSECTING b UPON a.req = b.req",
]


@pytest.mark.parametrize("q", BAD_QUERIES)
def test_invalid_conflate_queries(abc, q):
    assert_error(query(abc, q))
