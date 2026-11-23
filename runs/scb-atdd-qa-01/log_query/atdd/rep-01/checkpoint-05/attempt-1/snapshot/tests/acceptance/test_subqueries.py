"""Part 5: nested queries (POCKET), BEHOLDS/AMONGST/EITHERWISE/EVERYWISE, UPTREE correlation."""
import json

import pytest

from conftest import assert_error, assert_ok, run_raw

A = [
    {"id": 1, "req": "r1", "bytes": 100, "route": "/a", "latency_ms": 10, "user": "u1", "tags": ["x", "y"]},
    {"id": 2, "req": "r2", "bytes": None, "route": "/b", "latency_ms": 20, "user": "u2", "tags": ["x", "y"]},
    {"id": 3, "req": "r3", "bytes": 50, "route": "/a", "latency_ms": 30, "user": "u3", "tags": None},
    {"id": 4, "req": "rX", "bytes": 0, "route": "/c", "latency_ms": 15, "user": "u4", "tags": ["y"]},
]
B = [
    {"rid": "r1", "host": "h1", "status": 200, "p95": 12},
    {"rid": "r1", "host": "h2", "status": 500, "p95": 18},
    {"rid": "r2", "host": "h3", "status": 404, "p95": 25},
    {"rid": "r2", "host": "h3", "status": 503, "p95": 35},
    {"rid": "r3", "host": "h4", "status": 200, "p95": 40},
]
C = [
    {"route": "/a", "slo_ms": 20, "limit": 120},
    {"route": "/b", "slo_ms": 15, "limit": 60},
    {"route": "/a", "slo_ms": 25, "limit": 80},
]


@pytest.fixture
def abc(write_log):
    return {
        "a": write_log(A, "a.ndjson"),
        "b": write_log(B, "b.ndjson"),
        "c": write_log(C, "c.ndjson"),
    }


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


def ids(out):
    return [r["a.id"] for r in out]


# ---------------------------------------------------------------- spec examples

def test_ex1_scalar_pocket_correlated_count(abc):
    out = ok(abc, "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) AS b_count FROM a")
    assert out == [
        {"a.id": 1, "b_count": 2},
        {"a.id": 2, "b_count": 2},
        {"a.id": 3, "b_count": 1},
        {"a.id": 4, "b_count": 1},
    ] or out == [
        # COUNT(*) over empty set cannot be 1; the spec example shows 1 for rX,
        # accept either the literal spec output or the logically correct 0.
        {"a.id": 1, "b_count": 2},
        {"a.id": 2, "b_count": 2},
        {"a.id": 3, "b_count": 1},
        {"a.id": 4, "b_count": 0},
    ]
    assert [list(r.keys()) for r in out] == [["a.id", "b_count"]] * 4


def test_ex2_beholds_correlated(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b "
                  "WHERE b.rid = UPTREE.a.req AND b.status >= 500]")
    assert out == [{"a.id": 1}, {"a.id": 2}]


def test_ex3_everywise_correlated_empty_is_true(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE a.latency_ms <= EVERYWISE "
                  "POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]")
    assert out == [{"a.id": 1}, {"a.id": 4}]


def test_ex4_gloss_inside_subquery(abc):
    out = ok(abc, """SELECT a.id,
       POCKET(SELECT COUNT(*) FROM b
              GLOSS { req_key := UPTREE.a.req }
              WHERE b.rid = CANON.req_key) AS n
FROM a""")
    assert [r["a.id"] for r in out] == [1, 2, 3, 4]
    assert [r["n"] for r in out][:3] == [2, 2, 1]
    assert out[3]["n"] in (0, 1)


# ---------------------------------------------------------------- scalar POCKET

def test_scalar_count_zero_when_no_match(abc):
    out = ok(abc, "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req "
                  "AND b.status = 200) AS ok_count FROM a")
    assert out == [
        {"a.id": 1, "ok_count": 1},
        {"a.id": 2, "ok_count": 0},
        {"a.id": 3, "ok_count": 1},
        {"a.id": 4, "ok_count": 0},
    ]


def test_scalar_uncorrelated_in_where(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE a.latency_ms > POCKET(SELECT MIN(c.slo_ms) FROM c)")
    assert out == [{"a.id": 2}, {"a.id": 3}]


def test_scalar_on_left_side_of_predicate(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) = 2")
    assert out == [{"a.id": 1}, {"a.id": 2}]


def test_scalar_both_sides_of_predicate(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE POCKET(SELECT MAX(c.limit) FROM c) "
                  "= POCKET(SELECT MAX(c.limit) FROM c WHERE c.route = UPTREE.a.route)")
    assert out == [{"a.id": 1}, {"a.id": 3}]


def test_scalar_non_aggregate_single_row(abc):
    out = ok(abc, 'SELECT a.id, POCKET(SELECT c.limit FROM c WHERE c.route = "/b") AS lim FROM a WHERE a.id = 1')
    assert out == [{"a.id": 1, "lim": 60}]


def test_scalar_sum_correlated(abc):
    out = ok(abc, "SELECT a.id, POCKET(SELECT SUM(b.p95) FROM b WHERE b.rid = UPTREE.a.req) AS s "
                  "FROM a WHERE a.id <= 3")
    assert out == [{"a.id": 1, "s": 30}, {"a.id": 2, "s": 60}, {"a.id": 3, "s": 40}]


def test_scalar_default_key_is_query_text(abc):
    out = ok(abc, "SELECT a.id, POCKET(SELECT MAX(b.p95) FROM b) FROM a WHERE a.id = 1")
    assert len(out) == 1
    row = out[0]
    assert row["a.id"] == 1
    keys = list(row.keys())
    assert len(keys) == 2
    assert keys[1] in ("POCKET(SELECT MAX(b.p95) FROM b)", "SELECT MAX(b.p95) FROM b")
    assert row[keys[1]] == 40


def test_self_correlation_same_alias_inner_and_outer(abc):
    out = ok(abc, "SELECT a.id, POCKET(SELECT COUNT(*) FROM a WHERE a.latency_ms < UPTREE.a.latency_ms) AS faster "
                  "FROM a")
    assert out == [
        {"a.id": 1, "faster": 0},
        {"a.id": 2, "faster": 2},
        {"a.id": 3, "faster": 3},
        {"a.id": 4, "faster": 1},
    ]


def test_nested_scalar_inside_scalar(abc):
    # count of b rows whose p95 exceeds the max slo of the outer row's route
    out = ok(abc, "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req AND "
                  "b.p95 > POCKET(SELECT MAX(c.slo_ms) FROM c WHERE c.route = UPTREE.a.route)) AS n "
                  "FROM a WHERE a.id <= 3")
    # a1: /a max 25, p95 12,18 -> 0 ; a2: /b max 15, p95 25,35 -> 2 ; a3: /a max 25, p95 40 -> 1
    assert out == [{"a.id": 1, "n": 0}, {"a.id": 2, "n": 2}, {"a.id": 3, "n": 1}]


def test_uptree_reaches_alias_from_outer_conflate(abc):
    out = ok(abc, "SELECT a.id, b.host, POCKET(SELECT COUNT(*) FROM c WHERE c.route = UPTREE.a.route "
                  "AND c.slo_ms > UPTREE.b.p95) AS n "
                  "FROM a CONFLATE INTERSECTING b UPON a.req = b.rid")
    assert out == [
        {"a.id": 1, "b.host": "h1", "n": 2},
        {"a.id": 1, "b.host": "h2", "n": 2},
        {"a.id": 2, "b.host": "h3", "n": 0},
        {"a.id": 2, "b.host": "h3", "n": 0},
        {"a.id": 3, "b.host": "h4", "n": 0},
    ]


def test_scalar_subquery_with_conflate_inside(abc):
    out = ok(abc, "SELECT a.id, POCKET(SELECT COUNT(*) FROM b CONFLATE INTERSECTING c UPON b.rid = c.route) AS n "
                  "FROM a WHERE a.id = 1")
    assert out == [{"a.id": 1, "n": 0}]


# ---------------------------------------------------------------- BEHOLDS

def test_beholds_uncorrelated_nonempty_keeps_all(abc):
    assert ids(ok(abc, "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT c.route FROM c]")) == [1, 2, 3, 4]


def test_beholds_empty_set_filters_all(abc):
    assert ok(abc, "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.status = 999]") == []


def test_beholds_counts_null_rows(abc, write_log):
    src = dict(abc, d=write_log([{"v": None}], "d.ndjson"))
    assert ids(ok(src, "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT d.v FROM d]")) == [1, 2, 3, 4]


def test_beholds_combined_with_and_or(abc):
    q = ("SELECT a.id FROM a WHERE a.id = 4 OR BEHOLDS POCKET[SELECT b.rid FROM b "
         "WHERE b.rid = UPTREE.a.req AND b.status = 200] AND a.latency_ms > 10")
    assert ids(ok(abc, q)) == [3, 4]


def test_beholds_in_parentheses(abc):
    q = ("SELECT a.id FROM a WHERE (BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req] "
         'OR a.route = "/c") AND a.id != 2')
    assert ids(ok(abc, q)) == [1, 3, 4]


def test_two_level_correlation_grandparent_and_parent(abc):
    q = ("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req "
         "AND BEHOLDS POCKET[SELECT c.route FROM c WHERE c.route = UPTREE.a.route "
         "AND c.slo_ms > UPTREE.b.p95]]")
    assert ids(ok(abc, q)) == [1]


# ---------------------------------------------------------------- AMONGST

def test_amongst_uncorrelated(abc):
    assert ids(ok(abc, "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b]")) == [1, 2, 3]


def test_amongst_with_filter(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 200]")
    assert ids(out) == [1, 3]


def test_amongst_empty_set_is_false(abc):
    assert ok(abc, "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 1]") == []


def test_amongst_deep_structural_equality_arrays_and_null(abc, write_log):
    src = dict(abc, d=write_log([{"t": ["x", "y"]}, {"t": None}, {"t": ["y", "x", "z"]}], "d.ndjson"))
    assert ids(ok(src, "SELECT a.id FROM a WHERE a.tags AMONGST POCKET[SELECT d.t FROM d]")) == [1, 2, 3]


def test_amongst_array_order_matters(abc, write_log):
    src = dict(abc, d=write_log([{"t": ["y", "x"]}], "d.ndjson"))
    assert ok(src, "SELECT a.id FROM a WHERE a.tags AMONGST POCKET[SELECT d.t FROM d]") == []


def test_amongst_objects_key_order_irrelevant(write_log):
    src = {
        "x": write_log([{"id": 1, "o": {"a": 1, "b": [2, 3]}}, {"id": 2, "o": {"a": 1}}], "x.ndjson"),
        "y": write_log([{"o": {"b": [2, 3], "a": 1}}], "y.ndjson"),
    }
    out = ok(src, "SELECT x.id FROM x WHERE x.o AMONGST POCKET[SELECT y.o FROM y]")
    assert out == [{"x.id": 1}]


def test_amongst_null_matches_null(abc, write_log):
    src = dict(abc, d=write_log([{"v": 100}, {"v": None}], "d.ndjson"))
    assert ids(ok(src, "SELECT a.id FROM a WHERE a.bytes AMONGST POCKET[SELECT d.v FROM d]")) == [1, 2]


def test_amongst_type_strict(abc, write_log):
    src = dict(abc, d=write_log([{"v": "1"}, {"v": "2"}], "d.ndjson"))
    assert ok(src, "SELECT a.id FROM a WHERE a.id AMONGST POCKET[SELECT d.v FROM d]") == []


def test_amongst_correlated(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE a.latency_ms AMONGST POCKET[SELECT b.p95 FROM b "
                  "WHERE b.rid = UPTREE.a.req]")
    assert out == []
    out = ok(abc, "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b "
                  "WHERE b.p95 > UPTREE.a.latency_ms AND b.status = 200]")
    assert ids(out) == [1, 3]


def test_amongst_with_grouped_subquery(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE a.latency_ms AMONGST POCKET[SELECT MIN(c.slo_ms) FROM c GROUP BY c.route]")
    assert ids(out) == [2, 4]


# ---------------------------------------------------------------- EITHERWISE / EVERYWISE

def test_eitherwise_correlated_empty_is_false(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE a.latency_ms < EITHERWISE "
                  "POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]")
    assert ids(out) == [1]


def test_eitherwise_vs_everywise_on_empty_uncorrelated(abc):
    sub = "POCKET[SELECT b.status FROM b WHERE b.status = 999]"
    assert ok(abc, f"SELECT a.id FROM a WHERE a.id = EITHERWISE {sub}") == []
    assert ids(ok(abc, f"SELECT a.id FROM a WHERE a.id = EVERYWISE {sub}")) == [1, 2, 3, 4]


def test_eitherwise_equality_is_like_amongst(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE a.req = EITHERWISE POCKET[SELECT b.rid FROM b]")
    assert ids(out) == [1, 2, 3]


def test_everywise_not_equal_is_like_not_in(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE a.route != EVERYWISE POCKET[SELECT c.route FROM c]")
    assert ids(out) == [4]


@pytest.mark.parametrize("op,expected", [
    ("=", []),
    ("!=", [1, 2, 3, 4]),
    ("<", [1, 2, 4]),
    ("<=", [1, 2, 4]),
    (">", [3]),
    (">=", [3]),
])
def test_everywise_all_operators(abc, op, expected):
    # set: {25} (uncorrelated)
    q = f"SELECT a.id FROM a WHERE a.latency_ms {op} EVERYWISE POCKET[SELECT c.slo_ms FROM c WHERE c.slo_ms >= 25]"
    assert ids(ok(abc, q)) == expected


@pytest.mark.parametrize("op,expected", [
    ("=", [2, 4]),
    ("!=", [1, 2, 3, 4]),
    ("<", [1, 2, 4]),
    ("<=", [1, 2, 4]),
    (">", [2, 3]),
    (">=", [2, 3, 4]),
])
def test_eitherwise_all_operators(abc, op, expected):
    # set: {20, 15, 25}
    q = f"SELECT a.id FROM a WHERE a.latency_ms {op} EITHERWISE POCKET[SELECT c.slo_ms FROM c]"
    assert ids(ok(abc, q)) == expected


def test_everywise_with_null_in_set_is_false(abc, write_log):
    src = dict(abc, d=write_log([{"v": 100}, {"v": None}], "d.ndjson"))
    assert ok(src, "SELECT a.id FROM a WHERE a.latency_ms < EVERYWISE POCKET[SELECT d.v FROM d]") == []
    assert ids(ok(src, "SELECT a.id FROM a WHERE a.latency_ms < EITHERWISE POCKET[SELECT d.v FROM d]")) == [1, 2, 3, 4]


def test_everywise_string_lexicographic(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE a.route <= EVERYWISE POCKET[SELECT c.route FROM c]")
    assert ids(out) == [1, 3]
    out = ok(abc, "SELECT a.id FROM a WHERE a.user > EITHERWISE POCKET[SELECT a.user FROM a WHERE a.id = 2]")
    assert ids(out) == [3, 4]


def test_eitherwise_type_mismatch_false(abc, write_log):
    src = dict(abc, d=write_log([{"v": "100"}, {"v": "5"}], "d.ndjson"))
    assert ok(src, "SELECT a.id FROM a WHERE a.latency_ms > EITHERWISE POCKET[SELECT d.v FROM d]") == []


def test_everywise_deep_equality(abc, write_log):
    src = dict(abc, d=write_log([{"t": ["x", "y"]}, {"t": ["x", "y"]}], "d.ndjson"))
    assert ids(ok(src, "SELECT a.id FROM a WHERE a.tags = EVERYWISE POCKET[SELECT d.t FROM d]")) == [1, 2]


# ---------------------------------------------------------------- misc / case / gloss

def test_keywords_case_insensitive(abc):
    out = ok(abc, "select a.id from a where beholds pocket[select b.rid from b where b.rid = uptree.a.req "
                  "and b.status >= 500] and a.req amongst Pocket[Select b.rid From b]")
    assert ids(out) == [1, 2]
    out = ok(abc, "SELECT a.id FROM a WHERE a.latency_ms <= everywise POCKET[SELECT c.slo_ms FROM c "
                  "WHERE c.route = Uptree.a.route] AND a.latency_ms < EitherWise POCKET[SELECT c.slo_ms FROM c]")
    assert ids(out) == [1, 4]


def test_gloss_in_subquery_with_local_candidates(abc):
    out = ok(abc, "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT CANON.k FROM b "
                  "GLOSS { k := b.missing | b.rid } WHERE b.status = 500]")
    assert ids(out) == [1]


def test_outer_gloss_and_inner_gloss_independent(abc):
    out = ok(abc, "SELECT a.id, CANON.k AS outer_k, "
                  "POCKET(SELECT COUNT(*) FROM b GLOSS { k := b.rid } WHERE CANON.k = UPTREE.a.req) AS n "
                  "FROM a WHERE a.id <= 2 GLOSS { k := a.route }")
    assert out == [{"a.id": 1, "outer_k": "/a", "n": 2}, {"a.id": 2, "outer_k": "/b", "n": 2}]


def test_subquery_gloss_label_not_visible_outside(abc):
    res = query(abc, "SELECT a.id, CANON.req_key FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b "
                     "GLOSS { req_key := b.rid }]")
    assert err_code(res) == "E_SEMANTIC"


def test_output_file_with_subquery(abc, tmp_path):
    out_path = tmp_path / "out.json"
    res = run_raw([
        "--source", f"a={abc['a']}", "--source", f"b={abc['b']}",
        "--query", "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req]",
        "--output", str(out_path),
    ])
    assert res.returncode == 0, res.stderr
    assert json.loads(out_path.read_text()) == [{"a.id": 1}, {"a.id": 2}, {"a.id": 3}]


def test_deterministic_repeat(abc):
    q = ("SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) AS n FROM a "
         "WHERE a.tags AMONGST POCKET[SELECT a.tags FROM a WHERE a.id = 1]")
    first = query(abc, q)
    second = query(abc, q)
    assert first.returncode == 0
    assert first.stdout == second.stdout
    assert ids(assert_ok(first)) == [1, 2]


# ---------------------------------------------------------------- errors

def test_uptree_unbound_alias_semantic(abc):
    res = query(abc, "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.z.req]")
    assert err_code(res) == "E_SEMANTIC"


def test_uptree_to_inner_only_alias_semantic(abc):
    # c is bound only inside the subquery itself, not in an enclosing query
    res = query(abc, "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT c.route FROM c WHERE c.route = UPTREE.c.route]")
    assert err_code(res) == "E_SEMANTIC"


def test_uptree_at_top_level_errors(abc):
    assert_error(query(abc, "SELECT a.id FROM a WHERE a.req = UPTREE.a.req"))


def test_subquery_unbound_source_errors(abc):
    assert_error(query(abc, "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT z.x FROM z]"))


@pytest.mark.parametrize("q", [
    "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b",
    "SELECT a.id, POCKET(SELECT COUNT(*) FROM b AS n FROM a",
    "SELECT a.id FROM a WHERE BEHOLDS POCKET(SELECT b.rid FROM b]",
    "SELECT a.id FROM a WHERE BEHOLDS",
    "SELECT a.id FROM a WHERE a.req AMONGST",
    "SELECT a.id FROM a WHERE a.id < EVERYWISE",
    "SELECT a.id FROM a WHERE a.id EVERYWISE POCKET[SELECT b.p95 FROM b]",
    "SELECT a.id FROM a WHERE BEHOLDS POCKET[]",
    "SELECT a.id, POCKET() AS x FROM a",
])
def test_malformed_subqueries_parse_error(abc, q):
    assert err_code(query(abc, q)) == "E_PARSE"


@pytest.mark.parametrize("q", [
    "SELECT a.id, POCKET[SELECT b.rid FROM b] AS x FROM a",
    "SELECT a.id FROM a WHERE a.req = POCKET[SELECT b.rid FROM b]",
    "SELECT a.id FROM a WHERE BEHOLDS POCKET(SELECT b.rid FROM b)",
    "SELECT a.id FROM a WHERE a.req AMONGST POCKET(SELECT b.rid FROM b)",
])
def test_misplaced_subquery_forms_error(abc, q):
    assert_error(query(abc, q))
