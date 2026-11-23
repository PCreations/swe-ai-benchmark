"""Part 5: nested queries (POCKET), BEHOLDS/AMONGST/EITHERWISE/EVERYWISE, UPTREE."""
import json
from pathlib import Path

import pytest

from conftest import assert_error, assert_ok, run_logql

DATA = Path(__file__).resolve().parent / "pocket"
A = DATA / "a.ndjson"
B = DATA / "b.ndjson"
C = DATA / "c.ndjson"
V = DATA / "v.ndjson"

ABC = ["--source", f"a={A}", "--source", f"b={B}", "--source", f"c={C}"]
ABCV = ABC + ["--source", f"v={V}"]


def q(sql, sources=None):
    return run_logql(*(ABC if sources is None else sources), "--query", sql)


def ids(data):
    return [row["a.id"] for row in data]


def keys_in_order(stdout):
    return json.loads(stdout, object_pairs_hook=lambda kv: [k for k, _ in kv])


def assert_code(res, code):
    err = assert_error(res)
    assert code in res.stderr, res.stderr
    return err


# ---------------------------------------------------------------- spec examples


def test_example1_scalar_pocket_correlated_count():
    res = q(
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) AS b_count "
        "FROM a"
    )
    data = assert_ok(res)
    assert ids(data) == [1, 2, 3, 4]
    assert data[:3] == [
        {"a.id": 1, "b_count": 2},
        {"a.id": 2, "b_count": 2},
        {"a.id": 3, "b_count": 1},
    ]
    assert keys_in_order(res.stdout)[3] == ["a.id", "b_count"]


def test_example2_beholds_correlated():
    data = assert_ok(q(
        "SELECT a.id FROM a "
        "WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req AND b.status >= 500]"
    ))
    assert data == [{"a.id": 1}, {"a.id": 2}]


def test_example3_everywise():
    data = assert_ok(q(
        "SELECT a.id FROM a "
        "WHERE a.latency_ms <= EVERYWISE POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
    ))
    assert data == [{"a.id": 1}, {"a.id": 4}]


def test_example4_gloss_inside_subquery():
    res = q(
        "SELECT a.id,\n"
        "       POCKET(SELECT COUNT(*) FROM b\n"
        "              GLOSS { req_key := UPTREE.a.req }\n"
        "              WHERE b.rid = CANON.req_key) AS n\n"
        "FROM a"
    )
    data = assert_ok(res)
    assert ids(data) == [1, 2, 3, 4]
    assert data[:3] == [
        {"a.id": 1, "n": 2},
        {"a.id": 2, "n": 2},
        {"a.id": 3, "n": 1},
    ]


# ---------------------------------------------------------------- AMONGST


def test_amongst_uncorrelated():
    data = assert_ok(q("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b]"))
    assert ids(data) == [1, 2, 3]


def test_amongst_with_filtered_subquery():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 200]"
    ))
    assert ids(data) == [1, 3]


def test_amongst_null_equals_null():
    data = assert_ok(q("SELECT a.id FROM a WHERE a.bytes AMONGST POCKET[SELECT v.v FROM v]", ABCV))
    assert ids(data) == [2]


def test_amongst_deep_structural_equality_arrays():
    data = assert_ok(q("SELECT a.id FROM a WHERE a.tags AMONGST POCKET[SELECT v.v FROM v]", ABCV))
    # ids 1,2 have ["x","y"]; id 3 has null which equals the null in v
    assert ids(data) == [1, 2, 3]


def test_amongst_strings_from_other_source():
    data = assert_ok(q("SELECT a.id FROM a WHERE a.user AMONGST POCKET[SELECT v.v FROM v]", ABCV))
    assert ids(data) == [3]


def test_amongst_empty_set_is_false():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 999]"
    ))
    assert data == []


def test_amongst_with_group_by_subquery():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.route AMONGST POCKET[SELECT c.route FROM c GROUP BY c.route]"
    ))
    assert ids(data) == [1, 2, 3]


def test_amongst_type_mismatch_does_not_match(tmp_path):
    p = tmp_path / "n.ndjson"
    p.write_text('{"v":"1"}\n{"v":"2"}\n', encoding="utf-8")
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.id AMONGST POCKET[SELECT n.v FROM n]",
        ABC + ["--source", f"n={p}"],
    ))
    assert data == []


# ---------------------------------------------------------------- BEHOLDS


def test_beholds_uncorrelated_nonempty_keeps_all():
    data = assert_ok(q("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT c.route FROM c]"))
    assert ids(data) == [1, 2, 3, 4]


def test_beholds_uncorrelated_empty_keeps_none():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT c.route FROM c WHERE c.slo_ms > 1000]"
    ))
    assert data == []


def test_beholds_combined_with_and_or():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.id = 4 OR "
        "(BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req AND b.status = 200] "
        "AND a.latency_ms > 10)"
    ))
    assert ids(data) == [3, 4]


# ---------------------------------------------------------------- EITHERWISE / EVERYWISE


def test_eitherwise_correlated_and_empty_is_false():
    data = assert_ok(q(
        "SELECT a.id FROM a "
        "WHERE a.latency_ms < EITHERWISE POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
    ))
    # id 4 has route /c -> empty set -> false
    assert ids(data) == [1]


def test_eitherwise_greater_than():
    data = assert_ok(q(
        "SELECT a.id FROM a "
        "WHERE a.latency_ms > EITHERWISE POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
    ))
    # id1: 10 > 20/25 no; id2: 20 > 15 yes; id3: 30 > 20 yes; id4: empty -> false
    assert ids(data) == [2, 3]


def test_eitherwise_equality():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.latency_ms = EITHERWISE POCKET[SELECT c.slo_ms FROM c]"
    ))
    assert ids(data) == [2, 4]


def test_everywise_not_equal():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.latency_ms != EVERYWISE POCKET[SELECT c.slo_ms FROM c]"
    ))
    assert ids(data) == [1, 3]


def test_everywise_empty_is_true_uncorrelated():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.latency_ms > EVERYWISE POCKET[SELECT c.slo_ms FROM c WHERE c.limit > 1000]"
    ))
    assert ids(data) == [1, 2, 3, 4]


def test_eitherwise_empty_is_false_uncorrelated():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.latency_ms < EITHERWISE POCKET[SELECT c.slo_ms FROM c WHERE c.limit > 1000]"
    ))
    assert data == []


def test_everywise_strings_lexicographic():
    data = assert_ok(q(
        'SELECT a.id FROM a WHERE a.route < EVERYWISE POCKET[SELECT c.route FROM c WHERE c.route != "/a"]'
    ))
    assert ids(data) == [1, 3]


def test_eitherwise_and_everywise_strings_lexicographic():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.route >= EITHERWISE POCKET[SELECT c.route FROM c]"
    ))
    assert ids(data) == [1, 2, 3, 4]
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.route > EVERYWISE POCKET[SELECT c.route FROM c]"
    ))
    assert ids(data) == [4]


# ---------------------------------------------------------------- scalar POCKET


def test_scalar_pocket_in_where_right_side():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.latency_ms > POCKET(SELECT MIN(c.slo_ms) FROM c)"
    ))
    assert ids(data) == [2, 3]


def test_scalar_pocket_in_where_left_side_correlated():
    data = assert_ok(q(
        "SELECT a.id FROM a "
        "WHERE POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) >= 2"
    ))
    assert ids(data) == [1, 2]


def test_scalar_pocket_compared_with_scalar_pocket():
    data = assert_ok(q(
        "SELECT a.id FROM a "
        "WHERE POCKET(SELECT MAX(b.p95) FROM b WHERE b.rid = UPTREE.a.req) > "
        "POCKET(SELECT MIN(c.slo_ms) FROM c)"
    ))
    # max p95: r1=18, r2=35, r3=40, rX=null; min slo=15
    assert ids(data) == [1, 2, 3]


def test_scalar_pocket_correlated_max_in_select():
    data = assert_ok(q(
        "SELECT a.id, POCKET(SELECT MAX(b.p95) FROM b WHERE b.rid = UPTREE.a.req) AS mx FROM a"
    ))
    assert data == [
        {"a.id": 1, "mx": 18},
        {"a.id": 2, "mx": 35},
        {"a.id": 3, "mx": 40},
        {"a.id": 4, "mx": None},
    ]


def test_scalar_pocket_uncorrelated_in_select():
    data = assert_ok(q(
        "SELECT a.id, POCKET(SELECT SUM(c.limit) FROM c) AS total FROM a"
    ))
    assert data == [{"a.id": i, "total": 260} for i in (1, 2, 3, 4)]


def test_scalar_pocket_null_equals_null():
    data = assert_ok(q(
        'SELECT a.id FROM a WHERE a.bytes = POCKET(SELECT MIN(b.p95) FROM b WHERE b.rid = "none")'
    ))
    assert ids(data) == [2]


def test_scalar_pocket_same_alias_inside_binds_inner():
    data = assert_ok(q("SELECT a.id FROM a WHERE a.id = POCKET(SELECT MAX(a.id) FROM a)"))
    assert ids(data) == [4]


def test_scalar_pocket_without_as_uses_query_text_as_key():
    inner = "SELECT COUNT(*) FROM c"
    res = q(f"SELECT a.id, POCKET({inner}) FROM a WHERE a.id = 1")
    data = assert_ok(res)
    assert len(data) == 1
    row = data[0]
    assert row["a.id"] == 1
    other = [k for k in row if k != "a.id"]
    assert len(other) == 1
    assert other[0] in (inner, f"POCKET({inner})")
    assert row[other[0]] == 3


def test_select_key_order_with_pocket():
    res = q(
        "SELECT POCKET(SELECT COUNT(*) FROM c) AS n, a.id, a.route FROM a WHERE a.id = 2"
    )
    assert assert_ok(res) == [{"n": 3, "a.id": 2, "a.route": "/b"}]
    assert keys_in_order(res.stdout) == [["n", "a.id", "a.route"]]


def test_scalar_pocket_in_where_with_outer_group_by():
    data = assert_ok(q(
        "SELECT a.route, COUNT(*) AS n FROM a "
        "WHERE a.latency_ms < POCKET(SELECT MAX(c.slo_ms) FROM c) GROUP BY a.route"
    ))
    # max slo = 25 -> ids 1 (/a), 2 (/b), 4 (/c)
    assert sorted(data, key=lambda r: r["a.route"]) == [
        {"a.route": "/a", "n": 1},
        {"a.route": "/b", "n": 1},
        {"a.route": "/c", "n": 1},
    ]


# ---------------------------------------------------------------- UPTREE / nesting


def test_two_level_nesting_with_uptree_to_outermost_and_middle():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT c.route FROM c "
        "WHERE c.route = UPTREE.a.route AND BEHOLDS POCKET[SELECT b.rid FROM b "
        "WHERE b.rid = UPTREE.a.req AND b.p95 > UPTREE.c.slo_ms]]"
    ))
    assert ids(data) == [2, 3]


def test_uptree_resolves_to_nearest_enclosing_same_alias():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT a.id FROM a "
        "WHERE a.latency_ms > UPTREE.a.latency_ms]"
    ))
    # latencies 10,20,30,15 -> only 30 has nothing larger
    assert ids(data) == [1, 2, 4]


def test_uptree_on_left_side_of_predicate():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b "
        "WHERE UPTREE.a.req = b.rid AND UPTREE.a.latency_ms >= b.p95]"
    ))
    # id1: 10 >= 12/18 no; id2: 20 >= 25/35 no; id3: 30 >= 40 no
    assert data == []


def test_subquery_inside_conflated_outer_query():
    data = assert_ok(q(
        "SELECT a.id, b.status FROM a "
        "WHERE a.route AMONGST POCKET[SELECT c.route FROM c] "
        "CONFLATE b UPON a.req = b.rid"
    ))
    assert data == [
        {"a.id": 1, "b.status": 200},
        {"a.id": 1, "b.status": 500},
        {"a.id": 2, "b.status": 404},
        {"a.id": 2, "b.status": 503},
        {"a.id": 3, "b.status": 200},
    ]


def test_conflate_inside_subquery():
    data = assert_ok(q(
        "SELECT c.route, c.slo_ms, "
        "POCKET(SELECT COUNT(*) FROM a WHERE a.route = UPTREE.c.route "
        "CONFLATE b UPON a.req = b.rid) AS n FROM c"
    ))
    assert data == [
        {"c.route": "/a", "c.slo_ms": 20, "n": 3},
        {"c.route": "/b", "c.slo_ms": 15, "n": 2},
        {"c.route": "/a", "c.slo_ms": 25, "n": 3},
    ]


def test_lowercase_keywords():
    data = assert_ok(q(
        "select a.id from a where a.req amongst pocket[select b.rid from b where b.status = 200] "
        "and beholds pocket[select c.route from c where c.route = uptree.a.route]"
    ))
    assert ids(data) == [1, 3]


def test_output_file_with_subquery(tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(*ABC, "--output", out, "--query",
                    "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status >= 500]")
    assert res.returncode == 0, res.stderr
    assert res.stdout == ""
    assert json.loads(out.read_text(encoding="utf-8")) == [{"a.id": 1}, {"a.id": 2}]


def test_deterministic_output():
    sql = (
        "SELECT a.id, POCKET(SELECT MAX(b.p95) FROM b WHERE b.rid = UPTREE.a.req) AS mx FROM a "
        "WHERE a.latency_ms <= EVERYWISE POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
    )
    r1, r2 = q(sql), q(sql)
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout == r2.stdout
    assert json.loads(r1.stdout) == [{"a.id": 1, "mx": 18}, {"a.id": 4, "mx": None}]


# ---------------------------------------------------------------- errors


def test_gloss_label_in_subquery_not_visible_outside():
    res = q(
        "SELECT a.id, CANON.req_key FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b "
        "GLOSS { req_key := UPTREE.a.req } WHERE b.rid = CANON.req_key]"
    )
    assert_code(res, "E_SEMANTIC")


def test_uptree_unknown_alias_is_semantic():
    res = q("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.zz.req]")
    assert_code(res, "E_SEMANTIC")


def test_uptree_at_top_level_is_error():
    assert_error(q("SELECT a.id FROM a WHERE a.req = UPTREE.a.req"))


def test_uptree_to_alias_not_in_enclosing_scope_is_error():
    # c is bound as a source but is not an alias of any enclosing query
    assert_error(q(
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.p95 = UPTREE.c.slo_ms]"
    ))


def test_subquery_from_unbound_alias_is_error():
    assert_error(q("SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT z.x FROM z]"))


def test_table_subquery_with_multiple_columns_is_error():
    assert_error(q("SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid, b.host FROM b]"))


def test_inner_alias_not_visible_to_outer_query():
    assert_code(q(
        "SELECT a.id, b.rid FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b]"
    ), "E_SEMANTIC")


@pytest.mark.parametrize("sql", [
    # table subquery used as a scalar value
    "SELECT a.id, POCKET[SELECT b.rid FROM b] AS x FROM a",
    # unclosed scalar subquery
    "SELECT a.id, POCKET(SELECT COUNT(*) FROM b AS n FROM a",
    # unclosed table subquery
    "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b",
    # mismatched brackets
    "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b)",
    # BEHOLDS without a table subquery
    "SELECT a.id FROM a WHERE BEHOLDS a.req",
    # AMONGST requires a table subquery
    "SELECT a.id FROM a WHERE a.req AMONGST a.req",
    # EITHERWISE without operator
    "SELECT a.id FROM a WHERE a.id EITHERWISE POCKET[SELECT c.slo_ms FROM c]",
    # EVERYWISE without subquery
    "SELECT a.id FROM a WHERE a.id < EVERYWISE",
    # empty subquery
    "SELECT a.id FROM a WHERE BEHOLDS POCKET[]",
    # UPTREE without field
    "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a]",
    # POCKET without brackets
    "SELECT a.id FROM a WHERE a.id = POCKET SELECT COUNT(*) FROM c",
])
def test_malformed_subqueries_are_parse_errors(sql):
    assert_code(q(sql), "E_PARSE")
