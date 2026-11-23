"""Part 3: multi-source querying with --source and CONFLATE joins."""
import json
from pathlib import Path

import pytest

from conftest import assert_error, assert_ok, run_logql

DATA = Path(__file__).resolve().parent / "conflate"
A = DATA / "a.ndjson"
B = DATA / "b.ndjson"
C = DATA / "c.ndjson"
SA = DATA / "sa.ndjson"
SB = DATA / "sb.ndjson"

ABC = ["--source", f"a={A}", "--source", f"b={B}", "--source", f"c={C}"]


def q(sql, sources=None):
    return run_logql(*(ABC if sources is None else sources), "--query", sql)


def lr(l, r):
    return ["--source", f"l={l}", "--source", f"r={r}"]


def write(tmp_path, name, rows):
    p = tmp_path / name
    p.write_text(
        "\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )
    return p


def assert_semantic(res):
    assert_error(res)
    assert "E_SEMANTIC" in res.stderr, res.stderr


# ---------------------------------------------------------------- spec examples


def test_example1_inner_with_grouping():
    data = assert_ok(q(
        "SELECT a.service, b.status, COUNT(*) AS n "
        "FROM a "
        "CONFLATE INTERSECTING b UPON a.req = b.req "
        "GROUP BY a.service, b.status"
    ))
    assert data == [
        {"a.service": "api", "b.status": 200, "n": 2},
        {"a.service": "api", "b.status": 502, "n": 1},
    ]


def test_example2_preserving_left_with_star():
    res = q(
        "SELECT a.*, b.status AS edge_status "
        "FROM a "
        "CONFLATE PRESERVING LEFT b UPON a.req = b.req"
    )
    data = assert_ok(res)
    assert data == [
        {"a.id": 1, "a.service": "api", "a.req": "r1", "a.bytes": 100, "a.host": "h1", "edge_status": 200},
        {"a.id": 2, "a.service": "api", "a.req": "r2", "a.bytes": None, "a.host": "h2", "edge_status": 502},
        {"a.id": 3, "a.service": "web", "a.req": "r3", "a.bytes": 250, "a.host": "h1", "edge_status": None},
        {"a.id": 4, "a.service": "api", "a.req": "r1", "a.bytes": -50, "a.host": "h1", "edge_status": 200},
        {"a.id": 5, "a.service": None, "a.req": "r4", "a.bytes": 0, "a.host": "h3", "edge_status": None},
    ]
    # alias.* keys follow source key order
    first = json.loads(res.stdout, object_pairs_hook=lambda kv: [k for k, _ in kv])[0]
    assert first == ["a.id", "a.service", "a.req", "a.bytes", "a.host", "edge_status"]


def test_example3_preserving_right():
    data = assert_ok(q(
        "SELECT b.edge_id, b.status FROM a CONFLATE PRESERVING RIGHT b UPON a.req = b.req"
    ))
    assert data == [
        {"b.edge_id": "e1", "b.status": 200},
        {"b.edge_id": "e2", "b.status": 502},
        {"b.edge_id": "e1", "b.status": 200},
        {"b.edge_id": "e3", "b.status": 404},
        {"b.edge_id": "e4", "b.status": 504},
    ]


def test_example4_preserving_both():
    data = assert_ok(q(
        "SELECT a.id AS aid, b.edge_id AS bid FROM a CONFLATE PRESERVING BOTH b UPON a.req = b.req"
    ))
    assert data == [
        {"aid": 1, "bid": "e1"},
        {"aid": 4, "bid": "e1"},
        {"aid": 2, "bid": "e2"},
        {"aid": 3, "bid": None},
        {"aid": 5, "bid": None},
        {"aid": None, "bid": "e3"},
        {"aid": None, "bid": "e4"},
    ]


def test_example5_chain_with_group_by():
    data = assert_ok(q(
        "SELECT a.service, c.geo, COUNT(*) AS n, SUM(a.bytes) AS bytes_sum "
        "FROM a "
        "CONFLATE INTERSECTING b UPON a.req = b.req "
        "CONFLATE PRESERVING LEFT c UPON a.req = c.req "
        "GROUP BY a.service, c.geo"
    ))
    assert data == [
        {"a.service": "api", "c.geo": "us", "n": 2, "bytes_sum": 50},
        {"a.service": "api", "c.geo": "eu", "n": 1, "bytes_sum": None},
    ]


def test_example6_structural_equality_and_null():
    data = assert_ok(q(
        "SELECT a.id, b.rid FROM a CONFLATE INTERSECTING b UPON a.k = b.k",
        sources=["--source", f"a={SA}", "--source", f"b={SB}"],
    ))
    assert data == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
        {"a.id": 3, "b.rid": "x3"},
    ]


# ---------------------------------------------------------------- join semantics


def test_default_flavor_is_intersecting():
    data = assert_ok(q("SELECT a.id, b.edge_id FROM a CONFLATE b UPON a.req = b.req"))
    assert data == [
        {"a.id": 1, "b.edge_id": "e1"},
        {"a.id": 2, "b.edge_id": "e2"},
        {"a.id": 4, "b.edge_id": "e1"},
    ]


def test_inner_order_anchor_then_conflate_file_order(tmp_path):
    l = write(tmp_path, "l.ndjson", [{"id": 1, "k": "x"}, {"id": 2, "k": "y"}, {"id": 3, "k": "x"}])
    r = write(tmp_path, "r.ndjson", [{"rid": "p", "k": "x"}, {"rid": "q", "k": "y"}, {"rid": "s", "k": "x"}])
    data = assert_ok(q("SELECT l.id, r.rid FROM l CONFLATE r UPON l.k = r.k", sources=lr(l, r)))
    assert data == [
        {"l.id": 1, "r.rid": "p"},
        {"l.id": 1, "r.rid": "s"},
        {"l.id": 2, "r.rid": "q"},
        {"l.id": 3, "r.rid": "p"},
        {"l.id": 3, "r.rid": "s"},
    ]


def test_missing_field_matches_null_and_missing(tmp_path):
    l = write(tmp_path, "l.ndjson", [{"id": 1}, {"id": 2, "k": None}, {"id": 3, "k": 5}])
    r = write(tmp_path, "r.ndjson", [{"rid": "p", "k": None}, {"rid": "q"}])
    data = assert_ok(q("SELECT l.id, r.rid FROM l CONFLATE r UPON l.k = r.k", sources=lr(l, r)))
    assert data == [
        {"l.id": 1, "r.rid": "p"},
        {"l.id": 1, "r.rid": "q"},
        {"l.id": 2, "r.rid": "p"},
        {"l.id": 2, "r.rid": "q"},
    ]


def test_equality_requires_same_type(tmp_path):
    l = write(tmp_path, "l.ndjson", [
        {"id": 1, "k": 1}, {"id": 2, "k": "1"}, {"id": 3, "k": True}, {"id": 4, "k": [1]},
    ])
    r = write(tmp_path, "r.ndjson", [{"rid": "num", "k": 1}])
    data = assert_ok(q("SELECT l.id, r.rid FROM l CONFLATE r UPON l.k = r.k", sources=lr(l, r)))
    assert data == [{"l.id": 1, "r.rid": "num"}]


def test_structural_equality_nested_and_order_sensitive_arrays(tmp_path):
    l = write(tmp_path, "l.ndjson", [
        {"id": 1, "k": {"x": [1, {"y": 2, "z": 3}]}},
        {"id": 2, "k": [2, 1]},
        {"id": 3, "k": {"x": 1}},
    ])
    r = write(tmp_path, "r.ndjson", [
        {"rid": "a", "k": {"x": [1, {"z": 3, "y": 2}]}},
        {"rid": "b", "k": [1, 2]},
        {"rid": "c", "k": {"x": 1, "extra": 2}},
    ])
    data = assert_ok(q("SELECT l.id, r.rid FROM l CONFLATE r UPON l.k = r.k", sources=lr(l, r)))
    assert data == [{"l.id": 1, "r.rid": "a"}]


def test_multiple_conjuncts_in_upon(tmp_path):
    l = write(tmp_path, "l.ndjson", [
        {"id": 1, "x": 1, "y": "a"}, {"id": 2, "x": 1, "y": "b"}, {"id": 3, "x": 2, "y": "a"},
    ])
    r = write(tmp_path, "r.ndjson", [{"rid": "p", "x": 1, "y": "b"}, {"rid": "q", "x": 2, "y": "a"}])
    data = assert_ok(q(
        "SELECT l.id, r.rid FROM l CONFLATE r UPON l.x = r.x AND r.y = l.y", sources=lr(l, r)
    ))
    assert data == [{"l.id": 2, "r.rid": "p"}, {"l.id": 3, "r.rid": "q"}]


def test_nested_qualified_fields(tmp_path):
    l = write(tmp_path, "l.ndjson", [
        {"id": 1, "http": {"req": {"id": "r1"}}}, {"id": 2, "http": {"req": {"id": "r9"}}},
    ])
    r = write(tmp_path, "r.ndjson", [{"meta": {"rid": "r1", "geo": "us"}}])
    data = assert_ok(q(
        "SELECT l.id, l.http.req.id, r.meta.geo AS geo FROM l "
        "CONFLATE r UPON l.http.req.id = r.meta.rid",
        sources=lr(l, r),
    ))
    assert data == [{"l.id": 1, "l.http.req.id": "r1", "geo": "us"}]


def test_chain_second_upon_references_conflated_alias():
    data = assert_ok(q(
        "SELECT a.id, b.edge_id, c.geo FROM a "
        "CONFLATE b UPON a.req = b.req "
        "CONFLATE c UPON b.req = c.req"
    ))
    assert data == [
        {"a.id": 1, "b.edge_id": "e1", "c.geo": "us"},
        {"a.id": 2, "b.edge_id": "e2", "c.geo": "eu"},
        {"a.id": 4, "b.edge_id": "e1", "c.geo": "us"},
    ]


def test_left_join_keeps_anchor_order(tmp_path):
    # Spec example 2 keeps unmatched anchor rows in anchor file order,
    # interleaved with matched rows (ids 1,2,3,4,5).
    l = write(tmp_path, "l.ndjson", [{"id": 1, "k": "none"}, {"id": 2, "k": "x"}, {"id": 3, "k": "none2"}])
    r = write(tmp_path, "r.ndjson", [{"rid": "p", "k": "x"}, {"rid": "q", "k": "x"}])
    data = assert_ok(q(
        "SELECT l.id, r.rid FROM l CONFLATE PRESERVING LEFT r UPON l.k = r.k", sources=lr(l, r)
    ))
    assert data == [
        {"l.id": 1, "r.rid": None},
        {"l.id": 2, "r.rid": "p"},
        {"l.id": 2, "r.rid": "q"},
        {"l.id": 3, "r.rid": None},
    ]


def test_multiple_alias_star_expansions():
    data = assert_ok(q("SELECT a.*, b.* FROM a CONFLATE b UPON a.req = b.req"))
    assert len(data) == 3
    assert data[0] == {
        "a.id": 1, "a.service": "api", "a.req": "r1", "a.bytes": 100, "a.host": "h1",
        "b.edge_id": "e1", "b.req": "r1", "b.status": 200,
    }


def test_where_filters_anchor_with_join():
    data = assert_ok(q(
        'SELECT a.id, b.status FROM a WHERE a.host = "h1" '
        "CONFLATE INTERSECTING b UPON a.req = b.req"
    ))
    assert data == [{"a.id": 1, "b.status": 200}, {"a.id": 4, "b.status": 200}]


def test_aggregate_without_group_by_over_join():
    data = assert_ok(q(
        "SELECT COUNT(*), SUM(a.bytes), count(c.meta) FROM a "
        "CONFLATE PRESERVING LEFT c UPON a.req = c.req"
    ))
    assert data == [{"COUNT(*)": 5, "SUM(a.bytes)": 300, "COUNT(c.meta)": 4}]


def test_log_file_shorthand_binds_logs_alias():
    data = assert_ok(run_logql(
        "--log-file", A, "--source", f"b={B}", "--query",
        "SELECT logs.id, b.edge_id FROM logs CONFLATE b UPON logs.req = b.req",
    ))
    assert data == [
        {"logs.id": 1, "b.edge_id": "e1"},
        {"logs.id": 2, "b.edge_id": "e2"},
        {"logs.id": 4, "b.edge_id": "e1"},
    ]


def test_single_source_alias_without_conflate():
    data = assert_ok(q("SELECT * FROM b WHERE status >= 500", sources=["--source", f"b={B}"]))
    assert data == [
        {"edge_id": "e2", "req": "r2", "status": 502},
        {"edge_id": "e4", "req": None, "status": 504},
    ]


def test_blank_lines_ignored_in_sources(tmp_path):
    l = tmp_path / "l.ndjson"
    l.write_text('\n{"id":1,"k":1}\n   \n\n{"id":2,"k":2}\n\t\n', encoding="utf-8")
    r = tmp_path / "r.ndjson"
    r.write_text('  \n{"k":2,"v":"two"}\n\n', encoding="utf-8")
    data = assert_ok(q("SELECT l.id, r.v FROM l CONFLATE r UPON l.k = r.k", sources=lr(l, r)))
    assert data == [{"l.id": 2, "r.v": "two"}]


def test_output_file_with_sources(tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(*ABC, "--output", out, "--query",
                    "SELECT a.id FROM a CONFLATE b UPON a.req = b.req")
    assert res.returncode == 0, res.stderr
    assert json.loads(out.read_text(encoding="utf-8")) == [{"a.id": 1}, {"a.id": 2}, {"a.id": 4}]


def test_deterministic_output():
    sql = "SELECT a.id, b.edge_id FROM a CONFLATE PRESERVING BOTH b UPON a.req = b.req"
    r1, r2 = q(sql), q(sql)
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout == r2.stdout


# ---------------------------------------------------------------- errors


def test_bare_star_with_conflate_is_semantic_error():
    assert_semantic(q("SELECT * FROM a CONFLATE b UPON a.req = b.req"))


def test_duplicate_output_key_is_semantic_error():
    assert_semantic(q("SELECT a.id AS x, b.status AS x FROM a CONFLATE b UPON a.req = b.req"))


def test_duplicate_output_key_via_star_expansion_is_semantic_error():
    assert_semantic(q("SELECT a.*, a.id FROM a CONFLATE b UPON a.req = b.req"))


def test_duplicate_group_by_is_semantic_error():
    assert_semantic(q(
        "SELECT a.service, COUNT(*) FROM a CONFLATE b UPON a.req = b.req "
        "GROUP BY a.service, a.service"
    ))


def test_conflicting_source_binding_is_semantic_error():
    assert_semantic(run_logql(
        "--source", f"a={A}", "--source", f"a={B}", "--source", f"b={B}",
        "--query", "SELECT a.req FROM a CONFLATE b UPON a.req = b.req",
    ))


def test_log_file_conflicts_with_logs_source_is_semantic_error():
    assert_semantic(run_logql(
        "--log-file", A, "--source", f"logs={B}", "--query", "SELECT * FROM logs",
    ))


@pytest.mark.parametrize(
    "sql",
    [
        # unqualified references when CONFLATE present
        "SELECT id FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.id FROM a WHERE id = 1 CONFLATE b UPON a.req = b.req",
        "SELECT a.id FROM a CONFLATE b UPON req = b.req",
        "SELECT COUNT(bytes) FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.service, COUNT(*) FROM a CONFLATE b UPON a.req = b.req GROUP BY service",
        # unknown aliases
        "SELECT x.id FROM x CONFLATE b UPON x.req = b.req",
        "SELECT a.id FROM a CONFLATE zz UPON a.req = zz.req",
        "SELECT a.id, q.id FROM a CONFLATE b UPON a.req = b.req",
        # malformed UPON
        "SELECT a.id FROM a CONFLATE b UPON a.req = a.req",
        "SELECT a.id FROM a CONFLATE b UPON a.req = b.req OR a.id = b.status",
        'SELECT a.id FROM a CONFLATE b UPON a.req = "r1"',
        "SELECT a.id FROM a CONFLATE b UPON a.req != b.req",
        "SELECT a.id FROM a CONFLATE b UPON a.req",
        "SELECT a.id FROM a CONFLATE b",
        "SELECT a.id FROM a CONFLATE b UPON",
        # bad flavor / dangling keyword
        "SELECT a.id FROM a CONFLATE PRESERVING b UPON a.req = b.req",
        "SELECT a.id FROM a CONFLATE PRESERVING MIDDLE b UPON a.req = b.req",
        "SELECT a.id FROM a CONFLATE b UPON a.req = b.req CONFLATE",
    ],
)
def test_invalid_conflate_queries(sql):
    assert_error(q(sql))


def test_from_alias_not_bound_is_error():
    assert_error(q("SELECT * FROM c", sources=["--source", f"a={A}"]))


def test_malformed_source_flag_is_error():
    assert_error(run_logql("--source", str(A), "--query", "SELECT * FROM a"))


def test_missing_source_file_is_error(tmp_path):
    assert_error(run_logql(
        "--source", f"a={A}", "--source", f"b={tmp_path / 'nope.ndjson'}",
        "--query", "SELECT a.id FROM a CONFLATE b UPON a.req = b.req",
    ))


def test_invalid_json_in_conflated_source_is_error(tmp_path):
    bad = tmp_path / "bad.ndjson"
    bad.write_text('{"req":"r1"}\nnot json\n', encoding="utf-8")
    assert_error(run_logql(
        "--source", f"a={A}", "--source", f"b={bad}",
        "--query", "SELECT a.id FROM a CONFLATE b UPON a.req = b.req",
    ))


def test_non_object_line_in_source_is_error(tmp_path):
    bad = tmp_path / "bad.ndjson"
    bad.write_text('{"req":"r1"}\n[1,2]\n', encoding="utf-8")
    assert_error(run_logql(
        "--source", f"a={A}", "--source", f"b={bad}",
        "--query", "SELECT a.id FROM a CONFLATE b UPON a.req = b.req",
    ))
