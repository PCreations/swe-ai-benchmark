"""Checkpoint 3: branch step (conditional routing to sub-pipelines)."""
import pytest


def req(steps, dataset):
    return {"pipeline": {"steps": steps}, "dataset": dataset}


def branch(*branches, merge=None):
    step = {"op": "branch", "branches": list(branches)}
    if merge is not None:
        step["merge"] = merge
    return step


def br(when, steps=None, id=None):
    b = {"when": when, "steps": steps if steps is not None else []}
    if id is not None:
        b["id"] = id
    return b


def tag(value):
    return {"op": "map", "as": "tag", "expr": f'"{value}"'}


def assert_data(r, data, rows_in=None):
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "data", "metrics"}, r.json
    assert r.json["status"] == "ok"
    assert r.json["data"] == data
    if rows_in is not None:
        assert r.json["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_err(r, code=None, path=None):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.json is not None, r.stdout
    assert set(r.json.keys()) == {"status", "error_code", "message", "path"}
    assert r.json["status"] == "error"
    assert isinstance(r.json["message"], str)
    assert r.json["message"].startswith("ETL_ERROR:")
    if code is not None:
        assert r.json["error_code"] == code, r.json
    if path is not None:
        assert r.json["path"] == path, r.json


# ---------- spec examples ----------

def test_example1_basic_routing_with_otherwise(run_exec):
    r = run_exec(req(
        [branch(
            br("price < 20", [tag("cheap")], id="cheap"),
            br("otherwise", [tag("premium")], id="otherwise"),
            merge={"strategy": "concat"},
        )],
        [{"id": 1, "price": 10}, {"id": 2, "price": 25}, {"id": 3, "price": 5}],
    ))
    assert_data(r, [
        {"id": 1, "price": 10, "tag": "cheap"},
        {"id": 3, "price": 5, "tag": "cheap"},
        {"id": 2, "price": 25, "tag": "premium"},
    ], rows_in=3)


def test_example2_error_path_inside_branch(run_exec):
    r = run_exec(req(
        [branch(
            br("qty >= 1", [{"op": "select", "columns": ["id", "missing"]}], id="s1"),
            br("otherwise", [], id="otherwise"),
            merge={"strategy": "concat"},
        )],
        [{"id": 1, "qty": 2}],
    ))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[0].branches[0].steps[0].columns[1]")


# ---------- routing semantics ----------

def test_first_match_wins(run_exec):
    r = run_exec(req(
        [branch(
            br("x > 5", [tag("big")]),
            br("x > 0", [tag("pos")]),
            br("otherwise", [tag("other")]),
        )],
        [{"x": 10}, {"x": 3}, {"x": -1}, {"x": 7}],
    ))
    assert_data(r, [
        {"x": 10, "tag": "big"},
        {"x": 7, "tag": "big"},
        {"x": 3, "tag": "pos"},
        {"x": -1, "tag": "other"},
    ], rows_in=4)


def test_unmatched_rows_dropped_without_otherwise(run_exec):
    r = run_exec(req(
        [branch(br("x > 5", [tag("big")]), br("x < 0", [tag("neg")]))],
        [{"x": 10}, {"x": 3}, {"x": -1}, {"x": 0}],
    ))
    assert_data(r, [{"x": 10, "tag": "big"}, {"x": -1, "tag": "neg"}], rows_in=4)


def test_no_rows_match(run_exec):
    r = run_exec(req([branch(br("x > 100"))], [{"x": 1}, {"x": 2}]))
    assert_data(r, [], rows_in=2)


def test_concat_order_follows_declaration_not_input(run_exec):
    r = run_exec(req(
        [branch(br("k == \"b\""), br("k == \"a\""), br("otherwise"))],
        [{"k": "a", "i": 1}, {"k": "c", "i": 2}, {"k": "b", "i": 3},
         {"k": "a", "i": 4}, {"k": "b", "i": 5}],
    ))
    assert_data(r, [
        {"k": "b", "i": 3}, {"k": "b", "i": 5},
        {"k": "a", "i": 1}, {"k": "a", "i": 4},
        {"k": "c", "i": 2},
    ], rows_in=5)


def test_empty_steps_pass_rows_through(run_exec):
    rows = [{"a": 1}, {"a": 2}]
    r = run_exec(req([branch(br("a == 1"), br("otherwise"))], rows))
    assert_data(r, rows, rows_in=2)


def test_only_otherwise_branch(run_exec):
    r = run_exec(req([branch(br("otherwise", [tag("all")]))], [{"a": 1}, {"a": 2}]))
    assert_data(r, [{"a": 1, "tag": "all"}, {"a": 2, "tag": "all"}], rows_in=2)


def test_merge_defaults_to_concat_when_missing(run_exec):
    r = run_exec(req(
        [branch(br("p < 20", [tag("cheap")]), br("otherwise", [tag("premium")]))],
        [{"p": 30}, {"p": 10}],
    ))
    assert_data(r, [{"p": 10, "tag": "cheap"}, {"p": 30, "tag": "premium"}], rows_in=2)


def test_null_or_missing_field_in_when_falls_through(run_exec):
    r = run_exec(req(
        [branch(br("price < 20", [tag("cheap")]), br("otherwise", [tag("other")]))],
        [{"id": 1, "price": None}, {"id": 2}, {"id": 3, "price": 1}],
    ))
    assert_data(r, [
        {"id": 3, "price": 1, "tag": "cheap"},
        {"id": 1, "price": None, "tag": "other"},
        {"id": 2, "tag": "other"},
    ], rows_in=3)


def test_when_with_boolean_logic(run_exec):
    r = run_exec(req(
        [branch(br("a > 0 and b > 0"), br("otherwise", [tag("x")]))],
        [{"a": 1, "b": 1}, {"a": 1, "b": -1}],
    ))
    assert_data(r, [{"a": 1, "b": 1}, {"a": 1, "b": -1, "tag": "x"}], rows_in=2)


def test_branch_sub_pipeline_all_step_types(run_exec):
    r = run_exec(req(
        [branch(
            br("qty > 0", [
                {"op": "map", "as": "total", "expr": "price * qty"},
                {"op": "filter", "where": "total >= 10"},
                {"op": "rename", "from": "total", "to": "amount"},
                {"op": "select", "columns": ["id", "amount"]},
                {"op": "limit", "n": 1},
            ]),
            br("otherwise", [{"op": "select", "columns": ["id"]}]),
        )],
        [{"id": 1, "price": 1, "qty": 2}, {"id": 2, "price": 5, "qty": 3},
         {"id": 3, "price": 4, "qty": 0}, {"id": 4, "price": 10, "qty": 9}],
    ))
    assert_data(r, [{"id": 2, "amount": 15}, {"id": 3}], rows_in=4)


def test_limit_applies_per_branch(run_exec):
    r = run_exec(req(
        [branch(br("g == 1", [{"op": "limit", "n": 1}]),
                br("otherwise", [{"op": "limit", "n": 2}]))],
        [{"g": 1, "i": 1}, {"g": 2, "i": 2}, {"g": 1, "i": 3},
         {"g": 2, "i": 4}, {"g": 2, "i": 5}],
    ))
    assert_data(r, [{"g": 1, "i": 1}, {"g": 2, "i": 2}, {"g": 2, "i": 4}], rows_in=5)


def test_steps_before_and_after_branch(run_exec):
    r = run_exec(req(
        [
            {"op": "map", "as": "total", "expr": "price * qty"},
            branch(br("total >= 50", [tag("big")]), br("otherwise", [tag("small")])),
            {"op": "select", "columns": ["id", "tag"]},
            {"op": "limit", "n": 2},
        ],
        [{"id": 1, "price": 1, "qty": 1}, {"id": 2, "price": 10, "qty": 10},
         {"id": 3, "price": 2, "qty": 2}],
    ))
    assert_data(r, [{"id": 2, "tag": "big"}, {"id": 1, "tag": "small"}], rows_in=3)


def test_branch_output_can_be_filtered_by_later_step(run_exec):
    r = run_exec(req(
        [
            branch(br("x > 1", [tag("hi")]), br("otherwise", [tag("lo")])),
            {"op": "filter", "where": "tag == \"lo\""},
        ],
        [{"x": 2}, {"x": 0}, {"x": 1}],
    ))
    assert_data(r, [{"x": 0, "tag": "lo"}, {"x": 1, "tag": "lo"}], rows_in=3)


def test_nested_branch(run_exec):
    inner = branch(br("b == 1", [tag("a1b1")]), br("otherwise", [tag("a1bX")]))
    r = run_exec(req(
        [branch(br("a == 1", [inner]), br("otherwise", [tag("aX")]))],
        [{"a": 1, "b": 2}, {"a": 2, "b": 1}, {"a": 1, "b": 1}, {"a": 1, "b": 1, "c": 0}],
    ))
    assert_data(r, [
        {"a": 1, "b": 1, "tag": "a1b1"},
        {"a": 1, "b": 1, "c": 0, "tag": "a1b1"},
        {"a": 1, "b": 2, "tag": "a1bX"},
        {"a": 2, "b": 1, "tag": "aX"},
    ], rows_in=4)


def test_op_branch_case_insensitive(run_exec):
    step = branch(br("x > 0", [tag("p")]), br("otherwise"))
    step["op"] = "  Branch "
    r = run_exec(req([step], [{"x": 0}, {"x": 1}]))
    assert_data(r, [{"x": 1, "tag": "p"}, {"x": 0}], rows_in=2)


def test_branch_empty_dataset(run_exec):
    r = run_exec(req([branch(br("x > 0", [tag("p")]), br("otherwise"))], []))
    assert_data(r, [], rows_in=0)


def test_branch_id_optional(run_exec):
    r = run_exec(req(
        [branch({"when": "x > 0", "steps": [tag("p")]}, {"when": "otherwise", "steps": []})],
        [{"x": 1}, {"x": -1}],
    ))
    assert_data(r, [{"x": 1, "tag": "p"}, {"x": -1}], rows_in=2)


def test_rows_in_different_branches_independent(run_exec):
    # a map in one branch must not leak into rows of another branch
    r = run_exec(req(
        [branch(br("x == 1", [{"op": "map", "as": "y", "expr": "x * 10"}]),
                br("otherwise", []))],
        [{"x": 1}, {"x": 2}],
    ))
    assert_data(r, [{"x": 1, "y": 10}, {"x": 2}], rows_in=2)


# ---------- validation ----------

def test_otherwise_not_last_is_malformed(run_exec):
    r = run_exec(req(
        [branch(br("otherwise"), br("x > 0"))], [{"x": 1}],
    ))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_two_otherwise_is_malformed(run_exec):
    r = run_exec(req(
        [branch(br("x > 0"), br("otherwise"), br("otherwise"))], [{"x": 1}],
    ))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_malformed_path_uses_step_index(run_exec):
    r = run_exec(req(
        [{"op": "limit", "n": 5}, branch(br("otherwise"), br("otherwise"))], [{"x": 1}],
    ))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[1].branches")


def test_nested_malformed_branch_path(run_exec):
    inner = branch(br("otherwise"), br("x > 0"))
    r = run_exec(req([branch(br("x > 0", [inner]), br("otherwise"))], [{"x": 1}]))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches[0].steps[0].branches")


def test_malformed_branch_reported_without_execute(run):
    r = run(req([branch(br("otherwise"), br("x > 0"))], [{"x": 1}]))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_otherwise_not_last_malformed_even_with_empty_dataset(run_exec):
    r = run_exec(req([branch(br("otherwise"), br("x > 0"))], []))
    assert_err(r, "MALFORMED_STEP", "pipeline.steps[0].branches")


def test_missing_branches_is_schema_error(run_exec):
    r = run_exec(req([{"op": "branch"}], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].branches"), r.json


def test_branches_not_array_is_schema_error(run_exec):
    r = run_exec(req([{"op": "branch", "branches": {"when": "otherwise"}}], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].branches"), r.json


def test_empty_branches_is_error(run_exec):
    r = run_exec(req([{"op": "branch", "branches": []}], [{"x": 1}]))
    assert_err(r)
    assert r.json["error_code"] in ("SCHEMA_VALIDATION_FAILED", "MALFORMED_STEP"), r.json
    assert r.json["path"].startswith("pipeline.steps[0].branches"), r.json


def test_branch_missing_when_is_schema_error(run_exec):
    r = run_exec(req([branch({"steps": []})], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].branches[0]"), r.json


def test_branch_when_not_string_is_schema_error(run_exec):
    r = run_exec(req([branch(br("x > 0"), {"when": 5, "steps": []})], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].branches[1]"), r.json


def test_branch_steps_not_array_is_schema_error(run_exec):
    r = run_exec(req([branch({"when": "x > 0", "steps": "nope"})], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].branches[0]"), r.json


def test_branch_element_not_object_is_schema_error(run_exec):
    r = run_exec(req([branch(br("x > 0"), "otherwise")], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].branches[1]"), r.json


def test_branch_id_not_string_is_schema_error(run_exec):
    r = run_exec(req([branch({"id": 7, "when": "x > 0", "steps": []})], [{"x": 1}]))
    assert_err(r, "SCHEMA_VALIDATION_FAILED")
    assert r.json["path"].startswith("pipeline.steps[0].branches[0]"), r.json


def test_merge_strategy_other_than_concat_is_error(run_exec):
    r = run_exec(req([branch(br("otherwise"), merge={"strategy": "union"})], [{"x": 1}]))
    assert_err(r)
    assert r.json["path"].startswith("pipeline.steps[0].merge"), r.json


def test_bad_when_expression(run_exec):
    r = run_exec(req([branch(br("x > 0"), br("x ** 2"))], [{"x": 1}]))
    assert_err(r, "BAD_EXPR", "pipeline.steps[0].branches[1].when")


def test_unknown_op_inside_branch(run_exec):
    r = run_exec(req([branch(br("x > 0", [{"op": "explode"}]))], [{"x": 1}]))
    assert_err(r, "UNKNOWN_OP", "pipeline.steps[0].branches[0].steps[0].op")


def test_schema_error_inside_branch_step(run_exec):
    r = run_exec(req(
        [branch(br("x > 0", [tag("a"), {"op": "limit", "n": -1}]))], [{"x": 1}],
    ))
    assert_err(r, "SCHEMA_VALIDATION_FAILED", "pipeline.steps[0].branches[0].steps[1].n")


def test_bad_expr_inside_branch_step(run_exec):
    r = run_exec(req(
        [branch(br("x > 0"), br("otherwise", [{"op": "filter", "where": "x ** 2"}]))],
        [{"x": 1}],
    ))
    assert_err(r, "BAD_EXPR", "pipeline.steps[0].branches[1].steps[0].where")


def test_unknown_op_inside_branch_without_execute(run):
    r = run(req([branch(br("x > 0", [{"op": "explode"}]))], [{"x": 1}]))
    assert_err(r, "UNKNOWN_OP", "pipeline.steps[0].branches[0].steps[0].op")


# ---------- execution error paths ----------

def test_missing_column_in_second_branch_path(run_exec):
    r = run_exec(req(
        [{"op": "limit", "n": 10},
         branch(br("x > 5"), br("otherwise", [tag("t"), {"op": "rename", "from": "nope", "to": "z"}]))],
        [{"x": 1}],
    ))
    assert_err(r, "MISSING_COLUMN", "pipeline.steps[1].branches[1].steps[1].mapping.nope")


def test_missing_column_in_nested_branch_path(run_exec):
    inner = branch(br("y == 1", [{"op": "select", "columns": ["q"]}]))
    r = run_exec(req([branch(br("x == 1"), br("otherwise", [inner]))], [{"x": 2, "y": 1}]))
    assert_err(r, "MISSING_COLUMN",
               "pipeline.steps[0].branches[1].steps[0].branches[0].steps[0].columns[0]")


def test_execution_failure_inside_branch_path(run_exec):
    r = run_exec(req(
        [branch(br("x > 0", [{"op": "map", "as": "y", "expr": "s * 2"}]))],
        [{"x": 1, "s": "text"}],
    ))
    assert_err(r, "EXECUTION_FAILED", "pipeline.steps[0].branches[0].steps[0].expr")


def test_execution_failure_in_when_path(run_exec):
    r = run_exec(req([branch(br("s * 2 > 0"), br("otherwise"))], [{"s": "text"}]))
    assert_err(r, "EXECUTION_FAILED", "pipeline.steps[0].branches[0].when")


# ---------- normalization (no --execute) ----------

def test_normalize_branch_step(run):
    r = run(req(
        [{"op": "BRANCH",
          "branches": [
              {"id": "cheap", "when": "price < 20",
               "steps": [{"op": " Map ", "as": " tag ", "expr": "\"cheap\""}]},
              {"id": "rest", "when": "otherwise", "steps": []},
          ],
          "merge": {"strategy": "concat"}}],
        [{"price": 1}],
    ))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert r.json["status"] == "ok"
    step = r.json["normalized"]["steps"][0]
    assert step["op"] == "branch"
    assert step["merge"] == {"strategy": "concat"}
    assert len(step["branches"]) == 2
    b0, b1 = step["branches"]
    assert b0["id"] == "cheap"
    assert b0["when"] == "price < 20"
    assert b0["steps"] == [{"op": "map", "as": "tag", "expr": "\"cheap\""}]
    assert b1["id"] == "rest"
    assert b1["when"] == "otherwise"
    assert b1["steps"] == []


def test_normalize_branch_merge_default(run):
    r = run(req([branch(br("x > 0"), br("otherwise"))], [{"x": 1}]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    step = r.json["normalized"]["steps"][0]
    assert step["op"] == "branch"
    assert step["merge"] == {"strategy": "concat"}


def test_normalize_nested_branch(run):
    inner = {"op": "Branch", "branches": [{"when": "y > 0", "steps": [{"op": "LIMIT", "n": 1}]}]}
    r = run(req([branch(br("x > 0", [inner]))], [{"x": 1, "y": 1}]))
    assert r.returncode == 0, (r.stdout, r.stderr)
    nested = r.json["normalized"]["steps"][0]["branches"][0]["steps"][0]
    assert nested["op"] == "branch"
    assert nested["branches"][0]["steps"] == [{"op": "limit", "n": 1}]
    assert nested["merge"] == {"strategy": "concat"}
