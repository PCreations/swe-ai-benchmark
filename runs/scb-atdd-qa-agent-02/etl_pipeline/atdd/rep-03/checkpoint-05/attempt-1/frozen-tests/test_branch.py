"""Checkpoint 3: branch step (conditional routing to sub-pipelines)."""
import pytest


def body(steps, dataset):
    return {"pipeline": {"steps": steps}, "dataset": dataset}


def br(when, steps=None, id=None):
    b = {"when": when, "steps": steps if steps is not None else []}
    if id is not None:
        b["id"] = id
    return b


def branch(*branches, merge=None):
    s = {"op": "branch", "branches": list(branches)}
    if merge is not None:
        s["merge"] = merge
    return s


def tag(value):
    return {"op": "map", "as": "tag", "expr": f'"{value}"'}


def assert_ok(r, data=None, rows_in=None):
    assert r.returncode == 0, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "ok", j
    assert isinstance(j.get("data"), list), j
    assert j["metrics"]["rows_out"] == len(j["data"])
    if rows_in is not None:
        assert j["metrics"]["rows_in"] == rows_in
    if data is not None:
        assert j["data"] == data
    return j


def assert_err(r, code, path=None):
    assert r.returncode != 0, r.stdout + r.stderr
    j = r.json
    assert isinstance(j, dict), r.stdout
    assert j.get("status") == "error", j
    if isinstance(code, (set, tuple)):
        assert j.get("error_code") in code, j
    else:
        assert j.get("error_code") == code, j
    assert isinstance(j.get("message"), str) and j["message"].startswith("ETL_ERROR:")
    if path is not None:
        assert j.get("path") == path, j
    assert "data" not in j
    return j


BOTH_MODES = pytest.mark.parametrize("mode", ["parse", "execute"])


def runner(run, run_exec, mode):
    return run_exec if mode == "execute" else run


# ---------- spec examples ----------

EX1 = body(
    [branch(
        br("price < 20", [tag("cheap")], id="cheap"),
        br("otherwise", [tag("premium")], id="otherwise"),
        merge={"strategy": "concat"},
    )],
    [{"id": 1, "price": 10}, {"id": 2, "price": 25}, {"id": 3, "price": 5}],
)


def test_example_basic_routing_with_otherwise(run_exec):
    r = run_exec(EX1)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {
        "status": "ok",
        "data": [
            {"id": 1, "price": 10, "tag": "cheap"},
            {"id": 3, "price": 5, "tag": "cheap"},
            {"id": 2, "price": 25, "tag": "premium"},
        ],
        "metrics": {"rows_in": 3, "rows_out": 3},
    }


def test_example_error_path_inside_branch(run_exec):
    r = run_exec(body(
        [branch(
            br("qty >= 1", [{"op": "select", "columns": ["id", "missing"]}], id="s1"),
            br("otherwise", [], id="otherwise"),
            merge={"strategy": "concat"},
        )],
        [{"id": 1, "qty": 2}],
    ))
    j = assert_err(r, "MISSING_COLUMN", "pipeline.steps[0].branches[0].steps[0].columns[1]")
    assert set(j) == {"status", "error_code", "message", "path"}


# ---------- execution semantics ----------

def test_first_match_wins(run_exec):
    r = run_exec(body(
        [branch(
            br("x > 5", [tag("big")]),
            br("x > 0", [tag("pos")]),
            br("otherwise", [tag("other")]),
        )],
        [{"x": 10}, {"x": 3}, {"x": -1}, {"x": 7}],
    ))
    assert_ok(r, [
        {"x": 10, "tag": "big"},
        {"x": 7, "tag": "big"},
        {"x": 3, "tag": "pos"},
        {"x": -1, "tag": "other"},
    ], rows_in=4)


def test_unmatched_rows_dropped_without_otherwise(run_exec):
    r = run_exec(body(
        [branch(br("x == 1", [tag("one")]), br("x == 2", [tag("two")]))],
        [{"x": 2}, {"x": 3}, {"x": 1}, {"x": 4}, {"x": 2}],
    ))
    assert_ok(r, [
        {"x": 1, "tag": "one"},
        {"x": 2, "tag": "two"},
        {"x": 2, "tag": "two"},
    ], rows_in=5)


def test_concat_in_declaration_order_preserves_encounter_order(run_exec):
    r = run_exec(body(
        [branch(br("g == \"b\""), br("g == \"a\""))],
        [{"g": "a", "i": 1}, {"g": "b", "i": 2}, {"g": "a", "i": 3}, {"g": "b", "i": 4}],
    ))
    assert_ok(r, [
        {"g": "b", "i": 2}, {"g": "b", "i": 4},
        {"g": "a", "i": 1}, {"g": "a", "i": 3},
    ])


def test_empty_steps_pass_rows_through(run_exec):
    r = run_exec(body([branch(br("otherwise"))], [{"a": 1}, {"a": 2}]))
    assert_ok(r, [{"a": 1}, {"a": 2}], rows_in=2)


def test_merge_defaults_to_concat_when_missing(run_exec):
    r = run_exec(body(
        [branch(br("v < 2", [tag("lo")]), br("otherwise", [tag("hi")]))],
        [{"v": 5}, {"v": 1}],
    ))
    assert_ok(r, [{"v": 1, "tag": "lo"}, {"v": 5, "tag": "hi"}])


def test_limit_applies_within_each_branch(run_exec):
    r = run_exec(body(
        [branch(
            br("k == 1", [{"op": "limit", "n": 1}]),
            br("otherwise", [{"op": "limit", "n": 2}]),
        )],
        [{"k": 1, "i": 1}, {"k": 2, "i": 2}, {"k": 1, "i": 3},
         {"k": 2, "i": 4}, {"k": 2, "i": 5}],
    ))
    assert_ok(r, [{"k": 1, "i": 1}, {"k": 2, "i": 2}, {"k": 2, "i": 4}], rows_in=5)


def test_filter_inside_branch(run_exec):
    r = run_exec(body(
        [branch(
            br("t == \"a\"", [{"op": "filter", "where": "v > 1"}]),
            br("otherwise", [{"op": "filter", "where": "v < 1"}]),
        )],
        [{"t": "a", "v": 0}, {"t": "a", "v": 2}, {"t": "b", "v": 0}, {"t": "b", "v": 2}],
    ))
    assert_ok(r, [{"t": "a", "v": 2}, {"t": "b", "v": 0}], rows_in=4)


def test_branches_can_produce_different_shapes(run_exec):
    r = run_exec(body(
        [branch(
            br("id == 1", [{"op": "select", "columns": ["id"]}]),
            br("otherwise", [{"op": "rename", "mapping": {"name": "label"}}]),
        )],
        [{"id": 2, "name": "x"}, {"id": 1, "name": "y"}],
    ))
    assert_ok(r, [{"id": 1}, {"id": 2, "label": "x"}])


def test_steps_before_and_after_branch(run_exec):
    r = run_exec(body(
        [
            {"op": "map", "as": "total", "expr": "price * qty"},
            branch(
                br("total >= 100", [tag("big")]),
                br("otherwise", [tag("small")]),
            ),
            {"op": "limit", "n": 2},
            {"op": "select", "columns": ["id", "tag"]},
        ],
        [{"id": 1, "price": 1, "qty": 1}, {"id": 2, "price": 50, "qty": 3},
         {"id": 3, "price": 2, "qty": 2}],
    ))
    assert_ok(r, [{"id": 2, "tag": "big"}, {"id": 1, "tag": "small"}], rows_in=3)


def test_nested_branch(run_exec):
    r = run_exec(body(
        [branch(
            br("x > 0", [branch(
                br("x > 10", [tag("huge")]),
                br("otherwise", [tag("pos")]),
            )]),
            br("otherwise", [tag("nonpos")]),
        )],
        [{"x": 5}, {"x": -3}, {"x": 20}, {"x": 1}],
    ))
    assert_ok(r, [
        {"x": 20, "tag": "huge"},
        {"x": 5, "tag": "pos"},
        {"x": 1, "tag": "pos"},
        {"x": -3, "tag": "nonpos"},
    ], rows_in=4)


def test_branch_on_empty_dataset(run_exec):
    r = run_exec(body([branch(br("x > 1", [tag("a")]), br("otherwise"))], []))
    assert_ok(r, [], rows_in=0)


def test_when_with_logical_operators(run_exec):
    r = run_exec(body(
        [branch(br("a > 1 && b == \"y\"", [tag("hit")]))],
        [{"a": 2, "b": "y"}, {"a": 2, "b": "n"}, {"a": 0, "b": "y"}],
    ))
    assert_ok(r, [{"a": 2, "b": "y", "tag": "hit"}])


def test_when_missing_column_does_not_match(run_exec):
    r = run_exec(body(
        [branch(br("nope > 1", [tag("a")]), br("otherwise", [tag("b")]))],
        [{"x": 1}],
    ))
    assert_ok(r, [{"x": 1, "tag": "b"}])


def test_all_rows_to_one_branch_others_empty(run_exec):
    r = run_exec(body(
        [branch(br("x < 0", [tag("neg")]), br("otherwise", [tag("rest")]))],
        [{"x": 1}, {"x": 2}],
    ))
    assert_ok(r, [{"x": 1, "tag": "rest"}, {"x": 2, "tag": "rest"}])


# ---------- error paths during execution ----------

def test_error_path_in_second_branch(run_exec):
    r = run_exec(body(
        [
            {"op": "limit", "n": 10},
            branch(
                br("x == 1"),
                br("otherwise", [tag("t"), {"op": "select", "columns": ["zzz"]}]),
            ),
        ],
        [{"x": 2}],
    ))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[1].branches[1].steps[1].columns[0]")


def test_error_path_in_nested_branch(run_exec):
    r = run_exec(body(
        [branch(
            br("x > 0", [branch(
                br("otherwise", [{"op": "select", "columns": ["x", "gone"]}]),
            )]),
        )],
        [{"x": 1}],
    ))
    assert_err(r, "MISSING_COLUMN",
               "pipeline.steps[0].branches[0].steps[0].branches[0].steps[0].columns[1]")


def test_execution_failure_in_branch_map(run_exec):
    r = run_exec(body(
        [branch(br("otherwise", [{"op": "map", "as": "y", "expr": "s * 2"}]))],
        [{"s": "abc"}],
    ))
    assert_err(r, "EXECUTION_FAILED", "pipeline.steps[0].branches[0].steps[0].expr")


def test_execution_failure_in_when(run_exec):
    r = run_exec(body(
        [branch(br("s * 2 > 1", [tag("a")]), br("otherwise"))],
        [{"s": "abc"}],
    ))
    assert_err(r, "EXECUTION_FAILED", "pipeline.steps[0].branches[0].when")


# ---------- validation (both modes) ----------

@BOTH_MODES
def test_otherwise_not_last_is_malformed(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [branch(br("otherwise", [tag("a")]), br("x > 1", [tag("b")]))],
        [{"x": 1}],
    ))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


@BOTH_MODES
def test_multiple_otherwise_is_malformed(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [branch(br("x > 1"), br("otherwise"), br("otherwise"))],
        [{"x": 1}],
    ))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


@BOTH_MODES
def test_malformed_nested_branch_path(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [{"op": "limit", "n": 3},
         branch(br("x > 1", [branch(br("otherwise"), br("x > 2"))]))],
        [{"x": 1}],
    ))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[1].branches[0].steps[0].branches")


@BOTH_MODES
def test_unknown_op_inside_branch(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [branch(br("x > 1"), br("otherwise", [tag("a"), {"op": "explode"}]))],
        [{"x": 1}],
    ))
    assert_err(r, "UNKNOWN_OP", "pipeline.steps[0].branches[1].steps[1].op")


@BOTH_MODES
def test_bad_expr_in_when(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [branch(br("x ** 2 > 1"), br("otherwise"))],
        [{"x": 1}],
    ))
    assert_err(r, "BAD_EXPR", "pipeline.steps[0].branches[0].when")


@BOTH_MODES
def test_bad_expr_inside_branch_step(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [branch(br("x > 1", [{"op": "map", "as": "y", "expr": "x ** 2"}]))],
        [{"x": 1}],
    ))
    assert_err(r, "BAD_EXPR", "pipeline.steps[0].branches[0].steps[0].expr")


@BOTH_MODES
def test_schema_error_inside_branch_step(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [branch(br("x > 1", [{"op": "limit", "n": "five"}]))],
        [{"x": 1}],
    ))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].steps[0].n")


@BOTH_MODES
def test_missing_branches_field(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body([{"op": "branch"}], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches")


@BOTH_MODES
def test_branches_not_array(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body([{"op": "branch", "branches": {"when": "otherwise"}}],
                                         [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches")


@BOTH_MODES
def test_empty_branches_rejected(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body([{"op": "branch", "branches": []}], [{"x": 1}]))
    assert_err(r, {"SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"}, "pipeline.steps[0].branches")


@BOTH_MODES
def test_missing_when(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [{"op": "branch", "branches": [{"steps": []}]}], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].when")


@BOTH_MODES
def test_when_not_string(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [{"op": "branch", "branches": [{"when": 1, "steps": []}]}], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].when")


@BOTH_MODES
def test_branch_steps_not_array(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [{"op": "branch", "branches": [{"when": "otherwise", "steps": "nope"}]}], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].steps")


@BOTH_MODES
def test_id_not_string(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [{"op": "branch", "branches": [{"id": 7, "when": "otherwise", "steps": []}]}],
        [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].id")


@BOTH_MODES
def test_branch_element_not_object(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [{"op": "branch", "branches": ["otherwise"]}], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0]")


@BOTH_MODES
def test_unsupported_merge_strategy_rejected(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [branch(br("otherwise"), merge={"strategy": "union"})], [{"x": 1}]))
    j = assert_err(r, {"SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"})
    assert j["path"].startswith("pipeline.steps[0].merge")


@BOTH_MODES
def test_merge_not_object_rejected(run, run_exec, mode):
    r = runner(run, run_exec, mode)(body(
        [branch(br("otherwise"), merge="concat")], [{"x": 1}]))
    j = assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert j["path"].startswith("pipeline.steps[0].merge")


# ---------- normalization (parse mode) ----------

def test_normalizes_branch_step(run):
    r = run(body(
        [{"op": " BRANCH ", "branches": [
            {"id": "cheap", "when": "price < 20",
             "steps": [{"op": "Map", "as": "tag", "expr": "\"cheap\""}]},
            {"id": "rest", "when": "otherwise",
             "steps": [{"op": "rename", "from": "price", "to": "usd"}]},
        ], "merge": {"strategy": "concat"}}],
        [{"price": 1}],
    ))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json == {"status": "ok", "normalized": {"steps": [{
        "op": "branch",
        "branches": [
            {"id": "cheap", "when": "price < 20",
             "steps": [{"op": "map", "as": "tag", "expr": "\"cheap\""}]},
            {"id": "rest", "when": "otherwise",
             "steps": [{"op": "rename", "mapping": {"price": "usd"}}]},
        ],
        "merge": {"strategy": "concat"},
    }]}}


def test_normalize_fills_default_merge(run):
    r = run(body([branch(br("otherwise", [], id="o"))], []))
    assert r.returncode == 0, r.stdout + r.stderr
    step = r.json["normalized"]["steps"][0]
    assert step["op"] == "branch"
    assert step["merge"] == {"strategy": "concat"}
    assert step["branches"][0]["when"] == "otherwise"
    assert step["branches"][0]["steps"] == []


def test_normalize_nested_branch(run):
    r = run(body(
        [branch(br("a > 1", [branch(br("b > 1", [{"op": "LIMIT", "n": 1}], id="in"))],
                   id="out"))],
        [],
    ))
    assert r.returncode == 0, r.stdout + r.stderr
    outer = r.json["normalized"]["steps"][0]
    inner = outer["branches"][0]["steps"][0]
    assert inner["op"] == "branch"
    assert inner["merge"] == {"strategy": "concat"}
    assert inner["branches"][0]["steps"] == [{"op": "limit", "n": 1}]
    assert inner["branches"][0]["id"] == "in"
