"""Part 4: GLOSS canonical labels (CANON.<name>)."""
import json
from pathlib import Path

import pytest

from conftest import assert_error, assert_ok, run_logql

DATA = Path(__file__).resolve().parent / "gloss"
A = DATA / "a.ndjson"
B = DATA / "b.ndjson"
AB = ["--source", f"a={A}", "--source", f"b={B}"]


def q(sql, sources=None):
    return run_logql(*(AB if sources is None else sources), "--query", sql)


def write(tmp_path, name, rows):
    p = tmp_path / name
    p.write_text(
        "\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )
    return p


def keys_in_order(stdout):
    return json.loads(stdout, object_pairs_hook=lambda kv: [k for k, _ in kv])


def assert_code(res, code):
    err = assert_error(res)
    assert code in res.stderr, res.stderr
    return err


# ---------------------------------------------------------------- spec examples


def test_example1_select_ordered_fallback():
    res = q(
        "SELECT CANON.ip, CANON.route FROM a "
        "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip, "
        "route := a.route | a.path }"
    )
    data = assert_ok(res)
    assert data == [
        {"CANON.ip": "1.1.1.1", "CANON.route": "/a"},
        {"CANON.ip": "2.2.2.2", "CANON.route": "/b"},
        {"CANON.ip": "3.3.3.3", "CANON.route": "/c"},
        {"CANON.ip": None, "CANON.route": "/a"},
    ]
    assert keys_in_order(res.stdout)[0] == ["CANON.ip", "CANON.route"]


def test_example2_default_when_all_null():
    data = assert_ok(q(
        'SELECT CANON.route AS r FROM a GLOSS { route := a.foo | a.bar DEFAULT "/unknown" }'
    ))
    assert data == [{"r": "/unknown"}] * 4


def test_example3_group_by_canon_with_aggregates():
    data = assert_ok(q(
        "SELECT CANON.route AS r, COUNT(*) AS n, SUM(a.bytes) AS total FROM a "
        "GLOSS { route := a.route | a.path } GROUP BY CANON.route"
    ))
    assert data == [
        {"r": "/a", "n": 2, "total": 100},
        {"r": "/b", "n": 1, "total": None},
        {"r": "/c", "n": 1, "total": 50},
    ]


def test_example4_canon_in_upon():
    data = assert_ok(q(
        "SELECT a.id, b.rid FROM a "
        "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip } "
        "CONFLATE INTERSECTING b UPON CANON.ip = b.edge_client_ip"
    ))
    assert data == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
        {"a.id": 3, "b.rid": None},
        {"a.id": 4, "b.rid": None},
    ]


def test_example5_strict_conflict_is_runtime_error(tmp_path):
    a = write(tmp_path, "a.ndjson", [
        '{"id":10,"route":"/a"}',
        '{"id":11,"route":"/x","path":"/x"}',
        '{"id":12,"route":"/a","path":"/b"}',
    ])
    res = q(
        "SELECT a.id, CANON.route FROM a GLOSS STRICT { route := a.route | a.path }",
        sources=["--source", f"a={a}"],
    )
    assert_code(res, "E_RUNTIME")
    assert "conflict in CANON.route" in res.stderr, res.stderr


def test_example6_canon_across_conflation():
    data = assert_ok(q(
        "SELECT CANON.path AS p, COUNT(*) AS n FROM a "
        "GLOSS { path := a.path | b.http.path } "
        "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip "
        "GROUP BY CANON.path"
    ))
    assert data == [
        {"p": "/a", "n": 2},
        {"p": "/b", "n": 1},
        {"p": None, "n": 1},
    ]


def test_example7_undeclared_canon_is_semantic():
    assert_code(q("SELECT CANON.user FROM a"), "E_SEMANTIC")


def test_example7_canon_wildcard_is_parse_error():
    assert_code(q("SELECT CANON.* FROM a GLOSS { x := a.id }"), "E_PARSE")


def test_example7_redeclared_is_semantic():
    assert_code(q("SELECT a.id FROM a GLOSS { ip := a.ip, ip := a.x }"), "E_SEMANTIC")


def test_example7_unknown_alias_in_candidate_is_semantic():
    assert_code(q("SELECT a.id FROM a GLOSS { ip := z.ip }"), "E_SEMANTIC")


def test_example8_canon_to_canon_in_upon(tmp_path):
    a = write(tmp_path, "a.ndjson", [
        '{"id":1,"k":[1,2]}',
        '{"id":2,"k":null}',
        '{"id":3,"obj":{"a":1,"b":2}}',
    ])
    b = write(tmp_path, "b.ndjson", [
        '{"rid":"r1","k":[1,2]}',
        '{"rid":"r2","obj":{"b":2,"a":1}}',
    ])
    data = assert_ok(q(
        "SELECT UNIQUE(CANON.k) AS ks, COUNT(*) AS n FROM a "
        "GLOSS { k := a.k | b.obj, ko := b.k | a.k } "
        "CONFLATE PRESERVING LEFT b UPON CANON.k = CANON.ko",
        sources=["--source", f"a={a}", "--source", f"b={b}"],
    ))
    assert data == [{"ks": [[1, 2], {"a": 1, "b": 2}], "n": 3}]


# ---------------------------------------------------------------- additional behavior


def test_non_strict_takes_first_non_null_even_if_conflicting(tmp_path):
    a = write(tmp_path, "a.ndjson", [
        '{"id":12,"route":"/a","path":"/b"}',
        '{"id":13,"route":null,"path":"/b"}',
    ])
    data = assert_ok(q(
        "SELECT a.id, CANON.route FROM a GLOSS { route := a.route | a.path }",
        sources=["--source", f"a={a}"],
    ))
    assert data == [
        {"a.id": 12, "CANON.route": "/a"},
        {"a.id": 13, "CANON.route": "/b"},
    ]


def test_strict_without_conflicts_succeeds(tmp_path):
    a = write(tmp_path, "a.ndjson", [
        '{"id":10,"route":"/a"}',
        '{"id":11,"route":"/x","path":"/x"}',
        '{"id":12,"route":null,"path":"/b"}',
        '{"id":13,"route":{"x":[1,2]},"path":{"x":[1,2]}}',
    ])
    data = assert_ok(q(
        "SELECT a.id, CANON.route FROM a GLOSS STRICT { route := a.route | a.path }",
        sources=["--source", f"a={a}"],
    ))
    assert data == [
        {"a.id": 10, "CANON.route": "/a"},
        {"a.id": 11, "CANON.route": "/x"},
        {"a.id": 12, "CANON.route": "/b"},
        {"a.id": 13, "CANON.route": {"x": [1, 2]}},
    ]


def test_strict_conflict_error_names_the_label(tmp_path):
    a = write(tmp_path, "a.ndjson", ['{"id":1,"x":1,"y":"1"}'])
    res = q(
        "SELECT a.id FROM a GLOSS STRICT { other := a.id, val := a.x | a.y }",
        sources=["--source", f"a={a}"],
    )
    assert_code(res, "E_RUNTIME")
    assert "conflict in CANON.val" in res.stderr, res.stderr


def test_default_numeric_literal_and_not_used_when_candidate_present():
    data = assert_ok(q(
        "SELECT a.id, CANON.b AS b FROM a GLOSS { b := a.bytes DEFAULT -1 }"
    ))
    assert data == [
        {"a.id": 1, "b": 100},
        {"a.id": 2, "b": -1},
        {"a.id": 3, "b": 50},
        {"a.id": 4, "b": 0},
    ]


def test_canon_inside_aggregates():
    data = assert_ok(q(
        "SELECT SUM(CANON.b) AS s, COUNT(CANON.b) AS c, MAX(CANON.b) AS m FROM a "
        "GLOSS { b := a.bytes DEFAULT 7 }"
    ))
    assert data == [{"s": 157, "c": 4, "m": 100}]


def test_unaliased_canon_aggregate_and_group_key():
    data = assert_ok(q(
        "SELECT CANON.route, COUNT(*) FROM a GLOSS { route := a.route | a.path } "
        "GROUP BY CANON.route"
    ))
    assert data == [
        {"CANON.route": "/a", "COUNT(*)": 2},
        {"CANON.route": "/b", "COUNT(*)": 1},
        {"CANON.route": "/c", "COUNT(*)": 1},
    ]


def test_where_with_anchor_only_canon():
    data = assert_ok(q(
        'SELECT a.id FROM a WHERE CANON.route = "/a" GLOSS { route := a.route | a.path }'
    ))
    assert data == [{"a.id": 1}, {"a.id": 4}]


def test_where_with_canon_referencing_other_source_is_semantic():
    res = q(
        'SELECT a.id FROM a WHERE CANON.p = "/a" '
        "GLOSS { p := a.path | b.http.path } "
        "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip"
    )
    assert_code(res, "E_SEMANTIC")


def test_canon_mixed_with_plain_fields_and_alias():
    res = q(
        "SELECT a.id, CANON.ip AS addr FROM a "
        "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip }"
    )
    data = assert_ok(res)
    assert data == [
        {"a.id": 1, "addr": "1.1.1.1"},
        {"a.id": 2, "addr": "2.2.2.2"},
        {"a.id": 3, "addr": "3.3.3.3"},
        {"a.id": 4, "addr": None},
    ]
    assert keys_in_order(res.stdout)[0] == ["a.id", "addr"]


def test_canon_from_conflated_source_in_select():
    data = assert_ok(q(
        "SELECT a.id, CANON.cip AS cip FROM a "
        "GLOSS { cip := b.client.ip_address | b.edge_client_ip } "
        "CONFLATE INTERSECTING b UPON a.http.client_ip = b.edge_client_ip"
    ))
    assert data == [{"a.id": 2, "cip": "2.2.2.2"}]


def test_gloss_with_log_file_alias(tmp_path):
    p = write(tmp_path, "logs.ndjson", [
        '{"route":"/x"}',
        '{"path":"/y"}',
        '{}',
    ])
    res = run_logql(
        "--log-file", p, "--query",
        'SELECT CANON.r FROM logs GLOSS { r := logs.route | logs.path DEFAULT "none" }',
    )
    data = assert_ok(res)
    assert data == [{"CANON.r": "/x"}, {"CANON.r": "/y"}, {"CANON.r": "none"}]


def test_output_file_with_gloss(tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(
        *AB, "--output", out, "--query",
        "SELECT CANON.route AS r FROM a GLOSS { route := a.route | a.path }",
    )
    assert res.returncode == 0, res.stderr
    assert json.loads(out.read_text(encoding="utf-8")) == [
        {"r": "/a"}, {"r": "/b"}, {"r": "/c"}, {"r": "/a"},
    ]


def test_deterministic_output():
    sql = (
        "SELECT CANON.route AS r, COUNT(*) AS n FROM a "
        "GLOSS { route := a.route | a.path } GROUP BY CANON.route"
    )
    r1, r2 = q(sql), q(sql)
    assert r1.returncode == 0 and r1.stdout_bytes == r2.stdout_bytes


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.id FROM a GLOSS { }",
        "SELECT a.id FROM a GLOSS { ip := }",
        "SELECT a.id FROM a GLOSS { ip a.ip }",
        "SELECT a.id FROM a GLOSS { ip := a.ip",
        "SELECT a.id FROM a GLOSS ip := a.ip",
        "SELECT a.id FROM a GLOSS { ip := a.ip | }",
        "SELECT a.id FROM a GLOSS { ip := a.ip DEFAULT }",
        "SELECT CANON FROM a GLOSS { ip := a.ip }",
        "SELECT CANON. FROM a GLOSS { ip := a.ip }",
    ],
)
def test_malformed_gloss_is_error(sql):
    assert_error(q(sql))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CANON.nope AS x FROM a GLOSS { ip := a.ip }",
        "SELECT a.id FROM a GLOSS { ip := a.ip } GROUP BY CANON.nope",
        "SELECT a.id FROM a GLOSS { ip := a.ip } CONFLATE b UPON CANON.nope = b.edge_client_ip",
        "SELECT COUNT(CANON.nope) FROM a GLOSS { ip := a.ip }",
    ],
)
def test_undeclared_canon_anywhere_is_semantic(sql):
    assert_code(q(sql), "E_SEMANTIC")


def test_gloss_does_not_change_plain_intersecting_join():
    data = assert_ok(q(
        "SELECT a.id, b.rid FROM a GLOSS { ip := a.ip } "
        "CONFLATE INTERSECTING b UPON a.client.ip = b.edge_client_ip"
    ))
    assert data == [{"a.id": 1, "b.rid": "x1"}]


def test_select_star_with_gloss_and_canon_where():
    data = assert_ok(q('SELECT * FROM a WHERE CANON.r = "/c" GLOSS { r := a.route | a.path }'))
    assert data == [{"id": 3, "ip": "3.3.3.3", "route": "/c", "bytes": 50}]
