"""Acceptance tests for checkpoint 5: composable pipeline library
(top-level `library` + `compose`)."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


class Res:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.data = None
        try:
            self.data = json.loads(proc.stdout)
        except Exception:
            pass


def run_raw(body, args):
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        input=json.dumps(body),
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    return Res(proc)


def run(library, compose, dataset, execute=True, extra=None):
    body = {"compose": compose, "dataset": dataset}
    if library is not None:
        body["library"] = library
    if extra:
        body.update(extra)
    args = ["--execute=true"] if execute else ["--execute=false"]
    return run_raw(body, args)


def assert_ok(res, data, rows_in):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "ok", res.data
    assert res.data["data"] == data
    assert res.data["metrics"] == {"rows_in": rows_in, "rows_out": len(data)}


def assert_normalized(res, steps):
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data == {"status": "ok", "normalized": {"steps": steps}}


def assert_error(res, code, path=None):
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.data is not None, res.stdout
    assert res.data["status"] == "error", res.data
    assert res.data["error_code"] == code, res.data
    assert isinstance(res.data.get("message"), str)
    assert res.data["message"].startswith("ETL_ERROR:"), res.data
    if path is not None:
        assert res.data["path"] == path, res.data


def lib(ns_defs):
    return {ns: {"defs": defs} for ns, defs in ns_defs.items()}


STATS_LIB = lib({
    "stats": {
        "Normalize": {"steps": [
            {"op": "map", "as": "z", "expr": "(x - params.mu) / params.s"}
        ]},
        "KeepZ": {"steps": [{"op": "select", "columns": ["id", "z"]}]},
    }
})

TAGS_LIB = lib({
    "tags": {"Label": {"steps": [{"op": "map", "as": "tag", "expr": "params.label"}]}}
})


# ---------------------------------------------------------------- examples


def test_example_1_basic_library_composition_with_params():
    res = run(
        STATS_LIB,
        [{"ref": "stats:Normalize", "params": {"mu": 10, "s": 5}}, {"ref": "stats:KeepZ"}],
        [{"id": 1, "x": 15}, {"id": 2, "x": 5}],
    )
    assert_ok(res, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], 2)


def test_example_1_with_bare_execute_flag():
    body = {
        "library": STATS_LIB,
        "compose": [
            {"ref": "stats:Normalize", "params": {"mu": 10, "s": 5}},
            {"ref": "stats:KeepZ"},
        ],
        "dataset": [{"id": 1, "x": 15}, {"id": 2, "x": 5}],
    }
    res = run_raw(body, ["--execute"])
    assert_ok(res, [{"id": 1, "z": 1}, {"id": 2, "z": -1}], 2)


def test_example_2_mix_inline_and_library_ref():
    res = run(
        TAGS_LIB,
        [
            {"steps": [{"op": "map", "as": "y", "expr": "x * 2"}]},
            {"ref": "tags:Label", "params": {"label": "A"}},
        ],
        [{"id": 1, "x": 3}],
    )
    assert_ok(res, [{"id": 1, "x": 3, "y": 6, "tag": "A"}], 1)


def test_example_3_unknown_namespace():
    res = run(
        lib({"stats": {}}),
        [{"ref": "metrics:Normalize"}],
        [{"id": 1, "x": 0}],
    )
    assert_error(res, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_example_4_normalize_mode():
    res = run(
        lib({"ops": {"AddX": {"steps": [{"op": "map", "as": "x", "expr": "1"}]}}}),
        [{"ref": "ops:AddX"}, {"steps": [{"op": "Select", "columns": ["x"]}]}],
        [],
        execute=False,
    )
    assert_normalized(res, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ])


def test_normalize_mode_is_default_without_flag():
    body = {
        "library": lib({"ops": {"AddX": {"steps": [{"op": "map", "as": "x", "expr": "1"}]}}}),
        "compose": [{"ref": "ops:AddX"}, {"steps": [{"op": "Select", "columns": ["x"]}]}],
        "dataset": [],
    }
    res = run_raw(body, [])
    assert_normalized(res, [
        {"op": "map", "as": "x", "expr": "1"},
        {"op": "select", "columns": ["x"]},
    ])


# ---------------------------------------------------------- normalization


def test_normalize_mode_keeps_params_as_expressions():
    res = run(
        TAGS_LIB,
        [
            {"steps": [{"op": "map", "as": "y", "expr": "x * 2"}]},
            {"ref": "tags:Label", "params": {"label": "A"}},
        ],
        [{"id": 1, "x": 3}],
        execute=False,
    )
    assert_normalized(res, [
        {"op": "map", "as": "y", "expr": "x * 2"},
        {"op": "map", "as": "tag", "expr": "params.label"},
    ])


def test_normalize_mode_expands_multi_step_defs_in_order():
    library = lib({
        "a": {"Two": {"steps": [
            {"op": "FILTER", "where": "x > 1"},
            {"op": " map ", "as": " y ", "expr": "x + 1"},
        ]}},
        "b": {"Cut": {"steps": [{"op": "limit", "n": 5}]}},
    })
    res = run(
        library,
        [
            {"ref": "b:Cut"},
            {"steps": [{"op": "rename", "from": "x", "to": "w"}, {"op": "select", "columns": ["w"]}]},
            {"ref": "a:Two"},
        ],
        [],
        execute=False,
    )
    assert res.returncode == 0, (res.stdout, res.stderr)
    steps = res.data["normalized"]["steps"]
    assert [s["op"] for s in steps] == ["limit", "rename", "select", "filter", "map"]
    assert steps[3] == {"op": "filter", "where": "x > 1"}
    assert steps[4] == {"op": "map", "as": "y", "expr": "x + 1"}


def test_same_ref_used_twice_expands_twice():
    library = lib({"ops": {"Inc": {"steps": [{"op": "map", "as": "x", "expr": "x + 1"}]}}})
    res = run(library, [{"ref": "ops:Inc"}, {"ref": "ops:Inc"}], [], execute=False)
    assert_normalized(res, [
        {"op": "map", "as": "x", "expr": "x + 1"},
        {"op": "map", "as": "x", "expr": "x + 1"},
    ])


# --------------------------------------------------------------- execution


def test_same_ref_with_different_params():
    library = lib({"ops": {"Set": {"steps": [
        {"op": "map", "as": "x", "expr": "x * params.k + params.c"}
    ]}}})
    res = run(
        library,
        [
            {"ref": "ops:Set", "params": {"k": 2, "c": 0}},
            {"ref": "ops:Set", "params": {"k": 1, "c": 3}},
        ],
        [{"x": 1}, {"x": 4}],
    )
    assert_ok(res, [{"x": 5}, {"x": 11}], 2)


def test_missing_params_defaults_to_empty_and_yields_null():
    res = run(TAGS_LIB, [{"ref": "tags:Label"}], [{"id": 1}])
    assert_ok(res, [{"id": 1, "tag": None}], 1)


def test_missing_param_key_yields_null():
    res = run(TAGS_LIB, [{"ref": "tags:Label", "params": {"other": 1}}], [{"id": 1}])
    assert_ok(res, [{"id": 1, "tag": None}], 1)


def test_params_do_not_leak_to_next_compose_item():
    res = run(
        TAGS_LIB,
        [
            {"ref": "tags:Label", "params": {"label": "A"}},
            {"steps": [{"op": "map", "as": "after", "expr": "params.label"}]},
            {"ref": "tags:Label"},
        ],
        [{"id": 1}],
    )
    assert_ok(res, [{"id": 1, "tag": None, "after": None}], 1)


def test_params_in_filter_changes_row_count():
    library = lib({"q": {"AtLeast": {"steps": [{"op": "filter", "where": "v >= params.min"}]}}})
    res = run(
        library,
        [{"ref": "q:AtLeast", "params": {"min": 3}}],
        [{"v": 1}, {"v": 3}, {"v": 5}, {"v": 2}],
    )
    assert_ok(res, [{"v": 3}, {"v": 5}], 4)


def test_string_and_boolean_params():
    library = lib({"q": {"Pick": {"steps": [
        {"op": "filter", "where": "kind == params.kind && params.on"},
        {"op": "select", "columns": ["id"]},
    ]}}})
    res = run(
        library,
        [{"ref": "q:Pick", "params": {"kind": "a", "on": True}}],
        [{"id": 1, "kind": "a"}, {"id": 2, "kind": "b"}, {"id": 3, "kind": "a"}],
    )
    assert_ok(res, [{"id": 1}, {"id": 3}], 3)


def test_multiple_namespaces_and_inline_fragments():
    library = lib({
        "clean": {"Drop": {"steps": [{"op": "filter", "where": "x != null"}]}},
        "shape": {"Keep": {"steps": [{"op": "select", "columns": ["id", "y"]}]}},
    })
    res = run(
        library,
        [
            {"ref": "clean:Drop"},
            {"steps": [{"op": "map", "as": "y", "expr": "x * 10"}, {"op": "limit", "n": 2}]},
            {"ref": "shape:Keep"},
        ],
        [{"id": 1, "x": 1}, {"id": 2, "x": None}, {"id": 3, "x": 3}, {"id": 4, "x": 4}],
    )
    assert_ok(res, [{"id": 1, "y": 10}, {"id": 3, "y": 30}], 4)


def test_empty_dataset_executes():
    res = run(STATS_LIB, [{"ref": "stats:Normalize", "params": {"mu": 0, "s": 1}}], [])
    assert_ok(res, [], 0)


def test_unused_library_definitions_allowed():
    library = lib({
        "used": {"A": {"steps": [{"op": "limit", "n": 1}]}},
        "unused": {"B": {"steps": [{"op": "select", "columns": ["id"]}]}},
    })
    res = run(library, [{"ref": "used:A"}], [{"id": 1, "x": 1}, {"id": 2, "x": 2}])
    assert_ok(res, [{"id": 1, "x": 1}], 2)


def test_inline_only_compose_without_library():
    res = run(
        None,
        [{"steps": [{"op": "map", "as": "y", "expr": "x + 1"}]}],
        [{"x": 1}],
    )
    assert_ok(res, [{"x": 1, "y": 2}], 1)


def test_branch_inside_library_def():
    library = lib({"b": {"Split": {"steps": [{
        "op": "branch",
        "branches": [
            {"when": "x > params.t", "steps": [{"op": "map", "as": "big", "expr": "true"}]},
            {"when": "otherwise", "steps": [{"op": "map", "as": "big", "expr": "false"}]},
        ],
    }]}}})
    res = run(library, [{"ref": "b:Split", "params": {"t": 2}}], [{"x": 1}, {"x": 3}])
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert sorted(res.data["data"], key=lambda r: r["x"]) == [
        {"x": 1, "big": False},
        {"x": 3, "big": True},
    ]
    assert res.data["metrics"] == {"rows_in": 2, "rows_out": 2}


# ------------------------------------------------------------------ errors


def test_unknown_lib_ref():
    res = run(STATS_LIB, [{"ref": "stats:Missing"}], [{"id": 1, "x": 0}])
    assert_error(res, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_lib_ref_in_normalize_mode():
    res = run(STATS_LIB, [{"ref": "stats:Missing"}], [], execute=False)
    assert_error(res, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_unknown_namespace_in_normalize_mode():
    res = run(STATS_LIB, [{"ref": "nope:Normalize"}], [], execute=False)
    assert_error(res, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_unknown_namespace_at_later_position():
    res = run(
        STATS_LIB,
        [{"ref": "stats:KeepZ"}, {"steps": [{"op": "limit", "n": 1}]}, {"ref": "other:X"}],
        [{"id": 1, "z": 0}],
    )
    assert_error(res, "UNKNOWN_NAMESPACE", "compose[2].ref")


def test_unknown_lib_ref_at_later_position():
    res = run(
        STATS_LIB,
        [{"ref": "stats:KeepZ"}, {"ref": "stats:keepz"}],
        [{"id": 1, "z": 0}],
    )
    assert_error(res, "UNKNOWN_LIB_REF", "compose[1].ref")


def test_namespace_is_case_sensitive():
    res = run(STATS_LIB, [{"ref": "Stats:KeepZ"}], [{"id": 1, "z": 0}])
    assert_error(res, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_definition_name_is_case_sensitive():
    res = run(STATS_LIB, [{"ref": "stats:KEEPZ"}], [{"id": 1, "z": 0}])
    assert_error(res, "UNKNOWN_LIB_REF", "compose[0].ref")


def test_ref_without_library_is_unknown_namespace():
    res = run(None, [{"ref": "stats:KeepZ"}], [{"id": 1}])
    assert_error(res, "UNKNOWN_NAMESPACE", "compose[0].ref")


def test_compose_and_pipeline_steps_are_mutually_exclusive():
    res = run(
        STATS_LIB,
        [{"ref": "stats:KeepZ"}],
        [{"id": 1, "z": 0}],
        extra={"pipeline": {"steps": [{"op": "limit", "n": 1}]}},
    )
    assert_error(res, "SCHEMA_VALIDATION_FAILED")


def test_params_must_be_object():
    res = run(TAGS_LIB, [{"ref": "tags:Label", "params": ["A"]}], [{"id": 1}])
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "compose[0].params")


def test_params_string_rejected():
    res = run(TAGS_LIB, [{"ref": "tags:Label", "params": "A"}], [{"id": 1}], execute=False)
    assert_error(res, "SCHEMA_VALIDATION_FAILED", "compose[0].params")


def test_pipeline_steps_still_work_without_compose():
    body = {
        "pipeline": {"steps": [{"op": "map", "as": "y", "expr": "x + 1"}]},
        "dataset": [{"x": 1}],
    }
    res = run_raw(body, ["--execute=true"])
    assert_ok(res, [{"x": 1, "y": 2}], 1)
