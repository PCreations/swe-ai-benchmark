"""Additional edge-case tests for params member access in expressions."""
from test_subpipelines import call, d, error, execute


def test_params_outside_def_is_null():
    data = execute({}, [{"op": "map", "as": "p", "expr": "params.x"}], [{"id": 1}])
    assert data == [{"id": 1, "p": None}]


def test_unbound_param_is_null_inside_def():
    defs = {"M": d({"op": "map", "as": "p", "expr": "params.missing"})}
    data = execute(defs, [call("M", {"x": 1})], [{"id": 1}])
    assert data == [{"id": 1, "p": None}]


def test_bare_params_is_bad_expr():
    defs = {"M": d({"op": "map", "as": "p", "expr": "params + 1"})}
    out = error(defs, [call("M", {})], [{"id": 1}])
    assert out["error_code"] == "BAD_EXPR"
    assert out["path"] == "defs[M].steps[0].expr"


def test_params_not_leaked_into_nested_call():
    defs = {
        "Outer": d(call("Inner", {})),
        "Inner": d({"op": "map", "as": "v", "expr": "params.n"}),
    }
    data = execute(defs, [call("Outer", {"n": 3})], [{"id": 1}])
    assert data == [{"id": 1, "v": None}]
