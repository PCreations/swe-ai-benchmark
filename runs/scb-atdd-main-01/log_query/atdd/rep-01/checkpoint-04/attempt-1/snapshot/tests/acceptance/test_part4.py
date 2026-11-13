import json

import pytest

from conftest import assert_error, assert_ok, run_logql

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

IP_GLOSS = "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip }"

_TYPE_FOR_CODE = {
    "E_PARSE": "ParseError",
    "E_SEMANTIC": "SemanticError",
    "E_RUNTIME": "RuntimeError",
}


def assert_error_code(res, code):
    """Error JSON on stderr whose category matches `code`.

    Accepts the spec's shape ({"error": "...", "code": "E_X"}) as well as a
    nested object carrying the code/type.
    """
    err = assert_error(res)
    assert isinstance(err, dict)
    found = [err.get("code")]
    inner = err.get("error")
    if isinstance(inner, dict):
        found += [inner.get("code"), inner.get("type")]
    assert code in found or _TYPE_FOR_CODE[code] in found, f"expected {code}, got {err!r}"
    return err


def error_text(err):
    return json.dumps(err, ensure_ascii=False)


@pytest.fixture
def srcs(write_log):
    return {
        "a": write_log(A_LINES, name="a.ndjson"),
        "b": write_log(B_LINES, name="b.ndjson"),
    }


def source_args(mapping):
    args = []
    for alias, path in mapping.items():
        args += ["--source", f"{alias}={path}"]
    return args


@pytest.fixture
def q4(srcs):
    def _q(sql, extra=None, mapping=None):
        return run_logql([*source_args(mapping or srcs), "--query", sql, *(extra or [])])

    return _q


# ---------------------------------------------------------------- spec examples


def test_ex1_canon_select_ordered_fallback(q4):
    rows = assert_ok(
        q4(
            "SELECT CANON.ip, CANON.route FROM a "
            "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip, route := a.route | a.path }"
        )
    )
    assert rows == [
        {"CANON.ip": "1.1.1.1", "CANON.route": "/a"},
        {"CANON.ip": "2.2.2.2", "CANON.route": "/b"},
        {"CANON.ip": "3.3.3.3", "CANON.route": "/c"},
        {"CANON.ip": None, "CANON.route": "/a"},
    ]
    for r in rows:
        assert list(r.keys()) == ["CANON.ip", "CANON.route"]


def test_ex1_multiline_gloss_block(q4):
    rows = assert_ok(
        q4(
            "SELECT CANON.ip, CANON.route\nFROM a\n"
            "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip,\n"
            "        route := a.route | a.path }"
        )
    )
    assert [r["CANON.route"] for r in rows] == ["/a", "/b", "/c", "/a"]


def test_ex2_default_when_all_null(q4):
    rows = assert_ok(
        q4('SELECT CANON.route AS r FROM a GLOSS { route := a.foo | a.bar DEFAULT "/unknown" }')
    )
    assert rows == [{"r": "/unknown"}] * 4


def test_ex3_canon_group_by_with_aggregates(q4):
    rows = assert_ok(
        q4(
            "SELECT CANON.route AS r, COUNT(*) AS n, SUM(a.bytes) AS total FROM a "
            "GLOSS { route := a.route | a.path } GROUP BY CANON.route"
        )
    )
    assert rows == [
        {"r": "/a", "n": 2, "total": 100},
        {"r": "/b", "n": 1, "total": None},
        {"r": "/c", "n": 1, "total": 50},
    ]


def test_ex4_canon_in_upon_preserving_left(q4):
    # The spec's example 4 output (unmatched anchor rows with null b.rid) is the
    # output of a left-preserving join; verify it with PRESERVING LEFT.
    rows = assert_ok(
        q4(
            "SELECT a.id, b.rid FROM a " + IP_GLOSS +
            " CONFLATE PRESERVING LEFT b UPON CANON.ip = b.edge_client_ip"
        )
    )
    assert rows == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
        {"a.id": 3, "b.rid": None},
        {"a.id": 4, "b.rid": None},
    ]


def test_ex4_canon_in_upon_intersecting(q4):
    # INTERSECTING keeps only matched pairs (Part 3 semantics are unchanged).
    rows = assert_ok(
        q4(
            "SELECT a.id, b.rid FROM a " + IP_GLOSS +
            " CONFLATE INTERSECTING b UPON CANON.ip = b.edge_client_ip"
        )
    )
    assert rows == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
    ]


def test_canon_on_right_side_of_upon(q4):
    rows = assert_ok(
        q4(
            "SELECT a.id, b.rid FROM a " + IP_GLOSS +
            " CONFLATE b UPON b.edge_client_ip = CANON.ip"
        )
    )
    assert rows == [{"a.id": 1, "b.rid": "x1"}, {"a.id": 2, "b.rid": "x2"}]


STRICT_A = [
    '{"id":10,"route":"/a"}',
    '{"id":11,"route":"/x","path":"/x"}',
    '{"id":12,"route":"/a","path":"/b"}',
]


def test_ex5_strict_conflict_is_runtime_error(write_log, tmp_path):
    a = write_log(STRICT_A, name="sa.ndjson")
    out = tmp_path / "out.json"
    res = run_logql(
        ["--source", f"a={a}", "--query",
         "SELECT a.id, CANON.route FROM a GLOSS STRICT { route := a.route | a.path }",
         "--output", str(out)]
    )
    err = assert_error_code(res, "E_RUNTIME")
    assert "conflict in CANON.route" in error_text(err)
    assert not out.exists()


def test_ex5_strict_without_conflict_ok(write_log):
    a = write_log(STRICT_A[:2] + ['{"id":13,"path":"/p"}', '{"id":14,"route":null,"path":"/q"}'],
                  name="sa.ndjson")
    rows = assert_ok(
        run_logql(
            ["--source", f"a={a}", "--query",
             "SELECT a.id, CANON.route FROM a GLOSS STRICT { route := a.route | a.path }"]
        )
    )
    assert rows == [
        {"a.id": 10, "CANON.route": "/a"},
        {"a.id": 11, "CANON.route": "/x"},
        {"a.id": 13, "CANON.route": "/p"},
        {"a.id": 14, "CANON.route": "/q"},
    ]


def test_non_strict_conflict_first_candidate_wins(write_log):
    a = write_log(STRICT_A, name="sa.ndjson")
    rows = assert_ok(
        run_logql(
            ["--source", f"a={a}", "--query",
             "SELECT a.id, CANON.route FROM a GLOSS { route := a.route | a.path }"]
        )
    )
    assert rows == [
        {"a.id": 10, "CANON.route": "/a"},
        {"a.id": 11, "CANON.route": "/x"},
        {"a.id": 12, "CANON.route": "/a"},
    ]


def test_ex6_canon_across_conflation(q4):
    rows = assert_ok(
        q4(
            "SELECT CANON.path AS p, COUNT(*) AS n FROM a "
            "GLOSS { path := a.path | b.http.path } "
            "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip "
            "GROUP BY CANON.path"
        )
    )
    assert rows == [
        {"p": "/a", "n": 2},
        {"p": "/b", "n": 1},
        {"p": None, "n": 1},
    ]


def test_canon_falls_back_to_conflated_source(q4):
    rows = assert_ok(
        q4(
            "SELECT a.id, CANON.path AS p FROM a "
            "GLOSS { path := a.route | b.http.path } "
            "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip"
        )
    )
    assert rows == [
        {"a.id": 1, "p": "/a"},
        {"a.id": 2, "p": None},
        {"a.id": 3, "p": "/c"},
        {"a.id": 4, "p": None},
    ]


def test_ex8_canon_to_canon_in_upon(write_log):
    a = write_log(['{"id":1,"k":[1,2]}', '{"id":2,"k":null}', '{"id":3,"obj":{"a":1,"b":2}}'],
                  name="ka.ndjson")
    b = write_log(['{"rid":"r1","k":[1,2]}', '{"rid":"r2","obj":{"b":2,"a":1}}'], name="kb.ndjson")
    sql = (
        "SELECT UNIQUE(CANON.k) AS ks, COUNT(*) AS n FROM a "
        "GLOSS { k := a.k | a.obj, ko := b.k | b.obj } "
        "CONFLATE PRESERVING LEFT b UPON CANON.k = CANON.ko"
    )
    res = run_logql(["--source", f"a={a}", "--source", f"b={b}", "--query", sql])
    rows = assert_ok(res)
    assert rows == [{"ks": [[1, 2], {"a": 1, "b": 2}], "n": 3}]
    assert list(rows[0]["ks"][1].keys()) == ["a", "b"]


def test_canon_to_canon_pairs(write_log):
    a = write_log(['{"id":1,"k":[1,2]}', '{"id":2,"k":null}', '{"id":3,"obj":{"a":1,"b":2}}'],
                  name="ka.ndjson")
    b = write_log(['{"rid":"r1","k":[1,2]}', '{"rid":"r2","obj":{"b":2,"a":1}}'], name="kb.ndjson")
    sql = (
        "SELECT a.id, b.rid FROM a "
        "GLOSS { k := a.k | a.obj, ko := b.k | b.obj } "
        "CONFLATE PRESERVING LEFT b UPON CANON.k = CANON.ko"
    )
    rows = assert_ok(run_logql(["--source", f"a={a}", "--source", f"b={b}", "--query", sql]))
    assert rows == [
        {"a.id": 1, "b.rid": "r1"},
        {"a.id": 3, "b.rid": "r2"},
        {"a.id": 2, "b.rid": None},
    ]


# ---------------------------------------------------------------- other usage


def test_canon_in_where_anchor_only(q4):
    rows = assert_ok(
        q4('SELECT a.id FROM a WHERE CANON.route = "/a" GLOSS { route := a.route | a.path }')
    )
    assert rows == [{"a.id": 1}, {"a.id": 4}]


def test_canon_in_where_with_conflate(q4):
    rows = assert_ok(
        q4(
            "SELECT a.id, b.rid FROM a WHERE CANON.ip != null " + IP_GLOSS +
            " CONFLATE PRESERVING LEFT b UPON CANON.ip = b.edge_client_ip"
        )
    )
    assert rows == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
        {"a.id": 3, "b.rid": None},
    ]


def test_canon_in_where_with_non_anchor_candidate_is_error(q4):
    res = q4(
        'SELECT a.id FROM a WHERE CANON.path = "/a" '
        "GLOSS { path := a.path | b.http.path } "
        "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip"
    )
    assert_error_code(res, "E_SEMANTIC")


def test_canon_inside_aggregates(q4):
    rows = assert_ok(
        q4(
            "SELECT SUM(CANON.b) AS s, MAX(CANON.b) AS mx, COUNT(CANON.ip) AS c, "
            "UNIQUE(CANON.route) AS u FROM a "
            "GLOSS { b := a.bytes DEFAULT 7, ip := a.client.ip | a.http.client_ip | a.ip, "
            "route := a.route | a.path }"
        )
    )
    assert rows == [{"s": 157, "mx": 100, "c": 3, "u": ["/a", "/b", "/c"]}]


def test_group_by_canon_unaliased_key(q4):
    rows = assert_ok(
        q4(
            "SELECT CANON.route, COUNT(*) AS n FROM a "
            "GLOSS { route := a.route | a.path } GROUP BY CANON.route"
        )
    )
    assert rows == [
        {"CANON.route": "/a", "n": 2},
        {"CANON.route": "/b", "n": 1},
        {"CANON.route": "/c", "n": 1},
    ]


def test_group_by_canon_with_conflated_candidate(q4):
    rows = assert_ok(
        q4(
            "SELECT CANON.ip AS ip, COUNT(*) AS n FROM a "
            "GLOSS { ip := b.client.ip_address | a.ip DEFAULT \"none\" } "
            "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip "
            "GROUP BY CANON.ip"
        )
    )
    # a1 matches x1 (no client.ip_address) -> a.ip null -> "none";
    # a2, a4 unmatched -> "none"; a3 unmatched -> "3.3.3.3"
    assert rows == [{"ip": "none", "n": 3}, {"ip": "3.3.3.3", "n": 1}]


def test_default_non_string_literals(q4):
    rows = assert_ok(
        q4(
            "SELECT a.id, CANON.b AS b, CANON.f AS f FROM a "
            "GLOSS { b := a.bytes DEFAULT -1, f := a.flag DEFAULT false }"
        )
    )
    assert rows == [
        {"a.id": 1, "b": 100, "f": False},
        {"a.id": 2, "b": -1, "f": False},
        {"a.id": 3, "b": 50, "f": False},
        {"a.id": 4, "b": 0, "f": False},
    ]


def test_falsy_values_are_not_null(write_log):
    a = write_log(['{"x":0,"y":5}', '{"x":false,"y":5}', '{"x":"","y":5}', '{"x":[],"y":5}',
                   '{"x":null,"y":5}'], name="fa.ndjson")
    rows = assert_ok(
        run_logql(["--source", f"a={a}", "--query",
                   "SELECT CANON.v AS v FROM a GLOSS { v := a.x | a.y }"])
    )
    assert rows == [{"v": 0}, {"v": False}, {"v": ""}, {"v": []}, {"v": 5}]


def test_canon_with_log_file_shorthand(write_log):
    log = write_log(['{"lvl":"INFO"}', '{"level":"WARN"}', '{}'], name="l.ndjson")
    rows = assert_ok(
        run_logql(["--log-file", str(log), "--query",
                   'SELECT CANON.level AS lv FROM logs GLOSS { level := logs.lvl | logs.level DEFAULT "?" }'])
    )
    assert rows == [{"lv": "INFO"}, {"lv": "WARN"}, {"lv": "?"}]


def test_canon_mixed_with_plain_fields(q4):
    rows = assert_ok(
        q4("SELECT a.id, CANON.route AS r, a.bytes FROM a GLOSS { route := a.route | a.path }")
    )
    assert rows[2] == {"a.id": 3, "r": "/c", "a.bytes": 50}
    assert list(rows[0].keys()) == ["a.id", "r", "a.bytes"]


def test_gloss_keywords_case_insensitive(q4):
    rows = assert_ok(
        q4('select CANON.route as r from a gloss { route := a.foo default "d" }')
    )
    assert rows == [{"r": "d"}] * 4


def test_unused_gloss_declaration_is_fine(q4):
    rows = assert_ok(q4("SELECT a.id FROM a GLOSS { x := a.nope }"))
    assert rows == [{"a.id": i} for i in (1, 2, 3, 4)]


def test_output_file_with_canon(q4, tmp_path):
    out = tmp_path / "out.json"
    res = q4("SELECT CANON.route AS r FROM a GLOSS { route := a.route | a.path }",
             extra=["--output", str(out)])
    assert res.returncode == 0, res.stderr
    assert json.loads(out.read_text(encoding="utf-8")) == [
        {"r": "/a"}, {"r": "/b"}, {"r": "/c"}, {"r": "/a"}
    ]


# ---------------------------------------------------------------- errors


def test_ex7_undeclared_canon(q4):
    assert_error_code(q4("SELECT CANON.user FROM a"), "E_SEMANTIC")


def test_ex7_canon_wildcard_is_parse_error(q4):
    assert_error_code(q4("SELECT CANON.* FROM a GLOSS { x := a.id }"), "E_PARSE")


def test_ex7_redeclared_canon(q4):
    assert_error_code(q4("SELECT a.id FROM a GLOSS { ip := a.ip, ip := a.x }"), "E_SEMANTIC")


def test_ex7_unknown_alias_in_candidate(q4):
    assert_error_code(q4("SELECT a.id FROM a GLOSS { ip := z.ip }"), "E_SEMANTIC")


def test_undeclared_canon_in_upon(q4):
    assert_error_code(
        q4("SELECT a.id FROM a " + IP_GLOSS + " CONFLATE b UPON CANON.nope = b.edge_client_ip"),
        "E_SEMANTIC",
    )


def test_undeclared_canon_in_group_by(q4):
    assert_error_code(
        q4("SELECT COUNT(*) AS n FROM a GLOSS { r := a.route } GROUP BY CANON.x"),
        "E_SEMANTIC",
    )


def test_undeclared_canon_in_where(q4):
    assert_error_code(
        q4('SELECT a.id FROM a WHERE CANON.x = 1 GLOSS { r := a.route }'),
        "E_SEMANTIC",
    )


def test_canon_not_grouped_is_error(q4):
    assert_error(
        q4("SELECT CANON.route, COUNT(*) AS n FROM a GLOSS { route := a.route | a.path } GROUP BY a.id")
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.id FROM a GLOSS { }",
        "SELECT a.id FROM a GLOSS",
        "SELECT a.id FROM a GLOSS { ip a.ip }",
        "SELECT a.id FROM a GLOSS { ip := }",
        "SELECT a.id FROM a GLOSS { ip := a.ip | }",
        "SELECT a.id FROM a GLOSS { ip := a.ip",
        "SELECT a.id FROM a GLOSS { ip := a.ip DEFAULT }",
        "SELECT a.id FROM a GLOSS { ip := a.ip, }",
        "SELECT a.id FROM a GLOSS { ip := a.ip } GLOSS { x := a.x }",
        "SELECT a.id FROM a GLOSS { ip := a.ip } WHERE a.id = 1",
        "SELECT a.id FROM a CONFLATE b UPON a.ip = b.edge_client_ip GLOSS { ip := a.ip }",
        "SELECT a.id FROM a GLOSS { ip := a.ip DEFAULT 1 DEFAULT 2 }",
    ],
)
def test_malformed_gloss_is_parse_error(q4, sql):
    assert_error_code(q4(sql), "E_PARSE")
