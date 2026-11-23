"""QA round 1 (bind): the invalid_operation error detail must report the bad
operation value itself (e.g. 'bad-op'), not only the allocation UUIDs.

QA observed details like {'invalid_allocations': [...], 'allowed': [...]}
which omit the rejected value. Each scenario also re-checks precedence and
the absence of side effects.
"""
import json

from test_bind_delete import (  # noqa: F401  (cli fixture re-exported)
    ASSIGN_A,
    MISSING,
    assert_error,
    bind,
    cli,
    make_allocs,
    snapshot,
)


def assert_detail_contains(res, value):
    assert "detail" in res.json, res
    rendered = json.dumps(res.json["detail"])
    assert value in rendered, (value, res.json["detail"])


def test_bind_invalid_op_reports_bad_value(cli):
    ids = make_allocs(cli, 1)
    res = bind(cli, {ids[0]: "invalid-op"})
    assert_error(res, "invalid_operation")
    assert_detail_contains(res, "invalid-op")


def test_bind_invalid_op_precedes_not_found(cli):
    ids = make_allocs(cli, 1)
    res = bind(cli, {ids[0]: "not-an-op", MISSING: "add"})
    assert_error(res, "invalid_operation")
    assert_detail_contains(res, "not-an-op")


def test_invalid_op_no_remove_side_effects(cli):
    ids = make_allocs(cli, 2)
    assert bind(cli, {ids[0]: "add"}).code == 0
    before = snapshot(cli)
    res = bind(cli, {ids[0]: "remove", ids[1]: "bad-op"}, assignment_id=ASSIGN_A)
    assert_error(res, "invalid_operation")
    assert_detail_contains(res, "bad-op")
    assert snapshot(cli) == before


def test_invalid_op_precedes_duplicate(cli):
    ids = make_allocs(cli, 3)
    assert bind(cli, {ids[0]: "add"}).code == 0
    before = snapshot(cli)
    res = bind(cli, {ids[1]: "add", ids[2]: "bad-op"})
    assert_error(res, "invalid_operation")
    assert_detail_contains(res, "bad-op")
    assert snapshot(cli) == before
