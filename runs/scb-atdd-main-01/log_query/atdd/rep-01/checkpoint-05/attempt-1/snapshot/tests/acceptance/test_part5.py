import json

import pytest

from conftest import assert_error, assert_ok, run_logql

A_LINES = [
    '{"id":1,"req":"r1","bytes":100,"route":"/a","latency_ms":10,"user":"u1","tags":["x","y"]}',
    '{"id":2,"req":"r2","bytes":null,"route":"/b","latency_ms":20,"user":"u2","tags":["x","y"]}',
    '{"id":3,"req":"r3","bytes":50,"route":"/a","latency_ms":30,"user":"u3","tags":null}',
    '{"id":4,"req":"rX","bytes":0,"route":"/c","latency_ms":15,"user":"u4","tags":["y"]}',
]
B_LINES = [
    '{"rid":"r1","host":"h1","status":200,"p95":12}',
    '{"rid":"r1","host":"h2","status":500,"p95":18}',
    '{"rid":"r2","host":"h3","status":404,"p95":25}',
    '{"rid":"r2","host":"h3","status":503,"p95":35}',
    '{"rid":"r3","host":"h4","status":200,"p95":40}',
]
C_LINES = [
    '{"route":"/a","slo_ms":20,"limit":120}',
    '{"route":"/b","slo_ms":15,"limit":60}',
    '{"route":"/a","slo_ms":25,"limit":80}',
]

_TYPE_FOR_CODE = {
    "E_PARSE": "ParseError",
    "E_SEMANTIC": "SemanticError",
    "E_RUNTIME": "RuntimeError",
    "E_IO": "IOError",
}


def error_codes(err):
    found = [err.get("code")] if isinstance(err, dict) else []
    inner = err.get("error") if isinstance(err, dict) else None
    if isinstance(inner, dict):
        found += [inner.get("code"), inner.get("type")]
    return found


def assert_error_code(res, *codes):
    err = assert_error(res)
    found = error_codes(err)
    ok = any(c in found or _TYPE_FOR_CODE[c] in found for c in codes)
    assert ok, f"expected one of {codes}, got {err!r}"
    return err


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
def q5(srcs):
    def _q(sql, extra=None, mapping=None):
        return run_logql([*source_args(mapping or srcs), "--query", sql, *(extra or [])])

    return _q


def ids(rows):
    return [r["a.id"] for r in rows]


# ---------------------------------------------------------------- spec examples


def test_ex1_scalar_pocket_correlated_count(q5):
    rows = assert_ok(
        q5("SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) AS b_count FROM a")
    )
    assert rows == [
        {"a.id": 1, "b_count": 2},
        {"a.id": 2, "b_count": 2},
        {"a.id": 3, "b_count": 1},
        {"a.id": 4, "b_count": 1},
    ] or rows == [
        # rX has no matching b rows; a correct COUNT(*) yields 0
        {"a.id": 1, "b_count": 2},
        {"a.id": 2, "b_count": 2},
        {"a.id": 3, "b_count": 1},
        {"a.id": 4, "b_count": 0},
    ]


def test_ex2_beholds_correlated(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b "
            "WHERE b.rid = UPTREE.a.req AND b.status >= 500]"
        )
    )
    assert rows == [{"a.id": 1}, {"a.id": 2}]


def test_ex3_everywise_correlated(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id FROM a WHERE a.latency_ms <= EVERYWISE "
            "POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
        )
    )
    assert rows == [{"a.id": 1}, {"a.id": 4}]


def test_ex4_gloss_inside_subquery(q5):
    sql = (
        "SELECT a.id,\n"
        "       POCKET(SELECT COUNT(*) FROM b\n"
        "              GLOSS { req_key := UPTREE.a.req }\n"
        "              WHERE b.rid = CANON.req_key) AS n\n"
        "FROM a"
    )
    rows = assert_ok(q5(sql))
    assert rows[:3] == [{"a.id": 1, "n": 2}, {"a.id": 2, "n": 2}, {"a.id": 3, "n": 1}]
    assert rows[3]["a.id"] == 4 and rows[3]["n"] in (0, 1)
    assert len(rows) == 4


# ---------------------------------------------------------------- scalar POCKET


def test_scalar_uncorrelated(q5):
    rows = assert_ok(q5("SELECT a.id, POCKET(SELECT COUNT(*) FROM b) AS total FROM a"))
    assert rows == [{"a.id": i, "total": 5} for i in (1, 2, 3, 4)]


def test_scalar_correlated_max(q5):
    rows = assert_ok(
        q5("SELECT a.id, POCKET(SELECT MAX(b.status) FROM b WHERE b.rid = UPTREE.a.req) AS mx FROM a WHERE a.id <= 3")
    )
    assert rows == [
        {"a.id": 1, "mx": 500},
        {"a.id": 2, "mx": 503},
        {"a.id": 3, "mx": 200},
    ]


def test_scalar_non_aggregate_single_row(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id, POCKET(SELECT b.host FROM b WHERE b.rid = UPTREE.a.req AND b.status = 200) AS h "
            'FROM a WHERE a.id = 1'
        )
    )
    assert rows == [{"a.id": 1, "h": "h1"}]


def test_scalar_without_alias_uses_query_text_as_key(q5):
    rows = assert_ok(q5("SELECT a.id, POCKET(SELECT COUNT(*) FROM b) FROM a WHERE a.id = 1"))
    assert len(rows) == 1
    keys = [k for k in rows[0] if k != "a.id"]
    assert len(keys) == 1
    assert "SELECT COUNT(*) FROM b" in keys[0]
    assert rows[0][keys[0]] == 5


def test_scalar_in_where_right_side(q5):
    rows = assert_ok(q5("SELECT a.id FROM a WHERE a.latency_ms > POCKET(SELECT MIN(c.slo_ms) FROM c)"))
    assert ids(rows) == [2, 3]


def test_scalar_in_where_left_side_correlated(q5):
    rows = assert_ok(
        q5("SELECT a.id FROM a WHERE POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) = 2")
    )
    assert ids(rows) == [1, 2]


def test_scalar_multiple_rows_is_error(q5):
    assert_error(q5("SELECT a.id, POCKET(SELECT b.host FROM b) AS h FROM a"))


def test_scalar_with_group_by_inside(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id, POCKET(SELECT COUNT(*) AS n FROM b WHERE b.rid = UPTREE.a.req "
            "AND b.status = 200 GROUP BY b.rid) AS ok_count FROM a WHERE a.id = 3"
        )
    )
    assert rows == [{"a.id": 3, "ok_count": 1}]


# ---------------------------------------------------------------- BEHOLDS


def test_beholds_uncorrelated_true_and_false(q5):
    rows = assert_ok(q5("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.status = 200]"))
    assert ids(rows) == [1, 2, 3, 4]
    rows = assert_ok(q5("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.status = 999]"))
    assert rows == []


def test_beholds_combined_with_and_or(q5):
    rows = assert_ok(
        q5(
            'SELECT a.id FROM a WHERE a.route = "/a" AND BEHOLDS POCKET[SELECT b.rid FROM b '
            'WHERE b.rid = UPTREE.a.req AND b.status >= 500] OR a.id = 4'
        )
    )
    assert ids(rows) == [1, 4]


def test_beholds_counts_rows_with_null_values(write_log):
    a = write_log(['{"id":1}'], name="a.ndjson")
    b = write_log(['{"v":null}'], name="b.ndjson")
    rows = assert_ok(
        run_logql(
            ["--source", f"a={a}", "--source", f"b={b}", "--query",
             "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.v FROM b]"]
        )
    )
    assert rows == [{"a.id": 1}]


# ---------------------------------------------------------------- AMONGST


def test_amongst_uncorrelated(q5):
    rows = assert_ok(q5("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 200]"))
    assert ids(rows) == [1, 3]


def test_amongst_with_group_by_subquery(q5):
    rows = assert_ok(q5("SELECT a.id FROM a WHERE a.route AMONGST POCKET[SELECT c.route FROM c GROUP BY c.route]"))
    assert ids(rows) == [1, 2, 3]


def test_amongst_deep_equality_arrays(write_log, srcs):
    d = write_log(['{"t":["x","y"]}', '{"t":["y","x"]}'], name="d.ndjson")
    rows = assert_ok(
        run_logql(
            ["--source", f"a={srcs['a']}", "--source", f"d={d}", "--query",
             "SELECT a.id FROM a WHERE a.tags AMONGST POCKET[SELECT d.t FROM d]"]
        )
    )
    assert ids(rows) == [1, 2]


def test_amongst_null_equals_null(write_log, srcs):
    d = write_log(['{"v":null}', '{"v":0}'], name="d.ndjson")
    rows = assert_ok(
        run_logql(
            ["--source", f"a={srcs['a']}", "--source", f"d={d}", "--query",
             "SELECT a.id FROM a WHERE a.bytes AMONGST POCKET[SELECT d.v FROM d]"]
        )
    )
    assert ids(rows) == [2, 4]


def test_amongst_type_strict(write_log):
    a = write_log(['{"id":1,"k":1}', '{"id":2,"k":"1"}', '{"id":3,"k":true}'], name="a.ndjson")
    d = write_log(['{"v":1}'], name="d.ndjson")
    rows = assert_ok(
        run_logql(
            ["--source", f"a={a}", "--source", f"d={d}", "--query",
             "SELECT a.id FROM a WHERE a.k AMONGST POCKET[SELECT d.v FROM d]"]
        )
    )
    assert ids(rows) == [1]


def test_amongst_empty_set_false(q5):
    rows = assert_ok(q5("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 1]"))
    assert rows == []


# ---------------------------------------------------------------- EITHERWISE / EVERYWISE


def test_eitherwise_correlated_empty_is_false(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id FROM a WHERE a.latency_ms < EITHERWISE "
            "POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
        )
    )
    assert ids(rows) == [1]


def test_eitherwise_any_match(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id FROM a WHERE a.latency_ms >= EITHERWISE "
            "POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
        )
    )
    assert ids(rows) == [2, 3]


def test_eitherwise_equality(q5):
    rows = assert_ok(q5("SELECT a.id FROM a WHERE a.latency_ms = EITHERWISE POCKET[SELECT c.slo_ms FROM c]"))
    assert ids(rows) == [2, 4]


def test_everywise_empty_is_true(q5):
    rows = assert_ok(
        q5("SELECT a.id FROM a WHERE a.latency_ms > EVERYWISE POCKET[SELECT c.slo_ms FROM c WHERE c.route = \"/zzz\"]")
    )
    assert ids(rows) == [1, 2, 3, 4]


def test_everywise_not_equal(q5):
    rows = assert_ok(q5("SELECT a.id FROM a WHERE a.latency_ms != EVERYWISE POCKET[SELECT c.slo_ms FROM c]"))
    assert ids(rows) == [1, 3]


def test_everywise_strings_lexicographic(q5):
    rows = assert_ok(q5("SELECT a.id FROM a WHERE a.route <= EVERYWISE POCKET[SELECT c.route FROM c]"))
    assert ids(rows) == [1, 3]


def test_eitherwise_strings_lexicographic(q5):
    rows = assert_ok(q5('SELECT a.id FROM a WHERE a.user > EITHERWISE POCKET[SELECT b.host FROM b]'))
    # "u?" > "h?" lexicographically for every user
    assert ids(rows) == [1, 2, 3, 4]


# ---------------------------------------------------------------- correlation & nesting


def test_two_level_nesting_reads_parent_and_grandparent(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req "
            "AND BEHOLDS POCKET[SELECT c.route FROM c WHERE c.route = UPTREE.a.route "
            "AND c.slo_ms > UPTREE.b.p95]]"
        )
    )
    assert ids(rows) == [1]


def test_inner_alias_shadows_outer_uptree_reads_outer(q5):
    rows = assert_ok(
        q5("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT a.id FROM a WHERE a.id > UPTREE.a.id]")
    )
    assert ids(rows) == [1, 2, 3]


def test_uptree_nested_field_path(write_log):
    a = write_log(['{"id":1,"ctx":{"req":{"id":"q1"}}}', '{"id":2,"ctx":{"req":{"id":"q9"}}}'], name="a.ndjson")
    b = write_log(['{"rid":"q1"}', '{"rid":"q1"}', '{"rid":"q9"}'], name="b.ndjson")
    rows = assert_ok(
        run_logql(
            ["--source", f"a={a}", "--source", f"b={b}", "--query",
             "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.ctx.req.id) AS n FROM a"]
        )
    )
    assert rows == [{"a.id": 1, "n": 2}, {"a.id": 2, "n": 1}]


def test_uptree_in_subquery_select(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT UPTREE.a.req FROM b WHERE b.status = 404]"
        )
    )
    # the subquery yields the outer req once per b row with status 404 (only r2)
    assert ids(rows) == [1, 2, 3, 4]


def test_subquery_conflate_with_correlation(write_log):
    a = write_log(['{"id":1,"k":"x"}', '{"id":2,"k":"y"}'], name="a.ndjson")
    b = write_log(['{"k":"x","j":1}', '{"k":"x","j":2}', '{"k":"y","j":3}'], name="b.ndjson")
    c = write_log(['{"j":1}', '{"j":3}', '{"j":3}'], name="c.ndjson")
    rows = assert_ok(
        run_logql(
            ["--source", f"a={a}", "--source", f"b={b}", "--source", f"c={c}", "--query",
             "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.k = UPTREE.a.k "
             "CONFLATE INTERSECTING c UPON b.j = c.j) AS n FROM a"]
        )
    )
    assert rows == [{"a.id": 1, "n": 1}, {"a.id": 2, "n": 2}]


def test_subquery_in_outer_query_with_conflate(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id, b.host FROM a WHERE BEHOLDS POCKET[SELECT c.route FROM c WHERE c.route = UPTREE.a.route] "
            "CONFLATE INTERSECTING b UPON a.req = b.rid"
        )
    )
    assert rows == [
        {"a.id": 1, "b.host": "h1"},
        {"a.id": 1, "b.host": "h2"},
        {"a.id": 2, "b.host": "h3"},
        {"a.id": 2, "b.host": "h3"},
        {"a.id": 3, "b.host": "h4"},
    ]


def test_outer_group_by_with_subquery_filter(q5):
    rows = assert_ok(
        q5(
            "SELECT a.route, COUNT(*) AS n FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b] "
            "GROUP BY a.route"
        )
    )
    assert sorted(rows, key=lambda r: r["a.route"]) == [
        {"a.route": "/a", "n": 2},
        {"a.route": "/b", "n": 1},
    ]


def test_gloss_strict_inside_subquery(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id, POCKET(SELECT COUNT(*) FROM b GLOSS STRICT { k := UPTREE.a.req } "
            "WHERE b.rid = CANON.k) AS n FROM a WHERE a.id = 2"
        )
    )
    assert rows == [{"a.id": 2, "n": 2}]


def test_gloss_in_subquery_after_where(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id, POCKET(SELECT CANON.h FROM b WHERE b.rid = UPTREE.a.req AND b.status = 200 "
            "GLOSS { h := b.host }) AS h FROM a WHERE a.id = 3"
        )
    )
    assert rows == [{"a.id": 3, "h": "h4"}]


def test_outer_and_inner_gloss_same_label_independent(q5):
    rows = assert_ok(
        q5(
            "SELECT a.id, CANON.k, POCKET(SELECT COUNT(*) FROM b GLOSS { k := b.host } "
            'WHERE CANON.k = "h3") AS n FROM a WHERE a.id <= 2 GLOSS { k := a.user }'
        )
    )
    assert rows == [
        {"a.id": 1, "CANON.k": "u1", "n": 2},
        {"a.id": 2, "CANON.k": "u2", "n": 2},
    ]


def test_keywords_case_insensitive(q5):
    rows = assert_ok(
        q5(
            "select a.id from a where beholds pocket[select b.rid from b where b.rid = uptree.a.req "
            "and b.status >= 500]"
        )
    )
    assert ids(rows) == [1, 2]
    rows = assert_ok(q5("SELECT a.id FROM a WHERE a.req amongst Pocket[SELECT b.rid FROM b WHERE b.status = 200]"))
    assert ids(rows) == [1, 3]
    rows = assert_ok(
        q5("SELECT a.id FROM a WHERE a.latency_ms <= everywise POCKET[SELECT c.slo_ms FROM c WHERE c.route = Uptree.a.route]")
    )
    assert ids(rows) == [1, 4]
    rows = assert_ok(q5("SELECT a.id FROM a WHERE a.latency_ms = EitherWise POCKET[SELECT c.slo_ms FROM c]"))
    assert ids(rows) == [2, 4]


def test_output_file_with_subquery(q5, tmp_path):
    out = tmp_path / "out.json"
    res = q5("SELECT a.id, POCKET(SELECT COUNT(*) FROM b) AS n FROM a WHERE a.id = 1", extra=["--output", str(out)])
    assert res.returncode == 0, res.stderr
    assert json.loads(out.read_text(encoding="utf-8")) == [{"a.id": 1, "n": 5}]


def test_deterministic_repeat(q5):
    sql = (
        "SELECT a.id, POCKET(SELECT UNIQUE(b.host) FROM b WHERE b.rid = UPTREE.a.req) AS hosts FROM a"
    )
    first = assert_ok(q5(sql))
    second = assert_ok(q5(sql))
    assert first == second
    assert first[0] == {"a.id": 1, "hosts": ["h1", "h2"]}


# ---------------------------------------------------------------- errors


def test_uptree_unknown_alias_is_semantic(q5):
    assert_error_code(
        q5("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.z.req]"),
        "E_SEMANTIC",
    )


def test_uptree_at_top_level_is_semantic(q5):
    assert_error_code(q5('SELECT a.id FROM a WHERE a.req = UPTREE.a.req'), "E_SEMANTIC")


def test_uptree_to_own_alias_only_is_semantic(q5):
    # b is only bound in the subquery itself, not in any enclosing query
    assert_error_code(
        q5("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.b.rid]"),
        "E_SEMANTIC",
    )


def test_subquery_unbound_source_is_error(q5):
    assert_error_code(q5("SELECT a.id, POCKET(SELECT COUNT(*) FROM z) AS n FROM a"), "E_SEMANTIC")


def test_inner_gloss_label_not_visible_outside(q5):
    assert_error_code(
        q5(
            "SELECT a.id, CANON.k, POCKET(SELECT COUNT(*) FROM b GLOSS { k := b.host }) AS n FROM a"
        ),
        "E_SEMANTIC",
    )


def test_table_subquery_multiple_columns_is_error(q5):
    assert_error_code(
        q5("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid, b.host FROM b]"),
        "E_SEMANTIC",
        "E_PARSE",
    )


def test_scalar_subquery_multiple_columns_is_error(q5):
    assert_error_code(
        q5("SELECT a.id, POCKET(SELECT b.rid, b.host FROM b) AS x FROM a"),
        "E_SEMANTIC",
        "E_PARSE",
    )


@pytest.mark.parametrize(
    "sql",
    [
        # table subquery used as a value
        "SELECT a.id, POCKET[SELECT b.rid FROM b] AS x FROM a",
        # unclosed pockets
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM b AS n FROM a",
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b",
        # mismatched brackets
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b)",
        # BEHOLDS needs a table subquery
        "SELECT a.id FROM a WHERE BEHOLDS a.req",
        "SELECT a.id FROM a WHERE BEHOLDS POCKET(SELECT COUNT(*) FROM b)",
        # AMONGST needs a table subquery
        'SELECT a.id FROM a WHERE a.req AMONGST "r1"',
        # EITHERWISE/EVERYWISE need an operator before them
        "SELECT a.id FROM a WHERE a.id EITHERWISE POCKET[SELECT c.slo_ms FROM c]",
        "SELECT a.id FROM a WHERE a.id EVERYWISE POCKET[SELECT c.slo_ms FROM c]",
        # empty subquery
        "SELECT a.id, POCKET() AS x FROM a",
        # malformed UPTREE
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a]",
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE]",
    ],
)
def test_malformed_subqueries_are_parse_errors(q5, sql):
    assert_error_code(q5(sql), "E_PARSE")


def test_error_inside_subquery_no_stdout(q5, tmp_path):
    out = tmp_path / "out.json"
    res = q5("SELECT a.id, POCKET(SELECT COUNT(*) FROM b GROUP BY b.rid, b.rid) AS n FROM a",
             extra=["--output", str(out)])
    assert_error(res)
    assert not out.exists()
