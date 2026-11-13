import json

import pytest

from conftest import assert_error, assert_ok, run_cli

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


def _write(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def abc(tmp_path):
    a = _write(tmp_path / "a.ndjson", A_LINES)
    b = _write(tmp_path / "b.ndjson", B_LINES)
    c = _write(tmp_path / "c.ndjson", C_LINES)

    def _q(sql, extra=None):
        args = ["--source", f"a={a}", "--source", f"b={b}", "--source", f"c={c}"]
        for alias, recs in (extra or {}).items():
            p = tmp_path / f"extra_{alias}.ndjson"
            _write(p, [r if isinstance(r, str) else json.dumps(r) for r in recs])
            args += ["--source", f"{alias}={p}"]
        return run_cli(args + ["--query", sql])

    return _q


def err_with(res, code):
    assert_error(res)
    assert code in res.stderr, res.stderr


def ids(out):
    return [r["a.id"] for r in out]


# ---------------------------------------------------------------- spec examples


def test_ex1_scalar_pocket_correlated_count(abc):
    out = assert_ok(
        abc("SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) AS b_count FROM a")
    )
    # The spec's printed output gives b_count=1 for id 4, but req "rX" has no
    # match in b, so COUNT(*) is 0; only the unambiguous rows are pinned here.
    assert [r["a.id"] for r in out] == [1, 2, 3, 4]
    assert [r["b_count"] for r in out[:3]] == [2, 2, 1]
    assert out[3]["b_count"] in (0, 1)
    assert [list(r.keys()) for r in out] == [["a.id", "b_count"]] * 4


def test_ex1_count_for_unmatched_is_zero_or_spec(abc):
    out = assert_ok(
        abc("SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) AS n FROM a WHERE a.id <= 3")
    )
    assert out == [{"a.id": 1, "n": 2}, {"a.id": 2, "n": 2}, {"a.id": 3, "n": 1}]


def test_ex2_beholds_correlated(abc):
    out = assert_ok(
        abc(
            "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b "
            "WHERE b.rid = UPTREE.a.req AND b.status >= 500]"
        )
    )
    assert out == [{"a.id": 1}, {"a.id": 2}]


def test_ex3_everywise(abc):
    out = assert_ok(
        abc(
            "SELECT a.id FROM a WHERE a.latency_ms <= EVERYWISE "
            "POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
        )
    )
    assert out == [{"a.id": 1}, {"a.id": 4}]


def test_ex4_gloss_scope_inside_subquery(abc):
    out = assert_ok(
        abc(
            "SELECT a.id,\n"
            "       POCKET(SELECT COUNT(*) FROM b\n"
            "              GLOSS { req_key := UPTREE.a.req }\n"
            "              WHERE b.rid = CANON.req_key) AS n\n"
            "FROM a WHERE a.id <= 3"
        )
    )
    assert out == [{"a.id": 1, "n": 2}, {"a.id": 2, "n": 2}, {"a.id": 3, "n": 1}]


# ---------------------------------------------------------------- AMONGST


def test_amongst_uncorrelated(abc):
    out = assert_ok(abc("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b]"))
    assert ids(out) == [1, 2, 3]


def test_amongst_with_inner_filter(abc):
    out = assert_ok(
        abc("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 200]")
    )
    assert ids(out) == [1, 3]


def test_amongst_empty_set_is_false(abc):
    out = assert_ok(
        abc("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 999]")
    )
    assert out == []


def test_amongst_deep_equality_and_null(abc):
    extra = {"d": [{"t": ["x", "y"]}, {"t": None}, {"t": ["y", "x"]}]}
    out = assert_ok(abc("SELECT a.id FROM a WHERE a.tags AMONGST POCKET[SELECT d.t FROM d]", extra))
    assert ids(out) == [1, 2, 3]


def test_amongst_deep_equality_objects(abc):
    extra = {
        "o": [{"id": 1, "m": {"k": {"a": 1, "b": [1, 2]}}}, {"id": 2, "m": {"k": 1}}, {"id": 3, "m": {"k": [1]}}],
        "p": [{"v": {"b": [1, 2], "a": 1}}, {"v": [1]}],
    }
    res = abc("SELECT o.id FROM o WHERE o.m.k AMONGST POCKET[SELECT p.v FROM p]", extra)
    assert assert_ok(res) == [{"o.id": 1}, {"o.id": 3}]


def test_amongst_with_group_by_subquery(abc):
    out = assert_ok(
        abc("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b GROUP BY b.rid]")
    )
    assert ids(out) == [1, 2, 3]


def test_amongst_combined_with_and_or(abc):
    out = assert_ok(
        abc(
            "SELECT a.id FROM a WHERE a.route = \"/c\" OR "
            "a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 404] AND a.latency_ms > 5"
        )
    )
    assert ids(out) == [2, 4]


# ---------------------------------------------------------------- EITHERWISE / EVERYWISE


def test_eitherwise_correlated(abc):
    out = assert_ok(
        abc(
            "SELECT a.id FROM a WHERE a.latency_ms > EITHERWISE "
            "POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
        )
    )
    # id 4 has an empty set -> false
    assert ids(out) == [2, 3]


def test_eitherwise_empty_is_false(abc):
    out = assert_ok(
        abc("SELECT a.id FROM a WHERE a.latency_ms != EITHERWISE POCKET[SELECT c.slo_ms FROM c WHERE c.limit > 1000]")
    )
    assert out == []


def test_everywise_empty_is_true(abc):
    out = assert_ok(
        abc("SELECT a.id FROM a WHERE a.latency_ms = EVERYWISE POCKET[SELECT c.slo_ms FROM c WHERE c.limit > 1000]")
    )
    assert ids(out) == [1, 2, 3, 4]


def test_eitherwise_equals(abc):
    out = assert_ok(
        abc("SELECT a.id FROM a WHERE a.latency_ms = EITHERWISE POCKET[SELECT c.slo_ms FROM c]")
    )
    assert ids(out) == [2, 4]


def test_everywise_string_lexicographic(abc):
    out = assert_ok(abc("SELECT a.id FROM a WHERE a.req <= EVERYWISE POCKET[SELECT b.rid FROM b]"))
    assert ids(out) == [1]


def test_eitherwise_string_lexicographic(abc):
    out = assert_ok(abc("SELECT a.id FROM a WHERE a.req > EITHERWISE POCKET[SELECT b.rid FROM b]"))
    assert ids(out) == [2, 3, 4]


def test_everywise_not_equal(abc):
    out = assert_ok(
        abc("SELECT a.id FROM a WHERE a.req != EVERYWISE POCKET[SELECT b.rid FROM b WHERE b.status >= 500]")
    )
    assert ids(out) == [3, 4]


# ---------------------------------------------------------------- BEHOLDS


def test_beholds_uncorrelated_nonempty_keeps_all(abc):
    out = assert_ok(abc("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT c.route FROM c]"))
    assert ids(out) == [1, 2, 3, 4]


def test_beholds_uncorrelated_empty_keeps_none(abc):
    out = assert_ok(abc("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT c.route FROM c WHERE c.limit > 999]"))
    assert out == []


def test_beholds_counts_null_values(abc):
    # a row whose selected value is null still makes the set non-empty
    out = assert_ok(
        abc("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT c.missing FROM c WHERE c.route = UPTREE.a.route]")
    )
    assert ids(out) == [1, 2, 3]


def test_beholds_with_and(abc):
    out = assert_ok(
        abc(
            "SELECT a.id FROM a WHERE a.latency_ms >= 20 AND "
            "BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req]"
        )
    )
    assert ids(out) == [2, 3]


# ---------------------------------------------------------------- scalar POCKET


def test_scalar_in_where_uncorrelated(abc):
    out = assert_ok(abc("SELECT a.id FROM a WHERE a.latency_ms > POCKET(SELECT MAX(c.slo_ms) FROM c)"))
    assert ids(out) == [3]


def test_scalar_on_left_side_of_predicate(abc):
    out = assert_ok(
        abc("SELECT a.id FROM a WHERE POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) = 2")
    )
    assert ids(out) == [1, 2]


def test_scalar_compared_to_scalar(abc):
    out = assert_ok(
        abc(
            "SELECT a.id FROM a WHERE POCKET(SELECT MIN(c.slo_ms) FROM c) < "
            "POCKET(SELECT MAX(b.p95) FROM b WHERE b.rid = UPTREE.a.req)"
        )
    )
    # MIN(slo)=15; max p95 per req: r1=18, r2=35, r3=40, rX=null
    assert ids(out) == [1, 2, 3]


def test_scalar_zero_rows_yields_null(abc):
    out = assert_ok(
        abc(
            "SELECT a.id, POCKET(SELECT c.limit FROM c WHERE c.route = UPTREE.a.route AND c.slo_ms = 15) AS lim "
            "FROM a"
        )
    )
    assert out == [
        {"a.id": 1, "lim": None},
        {"a.id": 2, "lim": 60},
        {"a.id": 3, "lim": None},
        {"a.id": 4, "lim": None},
    ]


def test_scalar_correlated_sum(abc):
    out = assert_ok(
        abc("SELECT a.id, POCKET(SELECT SUM(b.p95) FROM b WHERE b.rid = UPTREE.a.req) AS s FROM a WHERE a.id <= 3")
    )
    assert out == [{"a.id": 1, "s": 30}, {"a.id": 2, "s": 60}, {"a.id": 3, "s": 40}]


def test_scalar_without_alias_uses_query_text_as_key(abc):
    out = assert_ok(abc("SELECT a.id, POCKET(SELECT COUNT(*) FROM c) FROM a WHERE a.id = 1"))
    assert len(out) == 1
    keys = list(out[0].keys())
    assert len(keys) == 2 and keys[0] == "a.id"
    assert "SELECT COUNT(*) FROM c" in keys[1]
    assert out[0][keys[1]] == 3


def test_scalar_select_key_order(abc):
    out = assert_ok(
        abc("SELECT POCKET(SELECT COUNT(*) FROM c) AS n, a.id FROM a WHERE a.id <= 2")
    )
    assert [list(r.keys()) for r in out] == [["n", "a.id"]] * 2
    assert out == [{"n": 3, "a.id": 1}, {"n": 3, "a.id": 2}]


def test_scalar_multiple_rows_is_error(abc):
    assert_error(abc("SELECT a.id, POCKET(SELECT b.rid FROM b) AS x FROM a"))


def test_scalar_multiple_columns_is_error(abc):
    assert_error(abc("SELECT a.id, POCKET(SELECT COUNT(*), MAX(c.slo_ms) FROM c) AS x FROM a"))


# ---------------------------------------------------------------- nesting & correlation


def test_two_level_correlation(abc):
    out = assert_ok(
        abc(
            "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req AND "
            "BEHOLDS POCKET[SELECT c.route FROM c WHERE c.route = UPTREE.a.route AND c.slo_ms > UPTREE.b.p95]]"
        )
    )
    assert ids(out) == [1]


def test_scalar_nested_in_scalar(abc):
    # UPTREE.a resolves through two levels of nesting to the outermost query
    out = assert_ok(
        abc(
            "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.p95 < "
            "POCKET(SELECT MAX(c.slo_ms) FROM c WHERE c.route = UPTREE.a.route)) AS n FROM a WHERE a.id <= 3"
        )
    )
    # max slo: /a -> 25, /b -> 15; p95 values 12,18,25,35,40
    assert out == [{"a.id": 1, "n": 2}, {"a.id": 2, "n": 1}, {"a.id": 3, "n": 2}]


def test_uptree_nested_path(abc):
    extra = {
        "n": [{"k": 1, "meta": {"req": {"id": "r2"}}}, {"k": 2, "meta": {"req": {"id": "zz"}}}, {"k": 3}],
    }
    out = assert_ok(
        abc("SELECT n.k, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.n.meta.req.id) AS c FROM n", extra)
    )
    assert out == [{"n.k": 1, "c": 2}, {"n.k": 2, "c": 0}, {"n.k": 3, "c": 0}]


def test_uptree_in_select_of_subquery(abc):
    out = assert_ok(
        abc(
            "SELECT a.id FROM a WHERE a.route AMONGST "
            "POCKET[SELECT UPTREE.a.route FROM c WHERE c.slo_ms > UPTREE.a.latency_ms]"
        )
    )
    # set is non-empty (and equal to a.route) iff some c.slo_ms > latency
    assert ids(out) == [1, 2, 4]


def test_subquery_with_conflate(abc):
    out = assert_ok(
        abc(
            "SELECT c.route, c.limit FROM c WHERE c.route AMONGST "
            "POCKET[SELECT a.route FROM a WHERE a.latency_ms >= 20 CONFLATE INTERSECTING b UPON a.req = b.rid]"
        )
    )
    assert out == [
        {"c.route": "/a", "c.limit": 120},
        {"c.route": "/b", "c.limit": 60},
        {"c.route": "/a", "c.limit": 80},
    ]


def test_subquery_gloss_with_inner_candidates(abc):
    out = assert_ok(
        abc(
            "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT CANON.k FROM b "
            "GLOSS { k := b.missing | b.rid } WHERE CANON.k = UPTREE.a.req]"
        )
    )
    assert ids(out) == [1, 2, 3]


def test_outer_query_with_conflate_and_subquery(abc):
    out = assert_ok(
        abc(
            "SELECT a.id, b.host FROM a WHERE a.route AMONGST POCKET[SELECT c.route FROM c WHERE c.limit >= 100] "
            "CONFLATE INTERSECTING b UPON a.req = b.rid"
        )
    )
    assert out == [
        {"a.id": 1, "b.host": "h1"},
        {"a.id": 1, "b.host": "h2"},
        {"a.id": 3, "b.host": "h4"},
    ]


def test_outer_group_by_with_subquery_filter(abc):
    out = assert_ok(
        abc(
            "SELECT a.route, COUNT(*) AS n FROM a "
            "WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req] GROUP BY a.route"
        )
    )
    assert out == [{"a.route": "/a", "n": 2}, {"a.route": "/b", "n": 1}]


def test_keywords_case_insensitive(abc):
    out = assert_ok(
        abc(
            "select a.id from a where beholds pocket[select b.rid from b where b.rid = uptree.a.req "
            "and b.status >= 500] and a.latency_ms <= everywise pocket[select c.slo_ms from c]"
        )
    )
    assert ids(out) == [1]


def test_amongst_and_eitherwise_lowercase(abc):
    out = assert_ok(
        abc(
            "SELECT a.id FROM a WHERE a.req amongst POCKET[SELECT b.rid FROM b] "
            "AND a.latency_ms >= eitherwise POCKET[SELECT c.slo_ms FROM c]"
        )
    )
    assert ids(out) == [2, 3]


def test_deterministic_repeated_runs(abc):
    sql = (
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req AND b.status >= 400) AS bad "
        "FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b]"
    )
    first = abc(sql)
    second = abc(sql)
    assert first.returncode == 0, first.stderr
    assert first.stdout == second.stdout
    assert json.loads(first.stdout) == [
        {"a.id": 1, "bad": 1},
        {"a.id": 2, "bad": 2},
        {"a.id": 3, "bad": 0},
    ]


def test_subquery_output_file(abc, tmp_path):
    out_path = tmp_path / "out.json"
    a = tmp_path / "a.ndjson"
    b = tmp_path / "b.ndjson"
    abc("SELECT a.id FROM a")  # materialize sources
    res = run_cli(
        [
            "--source", f"a={a}", "--source", f"b={b}",
            "--query", "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req]",
            "--output", str(out_path),
        ]
    )
    assert res.returncode == 0, res.stderr
    assert json.loads(out_path.read_text(encoding="utf-8")) == [{"a.id": 1}, {"a.id": 2}, {"a.id": 3}]


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.id FROM a WHERE BEHOLDS POCKET(SELECT b.rid FROM b)",
        "SELECT a.id FROM a WHERE a.req AMONGST POCKET(SELECT b.rid FROM b)",
        "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b",
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM b AS n FROM a",
        "SELECT a.id, POCKET[SELECT b.rid FROM b] AS x FROM a",
        "SELECT a.id FROM a WHERE a.latency_ms <= EVERYWISE 5",
        "SELECT a.id FROM a WHERE a.latency_ms EITHERWISE POCKET[SELECT c.slo_ms FROM c]",
        "SELECT a.id FROM a WHERE BEHOLDS",
        "SELECT a.id FROM a WHERE a.id = POCKET()",
        "SELECT a.id FROM a WHERE a.id = POCKET(a.id)",
        "SELECT a.id FROM a WHERE a.req = UPTREE",
        "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE]",
    ],
)
def test_parse_errors(abc, sql):
    err_with(abc(sql), "E_PARSE")


def test_uptree_unbound_alias_semantic(abc):
    err_with(
        abc("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.zz.req]"),
        "E_SEMANTIC",
    )


def test_uptree_at_top_level_semantic(abc):
    err_with(abc("SELECT a.id FROM a WHERE a.req = UPTREE.a.req"), "E_SEMANTIC")


def test_uptree_to_own_alias_only_semantic(abc):
    # b is bound only in the subquery itself, not in an enclosing query
    err_with(
        abc("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.b.rid]"),
        "E_SEMANTIC",
    )


def test_subquery_gloss_label_not_visible_outside(abc):
    err_with(
        abc(
            "SELECT a.id, CANON.k FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b "
            "GLOSS { k := b.rid } WHERE CANON.k = UPTREE.a.req]"
        ),
        "E_SEMANTIC",
    )


def test_subquery_undeclared_canon(abc):
    err_with(abc("SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE CANON.nope = 1) AS n FROM a"), "E_SEMANTIC")


def test_table_subquery_multiple_columns_is_error(abc):
    assert_error(abc("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid, b.host FROM b]"))


def test_subquery_unknown_source_is_error(abc):
    assert_error(abc("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT zz.x FROM zz]"))


def test_subquery_unqualified_field_semantic(abc):
    err_with(abc("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT a.req FROM b]"), "E_SEMANTIC")


def test_strict_conflict_inside_subquery_runtime(abc):
    extra = {"s": [{"x": 1, "y": 2}]}
    err_with(
        abc("SELECT a.id, POCKET(SELECT CANON.v FROM s GLOSS STRICT { v := s.x | s.y }) AS v FROM a", extra),
        "E_RUNTIME",
    )
