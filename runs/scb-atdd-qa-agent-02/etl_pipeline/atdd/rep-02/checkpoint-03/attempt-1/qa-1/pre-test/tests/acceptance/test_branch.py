"""Checkpoint 3: branching transformations (`branch` step)."""
import pytest

SCHEMA = "SCHEMA_VALIDATION_FAILED"
MALFORMED = "MALFORMED_STEP"


def req(steps, dataset):
    return {"pipeline": {"steps": steps}, "dataset": dataset}


def branch(*branches, merge="default"):
    step = {"op": "branch", "branches": list(branches)}
    if merge == "default":
        step["merge"] = {"strategy": "concat"}
    elif merge is not None:
        step["merge"] = merge
    return step


def br(when, steps=None, id=None):
    b = {"when": when, "steps": steps if steps is not None else []}
    if id is not None:
        b["id"] = id
    return b


def tag(value):
    return {"op": "map", "as": "tag", "expr": f'"{value}"'}


def assert_data(r, data, rows_in):
    assert r.returncode == 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "ok", r.stdout
    assert r.json.get("data") == data, r.stdout
    assert r.json.get("metrics") == {"rows_in": rows_in, "rows_out": len(data)}


def assert_error(r, code, path=None):
    assert r.returncode != 0, r.stdout + r.stderr
    assert isinstance(r.json, dict), r.stdout
    assert r.json.get("status") == "error", r.stdout
    if isinstance(code, (set, tuple, list)):
        assert r.json.get("error_code") in code, r.stdout
    else:
        assert r.json.get("error_code") == code, r.stdout
    assert isinstance(r.json.get("message"), str)
    assert r.json["message"].startswith("ETL_ERROR:")
    if path is not None:
        assert r.json.get("path") == path, r.stdout


DATA3 = [{"id": 1, "price": 10}, {"id": 2, "price": 25}, {"id": 3, "price": 5}]


# ---------- spec examples ----------

EXAMPLE1 = req(
    [branch(
        br("price < 20", [tag("cheap")], id="cheap"),
        br("otherwise", [tag("premium")], id="otherwise"),
    )],
    DATA3,
)


def test_example1_basic_routing_with_otherwise(execute):
    r = execute(EXAMPLE1)
    assert_data(r, [
        {"id": 1, "price": 10, "tag": "cheap"},
        {"id": 3, "price": 5, "tag": "cheap"},
        {"id": 2, "price": 25, "tag": "premium"},
    ], rows_in=3)


def test_example2_error_path_inside_branch(execute):
    r = execute(req(
        [branch(
            br("qty >= 1", [{"op": "select", "columns": ["id", "missing"]}], id="s1"),
            br("otherwise", [], id="otherwise"),
        )],
        [{"id": 1, "qty": 2}],
    ))
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[0].branches[0].steps[0].columns[1]")


# ---------- execution semantics ----------

def test_unmatched_rows_dropped_without_otherwise(execute):
    r = execute(req([branch(br("price < 20", [tag("cheap")]))], DATA3))
    assert_data(r, [
        {"id": 1, "price": 10, "tag": "cheap"},
        {"id": 3, "price": 5, "tag": "cheap"},
    ], rows_in=3)


def test_first_match_wins(execute):
    r = execute(req([branch(
        br("price < 20", [tag("a")]),
        br("price < 30", [tag("b")]),
        br("otherwise", [tag("c")]),
    )], DATA3))
    assert_data(r, [
        {"id": 1, "price": 10, "tag": "a"},
        {"id": 3, "price": 5, "tag": "a"},
        {"id": 2, "price": 25, "tag": "b"},
    ], rows_in=3)


def test_concat_in_declaration_order(execute):
    data = [{"id": i, "price": p} for i, p in enumerate([50, 5, 30, 1, 60, 8], start=1)]
    r = execute(req([branch(
        br("price >= 20", [tag("hi")]),
        br("price < 20", [tag("lo")]),
    )], data))
    assert_data(r, [
        {"id": 1, "price": 50, "tag": "hi"},
        {"id": 3, "price": 30, "tag": "hi"},
        {"id": 5, "price": 60, "tag": "hi"},
        {"id": 2, "price": 5, "tag": "lo"},
        {"id": 4, "price": 1, "tag": "lo"},
        {"id": 6, "price": 8, "tag": "lo"},
    ], rows_in=6)


def test_empty_branch_steps_pass_rows_through(execute):
    r = execute(req([branch(
        br("price > 100", [tag("x")]),
        br("otherwise", []),
    )], DATA3))
    assert_data(r, DATA3, rows_in=3)


def test_otherwise_only_branch(execute):
    r = execute(req([branch(br("otherwise", [tag("all")]))], DATA3))
    assert_data(r, [dict(d, tag="all") for d in DATA3], rows_in=3)


def test_no_matching_rows_gives_empty_output(execute):
    r = execute(req([branch(br("price > 1000", [tag("x")]))], DATA3))
    assert_data(r, [], rows_in=3)


def test_filter_and_limit_inside_branch(execute):
    data = [{"id": i, "price": i * 10} for i in range(1, 7)]
    r = execute(req([branch(
        br("price <= 30", [{"op": "filter", "where": "price > 10"}]),
        br("otherwise", [{"op": "limit", "n": 1}]),
    )], data))
    assert_data(r, [
        {"id": 2, "price": 20},
        {"id": 3, "price": 30},
        {"id": 4, "price": 40},
    ], rows_in=6)


def test_branches_can_produce_different_shapes(execute):
    r = execute(req([branch(
        br("price < 20", [{"op": "select", "columns": ["id"]}]),
        br("otherwise", [{"op": "rename", "from": "price", "to": "cost"}]),
    )], DATA3))
    assert_data(r, [{"id": 1}, {"id": 3}, {"id": 2, "cost": 25}], rows_in=3)


def test_steps_after_branch_apply_to_merged_rows(execute):
    r = execute(req([
        branch(
            br("price < 20", [tag("cheap")]),
            br("otherwise", [tag("premium")]),
        ),
        {"op": "map", "as": "double", "expr": "price * 2"},
        {"op": "limit", "n": 2},
    ], DATA3))
    assert_data(r, [
        {"id": 1, "price": 10, "tag": "cheap", "double": 20},
        {"id": 3, "price": 5, "tag": "cheap", "double": 10},
    ], rows_in=3)


def test_steps_before_branch_feed_condition(execute):
    r = execute(req([
        {"op": "map", "as": "total", "expr": "price * 2"},
        branch(br("total >= 20", [tag("big")]), br("otherwise", [tag("small")])),
    ], DATA3))
    assert_data(r, [
        {"id": 1, "price": 10, "total": 20, "tag": "big"},
        {"id": 2, "price": 25, "total": 50, "tag": "big"},
        {"id": 3, "price": 5, "total": 10, "tag": "small"},
    ], rows_in=3)


def test_nested_branch(execute):
    data = [{"id": i, "price": p} for i, p in enumerate([5, 15, 50, 2, 80], start=1)]
    inner = branch(
        br("price < 10", [tag("tiny")]),
        br("otherwise", [tag("small")]),
    )
    r = execute(req([branch(
        br("price < 20", [inner]),
        br("otherwise", [tag("big")]),
    )], data))
    assert_data(r, [
        {"id": 1, "price": 5, "tag": "tiny"},
        {"id": 4, "price": 2, "tag": "tiny"},
        {"id": 2, "price": 15, "tag": "small"},
        {"id": 3, "price": 50, "tag": "big"},
        {"id": 5, "price": 80, "tag": "big"},
    ], rows_in=5)


def test_nested_branch_drops_unmatched(execute):
    inner = branch(br("price < 8", [tag("tiny")]))
    r = execute(req([branch(br("price < 20", [inner]), br("otherwise", []))], DATA3))
    assert_data(r, [
        {"id": 3, "price": 5, "tag": "tiny"},
        {"id": 2, "price": 25},
    ], rows_in=3)


def test_merge_defaults_to_concat(execute):
    r = execute(req([branch(
        br("price < 20", [tag("cheap")]),
        br("otherwise", [tag("premium")]),
        merge=None,
    )], DATA3))
    assert_data(r, [
        {"id": 1, "price": 10, "tag": "cheap"},
        {"id": 3, "price": 5, "tag": "cheap"},
        {"id": 2, "price": 25, "tag": "premium"},
    ], rows_in=3)


def test_branch_without_ids(execute):
    r = execute(req([branch(br("id == 2", [tag("two")]), br("otherwise"))], DATA3))
    assert_data(r, [
        {"id": 2, "price": 25, "tag": "two"},
        {"id": 1, "price": 10},
        {"id": 3, "price": 5},
    ], rows_in=3)


def test_op_casing_branch(execute):
    step = branch(br("price < 20", [{"op": "MAP", "as": "tag", "expr": '"c"'}]))
    step["op"] = "  Branch "
    r = execute(req([step], DATA3))
    assert_data(r, [
        {"id": 1, "price": 10, "tag": "c"},
        {"id": 3, "price": 5, "tag": "c"},
    ], rows_in=3)


def test_branch_on_empty_dataset(execute):
    r = execute(req([branch(br("price < 20", [tag("x")]), br("otherwise"))], []))
    assert_data(r, [], rows_in=0)


# ---------- error paths inside branches ----------

def test_rename_missing_column_in_second_branch(execute):
    r = execute(req([
        {"op": "limit", "n": 10},
        branch(
            br("price < 20", []),
            br("otherwise", [tag("p"), {"op": "rename", "from": "nope", "to": "x"}]),
        ),
    ], DATA3))
    assert_error(r, "MISSING_COLUMN", "pipeline.steps[1].branches[1].steps[1].from")


def test_nested_error_path(execute):
    inner = branch(br("otherwise", [{"op": "select", "columns": ["ghost"]}]))
    r = execute(req([branch(br("price < 20", [tag("a"), inner]))], DATA3))
    assert_error(r, "MISSING_COLUMN",
                 "pipeline.steps[0].branches[0].steps[1].branches[0].steps[0].columns[0]")


def test_unknown_op_inside_branch(execute, run):
    payload = req([branch(br("price < 20", [{"op": "explode"}]))], DATA3)
    for r in (execute(payload), run(payload)):
        assert_error(r, "UNKNOWN_OP", "pipeline.steps[0].branches[0].steps[0].op")


def test_bad_when_expression(execute, run):
    payload = req([branch(br("price <", [tag("a")]), br("otherwise"))], DATA3)
    for r in (execute(payload), run(payload)):
        assert_error(r, "BAD_EXPR", "pipeline.steps[0].branches[0].when")


def test_bad_expr_in_branch_step(execute):
    r = execute(req([branch(
        br("price < 20"),
        br("otherwise", [{"op": "filter", "where": "price >"}]),
    )], DATA3))
    assert_error(r, "BAD_EXPR", "pipeline.steps[0].branches[1].steps[0].where")


def test_schema_error_inside_branch_step(execute):
    r = execute(req([branch(br("price < 20", [{"op": "limit", "n": "3"}]))], DATA3))
    assert_error(r, SCHEMA, "pipeline.steps[0].branches[0].steps[0].n")


# ---------- validation ----------

def test_otherwise_not_last_is_malformed(execute, run):
    payload = req([branch(br("otherwise", [tag("p")]), br("price < 20", [tag("c")]))], DATA3)
    for r in (execute(payload), run(payload)):
        assert_error(r, MALFORMED, "pipeline.steps[0].branches")


def test_two_otherwise_is_malformed(execute, run):
    payload = req([branch(br("price < 20"), br("otherwise"), br("otherwise"))], DATA3)
    for r in (execute(payload), run(payload)):
        assert_error(r, MALFORMED, "pipeline.steps[0].branches")


def test_malformed_nested_branch_path(execute):
    inner = branch(br("otherwise"), br("price < 5"))
    r = execute(req([{"op": "limit", "n": 5}, branch(br("price < 20", [inner]))], DATA3))
    assert_error(r, MALFORMED, "pipeline.steps[1].branches[0].steps[0].branches")


def test_missing_branches_field(execute, run):
    payload = req([{"op": "branch", "merge": {"strategy": "concat"}}], DATA3)
    for r in (execute(payload), run(payload)):
        assert_error(r, SCHEMA, "pipeline.steps[0].branches")


def test_branches_not_array(execute):
    r = execute(req([{"op": "branch", "branches": {"when": "otherwise", "steps": []}}], DATA3))
    assert_error(r, SCHEMA, "pipeline.steps[0].branches")


def test_empty_branches_rejected(execute):
    r = execute(req([{"op": "branch", "branches": []}], DATA3))
    assert_error(r, {SCHEMA, MALFORMED}, "pipeline.steps[0].branches")


def test_branch_missing_when(execute):
    r = execute(req([branch({"steps": []})], DATA3))
    assert_error(r, SCHEMA, "pipeline.steps[0].branches[0].when")


def test_branch_when_wrong_type(execute):
    r = execute(req([branch(br("price < 20"), {"when": 5, "steps": []})], DATA3))
    assert_error(r, SCHEMA, "pipeline.steps[0].branches[1].when")


def test_branch_steps_wrong_type(execute):
    r = execute(req([branch({"when": "otherwise", "steps": "map"})], DATA3))
    assert_error(r, SCHEMA, "pipeline.steps[0].branches[0].steps")


def test_branch_element_not_object(execute):
    r = execute(req([branch("otherwise")], DATA3))
    assert_error(r, SCHEMA, "pipeline.steps[0].branches[0]")


def test_branch_id_wrong_type(execute):
    r = execute(req([branch({"id": 7, "when": "otherwise", "steps": []})], DATA3))
    assert_error(r, SCHEMA, "pipeline.steps[0].branches[0].id")


def test_unsupported_merge_strategy(execute):
    r = execute(req([branch(br("otherwise"), merge={"strategy": "union"})], DATA3))
    assert_error(r, {SCHEMA, MALFORMED})
    assert r.json["path"].startswith("pipeline.steps[0].merge")


# ---------- normalization (no --execute) ----------

def test_normalize_branch_step(run):
    payload = {"pipeline": {"steps": [{
        "op": "BRANCH",
        "branches": [
            {"id": "cheap", "when": "price < 20",
             "steps": [{"op": "Rename", "from": "price", "to": "cost"}]},
            {"id": "rest", "when": "otherwise", "steps": []},
        ],
    }]}, "dataset": []}
    r = run(payload)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.json["status"] == "ok", r.stdout
    steps = r.json["normalized"]["steps"]
    assert len(steps) == 1
    s = steps[0]
    assert s["op"] == "branch"
    assert s["merge"] == {"strategy": "concat"}
    assert len(s["branches"]) == 2
    b0, b1 = s["branches"]
    assert b0["id"] == "cheap"
    assert b0["when"] == "price < 20"
    assert b0["steps"] == [{"op": "rename", "mapping": {"price": "cost"}}]
    assert b1["id"] == "rest"
    assert b1["when"] == "otherwise"
    assert b1["steps"] == []


def test_normalize_nested_branch(run):
    inner = branch(br("otherwise", [{"op": "LIMIT", "n": 2}]))
    r = run({"pipeline": {"steps": [branch(br("x > 1", [inner]))]}, "dataset": []})
    assert r.returncode == 0, r.stdout + r.stderr
    nested = r.json["normalized"]["steps"][0]["branches"][0]["steps"][0]
    assert nested["op"] == "branch"
    assert nested["merge"] == {"strategy": "concat"}
    assert nested["branches"][0]["when"] == "otherwise"
    assert nested["branches"][0]["steps"] == [{"op": "limit", "n": 2}]
