import json

import pytest

from conftest import assert_error, assert_ok, run_cli

A_LINES = [
    '{"id":1,"client":{"ip":"1.1.1.1"},"path":"/a","bytes":100}',
    '{"id":2,"client":{"ip":null},"http":{"client_ip":"2.2.2.2"},"path":"/b","bytes":null}',
    '{"id":3,"ip":"3.3.3.3","route":"/c","bytes":50}',
    '{"id":4,"path":"/a","bytes":0}',
]
B_LINES = [
    '{"rid":"x1","edge_client_ip":"1.1.1.1","http":{"path":"/a"}}',
    '{"rid":"x2","edge_client_ip":"2.2.2.2","client":{"ip_address":"2.2.2.2"}}',
    '{"rid":"x3","edge_client_ip":"9.9.9.9","http":{"path":"/z"}}',
]


def _write(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def mq(tmp_path):
    a = _write(tmp_path / "a.ndjson", A_LINES)
    b = _write(tmp_path / "b.ndjson", B_LINES)

    def _q(sql):
        return run_cli(["--source", f"a={a}", "--source", f"b={b}", "--query", sql])

    return _q


@pytest.fixture
def src(tmp_path):
    def _q(sql, sources):
        args = []
        for alias, recs in sources.items():
            p = tmp_path / f"src_{alias}.ndjson"
            _write(p, [r if isinstance(r, str) else json.dumps(r) for r in recs])
            args += ["--source", f"{alias}={p}"]
        args += ["--query", sql]
        return run_cli(args)

    return _q


def err_with(res, code):
    assert_error(res)
    assert code in res.stderr, res.stderr


# ---------------------------------------------------------------- spec examples


def test_ex1_canon_select_ordered_fallback(mq):
    out = assert_ok(
        mq(
            "SELECT CANON.ip, CANON.route FROM a "
            "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip,\n"
            "        route := a.route | a.path }"
        )
    )
    assert out == [
        {"CANON.ip": "1.1.1.1", "CANON.route": "/a"},
        {"CANON.ip": "2.2.2.2", "CANON.route": "/b"},
        {"CANON.ip": "3.3.3.3", "CANON.route": "/c"},
        {"CANON.ip": None, "CANON.route": "/a"},
    ]


def test_ex1_output_key_order(mq):
    res = mq(
        "SELECT CANON.route, CANON.ip FROM a "
        "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip, route := a.route | a.path }"
    )
    assert res.returncode == 0, res.stderr
    rows = json.loads(res.stdout)
    assert [list(r.keys()) for r in rows] == [["CANON.route", "CANON.ip"]] * 4


def test_ex2_default_when_all_null(mq):
    out = assert_ok(
        mq('SELECT CANON.route AS r FROM a GLOSS { route := a.foo | a.bar DEFAULT "/unknown" }')
    )
    assert out == [{"r": "/unknown"}] * 4


def test_ex3_canon_group_by_with_aggregates(mq):
    out = assert_ok(
        mq(
            "SELECT CANON.route AS r, COUNT(*) AS n, SUM(a.bytes) AS total FROM a "
            "GLOSS { route := a.route | a.path } GROUP BY CANON.route"
        )
    )
    assert out == [
        {"r": "/a", "n": 2, "total": 100},
        {"r": "/b", "n": 1, "total": None},
        {"r": "/c", "n": 1, "total": 50},
    ]


def test_ex4_canon_in_upon(mq):
    out = assert_ok(
        mq(
            "SELECT a.id, b.rid FROM a "
            "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip } "
            "CONFLATE INTERSECTING b UPON CANON.ip = b.edge_client_ip"
        )
    )
    # The spec's example 4 lists rows 3 and 4 with "b.rid": null, which is
    # PRESERVING LEFT output; INTERSECTING is an inner conflation (Part 3, and
    # test_canon_upon_reversed_sides below), so unmatched anchor rows are dropped.
    assert out == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
    ]


def test_ex4_canon_in_upon_preserving_left(mq):
    out = assert_ok(
        mq(
            "SELECT a.id, b.rid FROM a "
            "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip } "
            "CONFLATE PRESERVING LEFT b UPON CANON.ip = b.edge_client_ip"
        )
    )
    assert out == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
        {"a.id": 3, "b.rid": None},
        {"a.id": 4, "b.rid": None},
    ]


STRICT_A = [
    '{"id":10,"route":"/a"}',
    '{"id":11,"route":"/x","path":"/x"}',
    '{"id":12,"route":"/a","path":"/b"}',
]


def test_ex5_strict_conflict_is_runtime_error(src):
    res = src(
        "SELECT a.id, CANON.route FROM a GLOSS STRICT { route := a.route | a.path }",
        {"a": STRICT_A},
    )
    err_with(res, "E_RUNTIME")
    assert "conflict in CANON.route" in res.stderr


def test_ex5_strict_ok_when_equal_or_single(src):
    out = assert_ok(
        src(
            "SELECT a.id, CANON.route FROM a GLOSS STRICT { route := a.route | a.path }",
            {"a": STRICT_A[:2]},
        )
    )
    assert out == [
        {"a.id": 10, "CANON.route": "/a"},
        {"a.id": 11, "CANON.route": "/x"},
    ]


def test_ex5_non_strict_first_wins(src):
    out = assert_ok(
        src(
            "SELECT a.id, CANON.route FROM a GLOSS { route := a.route | a.path }",
            {"a": STRICT_A},
        )
    )
    assert out == [
        {"a.id": 10, "CANON.route": "/a"},
        {"a.id": 11, "CANON.route": "/x"},
        {"a.id": 12, "CANON.route": "/a"},
    ]


def test_ex6_canon_across_conflation(mq):
    out = assert_ok(
        mq(
            "SELECT CANON.path AS p, COUNT(*) AS n FROM a "
            "GLOSS { path := a.path | b.http.path } "
            "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip "
            "GROUP BY CANON.path"
        )
    )
    assert out == [
        {"p": "/a", "n": 2},
        {"p": "/b", "n": 1},
        {"p": None, "n": 1},
    ]


def test_ex7_undeclared_canon(mq):
    err_with(mq("SELECT CANON.user FROM a"), "E_SEMANTIC")


def test_ex7_canon_wildcard_parse_error(mq):
    err_with(mq("SELECT CANON.* FROM a GLOSS { x := a.id }"), "E_PARSE")


def test_ex7_redeclared_canon(mq):
    err_with(mq("SELECT a.id FROM a GLOSS { ip := a.ip, ip := a.x }"), "E_SEMANTIC")


def test_ex7_unknown_alias_in_candidate(mq):
    err_with(mq("SELECT a.id FROM a GLOSS { ip := z.ip }"), "E_SEMANTIC")


def test_ex8_canon_to_canon_upon(src):
    out = assert_ok(
        src(
            "SELECT UNIQUE(CANON.k) AS ks, COUNT(*) AS n FROM a "
            "GLOSS { k := a.k | b.obj, ko := b.k | a.k } "
            "CONFLATE PRESERVING LEFT b UPON CANON.k = CANON.ko",
            {
                "a": [
                    '{"id":1,"k":[1,2]}',
                    '{"id":2,"k":null}',
                    '{"id":3,"obj":{"a":1,"b":2}}',
                ],
                "b": [
                    '{"rid":"r1","k":[1,2]}',
                    '{"rid":"r2","obj":{"b":2,"a":1}}',
                ],
            },
        )
    )
    assert out == [{"ks": [[1, 2], {"a": 1, "b": 2}], "n": 3}]


# ---------------------------------------------------------------- additional behavior


def test_default_not_used_when_candidate_present(mq):
    out = assert_ok(
        mq('SELECT a.id, CANON.route AS r FROM a GLOSS { route := a.route | a.path DEFAULT "/none" }')
    )
    assert out == [
        {"a.id": 1, "r": "/a"},
        {"a.id": 2, "r": "/b"},
        {"a.id": 3, "r": "/c"},
        {"a.id": 4, "r": "/a"},
    ]


def test_default_numeric_literal(mq):
    out = assert_ok(mq("SELECT a.id, CANON.b AS b FROM a GLOSS { b := a.bytes DEFAULT -1 }"))
    assert out == [
        {"a.id": 1, "b": 100},
        {"a.id": 2, "b": -1},
        {"a.id": 3, "b": 50},
        {"a.id": 4, "b": 0},
    ]


def test_single_candidate_canon(mq):
    out = assert_ok(mq("SELECT CANON.i AS i FROM a GLOSS { i := a.id }"))
    assert out == [{"i": 1}, {"i": 2}, {"i": 3}, {"i": 4}]


def test_canon_inside_aggregate(mq):
    out = assert_ok(
        mq(
            "SELECT SUM(CANON.b) AS s, COUNT(CANON.ip) AS c FROM a "
            "GLOSS { b := a.bytes DEFAULT 7, ip := a.client.ip | a.http.client_ip | a.ip }"
        )
    )
    assert out == [{"s": 157, "c": 3}]


def test_canon_group_by_unaliased_key(mq):
    out = assert_ok(
        mq(
            "SELECT CANON.route, COUNT(*) AS n FROM a "
            "GLOSS { route := a.route | a.path } GROUP BY CANON.route"
        )
    )
    assert out == [
        {"CANON.route": "/a", "n": 2},
        {"CANON.route": "/b", "n": 1},
        {"CANON.route": "/c", "n": 1},
    ]


def test_canon_mixed_with_fields(mq):
    out = assert_ok(
        mq("SELECT a.id, CANON.route AS r, a.bytes FROM a GLOSS { route := a.route | a.path }")
    )
    assert out[2] == {"a.id": 3, "r": "/c", "a.bytes": 50}
    assert list(out[0].keys()) == ["a.id", "r", "a.bytes"]


def test_where_canon_anchor_only(mq):
    out = assert_ok(
        mq(
            'SELECT a.id FROM a WHERE CANON.route = "/a" GLOSS { route := a.route | a.path }'
        )
    )
    assert out == [{"a.id": 1}, {"a.id": 4}]


def test_where_canon_with_conflate(mq):
    out = assert_ok(
        mq(
            "SELECT a.id, b.rid FROM a WHERE CANON.ip != null "
            "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip } "
            "CONFLATE PRESERVING LEFT b UPON CANON.ip = b.edge_client_ip"
        )
    )
    assert out == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
        {"a.id": 3, "b.rid": None},
    ]


def test_where_canon_with_non_anchor_candidate_errors(mq):
    res = mq(
        'SELECT a.id FROM a WHERE CANON.path = "/a" '
        "GLOSS { path := a.path | b.http.path } "
        "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip"
    )
    assert_error(res)


def test_canon_upon_reversed_sides(mq):
    out = assert_ok(
        mq(
            "SELECT a.id, b.rid FROM a "
            "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip } "
            "CONFLATE INTERSECTING b UPON b.edge_client_ip = CANON.ip"
        )
    )
    assert out == [{"a.id": 1, "b.rid": "x1"}, {"a.id": 2, "b.rid": "x2"}]


def test_canon_right_side_candidates_in_upon(mq):
    out = assert_ok(
        mq(
            "SELECT a.id, b.rid FROM a "
            "GLOSS { bip := b.client.ip_address | b.edge_client_ip } "
            "CONFLATE INTERSECTING b UPON a.client.ip = CANON.bip"
        )
    )
    assert out == [{"a.id": 1, "b.rid": "x1"}]


def test_canon_select_from_right_side_after_left_join(mq):
    out = assert_ok(
        mq(
            "SELECT a.id, CANON.bp AS bp FROM a "
            'GLOSS { bp := b.http.path DEFAULT "-" } '
            "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip"
        )
    )
    assert out == [
        {"a.id": 1, "bp": "/a"},
        {"a.id": 2, "bp": "-"},
        {"a.id": 3, "bp": "-"},
        {"a.id": 4, "bp": "-"},
    ]


def test_strict_conflict_detected_inside_aggregation(src):
    res = src(
        "SELECT COUNT(*) AS n FROM a GLOSS STRICT { route := a.route | a.path } GROUP BY CANON.route",
        {"a": STRICT_A},
    )
    err_with(res, "E_RUNTIME")


def test_strict_type_strict_conflict(src):
    res = src(
        "SELECT CANON.v AS v FROM a GLOSS STRICT { v := a.x | a.y }",
        {"a": ['{"x":1,"y":"1"}']},
    )
    err_with(res, "E_RUNTIME")


def test_strict_null_candidates_ignored(src):
    out = assert_ok(
        src(
            'SELECT CANON.v AS v FROM a GLOSS STRICT { v := a.x | a.y | a.z DEFAULT "d" }',
            {"a": ['{"x":null,"y":5}', '{"z":5,"y":5}', "{}"]},
        )
    )
    assert out == [{"v": 5}, {"v": 5}, {"v": "d"}]


def test_canon_with_log_file_alias(tmp_path):
    p = _write(tmp_path / "logs.ndjson", ['{"a":1}', '{"b":2}', "{}"])
    res = run_cli(
        ["--log-file", str(p), "--query", "SELECT CANON.v AS v FROM logs GLOSS { v := logs.a | logs.b }"]
    )
    assert assert_ok(res) == [{"v": 1}, {"v": 2}, {"v": None}]


def test_canon_output_file(mq, tmp_path):
    out_path = tmp_path / "out.json"
    a = tmp_path / "a.ndjson"
    res = run_cli(
        [
            "--source", f"a={a}",
            "--query", "SELECT CANON.i AS i FROM a GLOSS { i := a.id }",
            "--output", str(out_path),
        ]
    )
    assert res.returncode == 0, res.stderr
    assert json.loads(out_path.read_text(encoding="utf-8")) == [{"i": 1}, {"i": 2}, {"i": 3}, {"i": 4}]


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CANON.ip FROM a GLOSS { route := a.path }",
        "SELECT COUNT(*) FROM a GLOSS { route := a.path } GROUP BY CANON.nope",
        "SELECT SUM(CANON.nope) FROM a GLOSS { route := a.path }",
        "SELECT a.id FROM a GLOSS { ip := a.ip } CONFLATE b UPON CANON.nope = b.edge_client_ip",
        "SELECT a.id FROM a GLOSS { r := a.path, r := a.path }",
        "SELECT a.id FROM a GLOSS { r := a.path | z.path }",
    ],
)
def test_semantic_canon_errors(mq, sql):
    err_with(mq(sql), "E_SEMANTIC")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.id FROM a GLOSS { }",
        "SELECT a.id FROM a GLOSS { r = a.path }",
        "SELECT a.id FROM a GLOSS { r := }",
        "SELECT a.id FROM a GLOSS { r := a.path | }",
        "SELECT a.id FROM a GLOSS { r := a.path",
        "SELECT a.id FROM a GLOSS r := a.path",
        "SELECT a.id FROM a GLOSS { r := a.path DEFAULT }",
    ],
)
def test_malformed_gloss_errors(mq, sql):
    assert_error(mq(sql))
