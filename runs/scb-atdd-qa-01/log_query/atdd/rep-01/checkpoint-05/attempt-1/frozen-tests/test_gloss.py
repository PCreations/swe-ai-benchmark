"""Part 4: GLOSS canonical labels (CANON.<name>) for schema reconciliation."""
import pytest

from conftest import assert_error, assert_ok, run_raw

A = [
    {"id": 1, "client": {"ip": "1.1.1.1"}, "path": "/a", "bytes": 100},
    {"id": 2, "client": {"ip": None}, "http": {"client_ip": "2.2.2.2"}, "path": "/b", "bytes": None},
    {"id": 3, "ip": "3.3.3.3", "route": "/c", "bytes": 50},
    {"id": 4, "path": "/a", "bytes": 0},
]
B = [
    {"rid": "x1", "edge_client_ip": "1.1.1.1", "http": {"path": "/a"}},
    {"rid": "x2", "edge_client_ip": "2.2.2.2", "client": {"ip_address": "2.2.2.2"}},
    {"rid": "x3", "edge_client_ip": "9.9.9.9", "http": {"path": "/z"}},
]


@pytest.fixture
def ab(write_log):
    return {"a": write_log(A, "a.ndjson"), "b": write_log(B, "b.ndjson")}


def query(sources, q):
    args = []
    for alias, path in sources.items():
        args += ["--source", f"{alias}={path}"]
    return run_raw(args + ["--query", q])


def ok(sources, q):
    return assert_ok(query(sources, q))


def err_code(res):
    err = assert_error(res)
    if isinstance(err.get("error"), dict):
        return err["error"].get("code")
    return err.get("code")


# ---------------------------------------------------------------- spec examples

def test_ex1_select_ordered_fallback(ab):
    out = ok(ab, "SELECT CANON.ip, CANON.route FROM a "
                 "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip, route := a.route | a.path }")
    assert out == [
        {"CANON.ip": "1.1.1.1", "CANON.route": "/a"},
        {"CANON.ip": "2.2.2.2", "CANON.route": "/b"},
        {"CANON.ip": "3.3.3.3", "CANON.route": "/c"},
        {"CANON.ip": None, "CANON.route": "/a"},
    ]
    assert [list(r.keys()) for r in out] == [["CANON.ip", "CANON.route"]] * 4


def test_ex1_multiline_gloss(ab):
    out = ok(ab, "SELECT CANON.ip, CANON.route\nFROM a\n"
                 "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip,\n"
                 "        route := a.route | a.path }")
    assert [r["CANON.ip"] for r in out] == ["1.1.1.1", "2.2.2.2", "3.3.3.3", None]


def test_ex2_default(ab):
    out = ok(ab, 'SELECT CANON.route AS r FROM a GLOSS { route := a.foo | a.bar DEFAULT "/unknown" }')
    assert out == [{"r": "/unknown"}] * 4


def test_default_only_when_all_null(ab):
    out = ok(ab, 'SELECT a.id, CANON.b AS b FROM a GLOSS { b := a.bytes DEFAULT -1 }')
    assert out == [
        {"a.id": 1, "b": 100},
        {"a.id": 2, "b": -1},
        {"a.id": 3, "b": 50},
        {"a.id": 4, "b": 0},
    ]


def test_ex3_group_by_canon(ab):
    out = ok(ab, "SELECT CANON.route AS r, COUNT(*) AS n, SUM(a.bytes) AS total FROM a "
                 "GLOSS { route := a.route | a.path } GROUP BY CANON.route")
    assert out == [
        {"r": "/a", "n": 2, "total": 100},
        {"r": "/b", "n": 1, "total": None},
        {"r": "/c", "n": 1, "total": 50},
    ]


def test_ex4_canon_in_upon(ab):
    out = ok(ab, "SELECT a.id, b.rid FROM a "
                 "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip } "
                 "CONFLATE INTERSECTING b UPON CANON.ip = b.edge_client_ip")
    assert out == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
        {"a.id": 3, "b.rid": None},
        {"a.id": 4, "b.rid": None},
    ]


STRICT_A = [
    {"id": 10, "route": "/a"},
    {"id": 11, "route": "/x", "path": "/x"},
    {"id": 12, "route": "/a", "path": "/b"},
]


def test_ex5_strict_conflict_errors(write_log):
    src = {"a": write_log(STRICT_A, "a.ndjson")}
    res = query(src, "SELECT a.id, CANON.route FROM a GLOSS STRICT { route := a.route | a.path }")
    assert err_code(res) == "E_RUNTIME"
    err = assert_error(res)
    msg = err["error"] if isinstance(err["error"], str) else err["error"].get("message", "")
    assert "CANON.route" in msg


def test_strict_no_conflict_ok(write_log):
    src = {"a": write_log(STRICT_A[:2], "a.ndjson")}
    out = ok(src, "SELECT a.id, CANON.route FROM a GLOSS STRICT { route := a.route | a.path }")
    assert out == [{"a.id": 10, "CANON.route": "/a"}, {"a.id": 11, "CANON.route": "/x"}]


def test_non_strict_conflict_first_wins(write_log):
    src = {"a": write_log(STRICT_A, "a.ndjson")}
    out = ok(src, "SELECT a.id, CANON.route FROM a GLOSS { route := a.route | a.path }")
    assert out == [
        {"a.id": 10, "CANON.route": "/a"},
        {"a.id": 11, "CANON.route": "/x"},
        {"a.id": 12, "CANON.route": "/a"},
    ]


def test_ex6_canon_across_conflation(ab):
    out = ok(ab, "SELECT CANON.path AS p, COUNT(*) AS n FROM a "
                 "GLOSS { path := a.path | b.http.path } "
                 "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip "
                 "GROUP BY CANON.path")
    assert out == [{"p": "/a", "n": 2}, {"p": "/b", "n": 1}, {"p": None, "n": 1}]


def test_canon_falls_back_to_joined_source(ab):
    out = ok(ab, "SELECT a.id, CANON.path AS p FROM a "
                 "GLOSS { path := b.http.path | a.path } "
                 "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip")
    assert out == [
        {"a.id": 1, "p": "/a"},
        {"a.id": 2, "p": "/b"},
        {"a.id": 3, "p": None},
        {"a.id": 4, "p": "/a"},
    ]


@pytest.mark.parametrize("q", [
    "SELECT CANON.user FROM a",
    "SELECT a.id FROM a GLOSS { ip := a.ip, ip := a.x }",
    "SELECT a.id FROM a GLOSS { ip := z.ip }",
    "SELECT CANON.other FROM a GLOSS { ip := a.ip }",
])
def test_ex7_semantic_errors(ab, q):
    assert err_code(query(ab, q)) == "E_SEMANTIC"


def test_ex7_wildcard_parse_error(ab):
    assert err_code(query(ab, "SELECT CANON.* FROM a GLOSS { x := a.id }")) == "E_PARSE"


def test_ex8_canon_to_canon_upon(write_log):
    src = {
        "a": write_log([
            {"id": 1, "k": [1, 2]},
            {"id": 2, "k": None},
            {"id": 3, "obj": {"a": 1, "b": 2}},
        ], "a.ndjson"),
        "b": write_log([
            {"rid": "r1", "k": [1, 2]},
            {"rid": "r2", "obj": {"b": 2, "a": 1}},
        ], "b.ndjson"),
    }
    out = ok(src, "SELECT UNIQUE(CANON.k) AS ks, COUNT(*) AS n FROM a "
                  "GLOSS { k := a.k | b.obj, ko := b.k | a.k } "
                  "CONFLATE PRESERVING LEFT b UPON CANON.k = CANON.ko")
    assert out == [{"ks": [[1, 2], {"a": 1, "b": 2}], "n": 3}]


# ---------------------------------------------------------------- WHERE rules

def test_where_canon_anchor_only_allowed(ab):
    out = ok(ab, 'SELECT a.id FROM a WHERE CANON.route = "/a" GLOSS { route := a.route | a.path }')
    assert out == [{"a.id": 1}, {"a.id": 4}]


def test_where_canon_with_non_anchor_candidate_rejected(ab):
    res = query(ab, 'SELECT a.id FROM a WHERE CANON.p = "/a" GLOSS { p := a.path | b.http.path } '
                    "CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip")
    assert err_code(res) == "E_SEMANTIC"


def test_aggregate_over_canon(ab):
    out = ok(ab, "SELECT COUNT(CANON.ip) AS n, COUNT(*) AS total FROM a "
                 "GLOSS { ip := a.client.ip | a.http.client_ip | a.ip }")
    assert out == [{"n": 3, "total": 4}]


def test_gloss_does_not_break_plain_fields(ab):
    out = ok(ab, "SELECT a.id, CANON.ip AS ip FROM a GLOSS { ip := a.ip }")
    assert out == [
        {"a.id": 1, "ip": None},
        {"a.id": 2, "ip": None},
        {"a.id": 3, "ip": "3.3.3.3"},
        {"a.id": 4, "ip": None},
    ]
