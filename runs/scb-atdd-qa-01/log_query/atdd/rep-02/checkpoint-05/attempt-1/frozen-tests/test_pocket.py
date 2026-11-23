"""Part 5: nested queries (POCKET), BEHOLDS/AMONGST/EITHERWISE/EVERYWISE, UPTREE correlation."""
import json
from pathlib import Path

import pytest

from conftest import assert_error, assert_ok, run_logql

DATA = Path(__file__).resolve().parent / "pocket"
A = DATA / "a.ndjson"
B = DATA / "b.ndjson"
C = DATA / "c.ndjson"
ABC = ["--source", f"a={A}", "--source", f"b={B}", "--source", f"c={C}"]


def q(sql, sources=None):
    return run_logql(*(ABC if sources is None else sources), "--query", sql)


def ids(data):
    return [row["a.id"] for row in data]


def write(tmp_path, name, rows):
    p = tmp_path / name
    p.write_text(
        "\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )
    return p


def assert_code(res, code):
    err = assert_error(res)
    assert len(res.stderr.strip().splitlines()) == 1, res.stderr
    assert isinstance(err, dict), res.stderr
    assert err.get("code") == code, res.stderr
    assert isinstance(err.get("error"), str), res.stderr
    assert err["error"].startswith("LOGQL_ERROR: "), res.stderr
    return err


# ---------------------------------------------------------------- spec examples


def test_example1_scalar_pocket_correlated_count():
    data = assert_ok(q(
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) AS b_count "
        "FROM a"
    ))
    assert data == [
        {"a.id": 1, "b_count": 2},
        {"a.id": 2, "b_count": 2},
        {"a.id": 3, "b_count": 1},
        {"a.id": 4, "b_count": 1},
    ]


def test_example2_beholds_with_correlation():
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


def test_example4_gloss_scope_inside_subquery():
    data = assert_ok(q(
        "SELECT a.id, "
        "POCKET(SELECT COUNT(*) FROM b "
        "GLOSS { req_key := UPTREE.a.req } "
        "WHERE b.rid = CANON.req_key) AS n "
        "FROM a"
    ))
    assert data == [
        {"a.id": 1, "n": 2},
        {"a.id": 2, "n": 2},
        {"a.id": 3, "n": 1},
        {"a.id": 4, "n": 1},
    ]


# ---------------------------------------------------------------- predicates


def test_amongst_uncorrelated():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 200]"
    ))
    assert ids(data) == [1, 3]


def test_amongst_deep_structural_equality_and_null(tmp_path):
    d = write(tmp_path, "d.ndjson", [{"t": ["x", "y"]}, {"t": None}, {"t": ["y", "x"]}])
    data = assert_ok(run_logql(
        "--source", f"a={A}", "--source", f"d={d}",
        "--query", "SELECT a.id FROM a WHERE a.tags AMONGST POCKET[SELECT d.t FROM d]",
    ))
    assert ids(data) == [1, 2, 3]


def test_amongst_empty_set_is_false():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 999]"
    ))
    assert data == []


def test_amongst_combined_with_or_and_and():
    data = assert_ok(q(
        "SELECT a.id FROM a "
        "WHERE a.id = 4 OR a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 200] "
        "AND a.route = \"/a\""
    ))
    assert ids(data) == [1, 3, 4]


def test_eitherwise_correlated_and_empty_set_false():
    # id4 has no matching c rows -> EITHERWISE over empty set is false
    data = assert_ok(q(
        "SELECT a.id FROM a "
        "WHERE a.latency_ms < EITHERWISE POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
    ))
    assert ids(data) == [1]


def test_eitherwise_equality():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.route = EITHERWISE POCKET[SELECT c.route FROM c]"
    ))
    assert ids(data) == [1, 2, 3]


def test_eitherwise_strings_are_lexicographic():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.route < EITHERWISE POCKET[SELECT c.route FROM c]"
    ))
    assert ids(data) == [1, 3]


def test_everywise_not_equal():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.req != EVERYWISE POCKET[SELECT b.rid FROM b]"
    ))
    assert ids(data) == [4]


def test_everywise_empty_set_is_true():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.latency_ms > EVERYWISE POCKET[SELECT c.slo_ms FROM c WHERE c.slo_ms > 1000]"
    ))
    assert ids(data) == [1, 2, 3, 4]


def test_beholds_uncorrelated_empty_and_nonempty():
    empty = assert_ok(q(
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.status = 999]"
    ))
    assert empty == []
    full = assert_ok(q(
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.status = 404]"
    ))
    assert ids(full) == [1, 2, 3, 4]


def test_beholds_in_parentheses_with_or():
    data = assert_ok(q(
        "SELECT a.id FROM a "
        "WHERE (BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req AND b.status = 404]) "
        "OR a.id = 3"
    ))
    assert ids(data) == [2, 3]


def test_table_subquery_with_group_by():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b GROUP BY b.rid]"
    ))
    assert ids(data) == [1, 2, 3]


# ---------------------------------------------------------------- scalar subqueries


def test_scalar_subquery_in_where_uncorrelated():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE a.latency_ms > POCKET(SELECT MIN(c.slo_ms) FROM c)"
    ))
    assert ids(data) == [2, 3]


def test_scalar_subquery_on_left_side_of_predicate():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE POCKET(SELECT MIN(c.slo_ms) FROM c) < a.latency_ms"
    ))
    assert ids(data) == [2, 3]


def test_scalar_subquery_in_where_correlated_null_when_no_rows():
    # id4: MIN over empty set is null, comparison with null is false
    data = assert_ok(q(
        "SELECT a.id FROM a "
        "WHERE a.latency_ms <= POCKET(SELECT MIN(c.slo_ms) FROM c WHERE c.route = UPTREE.a.route)"
    ))
    assert ids(data) == [1]


def test_scalar_subquery_max_correlated_in_select():
    data = assert_ok(q(
        "SELECT a.id, POCKET(SELECT MAX(b.status) FROM b WHERE b.rid = UPTREE.a.req) AS worst FROM a"
    ))
    assert data == [
        {"a.id": 1, "worst": 500},
        {"a.id": 2, "worst": 503},
        {"a.id": 3, "worst": 200},
        {"a.id": 4, "worst": None},
    ]


def test_scalar_subquery_same_alias_uptree_refers_to_outer():
    data = assert_ok(q(
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM a WHERE a.latency_ms < UPTREE.a.latency_ms) AS faster "
        "FROM a"
    ))
    assert data == [
        {"a.id": 1, "faster": 0},
        {"a.id": 2, "faster": 2},
        {"a.id": 3, "faster": 3},
        {"a.id": 4, "faster": 1},
    ]


def test_scalar_subquery_without_alias_uses_query_text_as_key():
    res = q("SELECT a.id, POCKET(SELECT COUNT(*) FROM b) FROM a")
    data = assert_ok(res)
    assert len(data) == 4
    for row in data:
        assert row["a.id"] in (1, 2, 3, 4)
        keys = [k for k in row if k != "a.id"]
        assert len(keys) == 1
        assert "SELECT COUNT(*) FROM b" in keys[0]
        assert row[keys[0]] == 5


def test_output_key_order_with_scalar_subquery():
    res = q("SELECT POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) AS n, a.id FROM a")
    assert_ok(res)
    first = json.loads(res.stdout, object_pairs_hook=lambda kv: [k for k, _ in kv])[0]
    assert first == ["n", "a.id"]


def test_keywords_case_insensitive():
    data = assert_ok(q(
        "select a.id, pocket(select count(*) from b where b.rid = uptree.a.req) as n from a "
        "where beholds pocket[select b.rid from b where b.rid = Uptree.a.req]"
    ))
    assert data == [
        {"a.id": 1, "n": 2},
        {"a.id": 2, "n": 2},
        {"a.id": 3, "n": 1},
    ]


# ---------------------------------------------------------------- nesting


def test_two_level_nesting_uptree_reaches_any_enclosing_alias():
    data = assert_ok(q(
        "SELECT a.id FROM a WHERE BEHOLDS POCKET["
        "SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req AND BEHOLDS POCKET["
        "SELECT c.route FROM c WHERE c.route = UPTREE.a.route AND c.slo_ms >= UPTREE.b.p95"
        "]]"
    ))
    assert ids(data) == [1]


def test_scalar_inside_scalar():
    data = assert_ok(q(
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.p95 > "
        "POCKET(SELECT MIN(c.slo_ms) FROM c WHERE c.route = UPTREE.a.route)) AS n FROM a"
    ))
    # /a -> min 20 -> p95 > 20: 25,35,40 => 3 ; /b -> 15 => 5 ; /c -> null => 0
    assert data == [
        {"a.id": 1, "n": 3},
        {"a.id": 2, "n": 5},
        {"a.id": 3, "n": 3},
        {"a.id": 4, "n": 0},
    ]


def test_scalar_subquery_with_outer_conflate():
    data = assert_ok(q(
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM c WHERE c.route = UPTREE.a.route) AS n FROM a "
        "CONFLATE INTERSECTING b UPON a.req = b.rid"
    ))
    assert data == [
        {"a.id": 1, "n": 2},
        {"a.id": 1, "n": 2},
        {"a.id": 2, "n": 1},
        {"a.id": 2, "n": 1},
        {"a.id": 3, "n": 2},
    ]


def test_outer_group_by_with_amongst_filter():
    data = assert_ok(q(
        "SELECT a.route, COUNT(*) AS n FROM a "
        "WHERE a.req AMONGST POCKET[SELECT b.rid FROM b] GROUP BY a.route"
    ))
    assert data == [{"a.route": "/a", "n": 2}, {"a.route": "/b", "n": 1}]


def test_output_file_and_determinism(tmp_path):
    out = tmp_path / "out.json"
    sql = (
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) AS n FROM a "
        "WHERE a.latency_ms <= EVERYWISE POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]"
    )
    res = run_logql(*ABC, "--query", sql, "--output", out)
    assert res.returncode == 0, res.stderr
    first = out.read_text(encoding="utf-8")
    assert json.loads(first) == [{"a.id": 1, "n": 2}, {"a.id": 4, "n": 1}]
    res2 = run_logql(*ABC, "--query", sql, "--output", out)
    assert res2.returncode == 0, res2.stderr
    assert out.read_text(encoding="utf-8") == first


# ---------------------------------------------------------------- errors


def test_canon_label_from_subquery_not_visible_outside():
    res = q(
        "SELECT a.id, CANON.req_key FROM a WHERE BEHOLDS POCKET["
        "SELECT b.rid FROM b GLOSS { req_key := UPTREE.a.req } WHERE b.rid = CANON.req_key]"
    )
    assert_code(res, "E_SEMANTIC")


def test_uptree_unknown_alias_is_error():
    assert_error(q(
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.zz.req) AS n FROM a"
    ))


def test_uptree_at_top_level_is_error():
    assert_error(q("SELECT a.id FROM a WHERE a.req = UPTREE.a.req"))


def test_subquery_from_unbound_alias_is_error():
    assert_error(q(
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM zz) AS n FROM a"
    ))


def test_table_subquery_in_select_is_error():
    assert_error(q("SELECT a.id, POCKET[SELECT b.rid FROM b] AS x FROM a"))


def test_table_subquery_with_multiple_columns_is_error():
    assert_error(q(
        "SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid, b.host FROM b]"
    ))


def test_scalar_subquery_returning_multiple_rows_is_error():
    assert_error(q("SELECT a.id, POCKET(SELECT b.rid FROM b) AS x FROM a"))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.id, POCKET(SELECT COUNT(*) FROM b AS n FROM a",
        "SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b",
        "SELECT a.id FROM a WHERE BEHOLDS POCKET(SELECT b.rid FROM b)",
        "SELECT a.id FROM a WHERE a.req AMONGST",
        "SELECT a.id FROM a WHERE a.latency_ms EVERYWISE POCKET[SELECT c.slo_ms FROM c]",
        "SELECT a.id FROM a WHERE a.latency_ms < EITHERWISE",
        "SELECT a.id, POCKET() AS x FROM a",
        "SELECT a.id FROM a WHERE a.req = UPTREE.a",
    ],
)
def test_malformed_subqueries_are_parse_errors(sql):
    assert_code(q(sql), "E_PARSE")
