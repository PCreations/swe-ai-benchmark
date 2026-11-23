"""QA round 1: absorption must also apply when the absorbed term is
reached through an internal wire (single- or multi-fanout), and in all
pipelines.  The output must not contain any OR(x, AND(x, ...)) or
AND(x, OR(x, ...)) pattern once wire references are resolved."""
import json

import pytest

from test_opt import (opt, assert_check_ok, assert_equiv, parse_expr, walk,
                      show, read, structural_violations)


def resolve(e, defs, depth=0):
    """Inline wire definitions so cross-assignment patterns become visible."""
    if e[0] == "ref" and e[1] in defs and depth < 50:
        return resolve(defs[e[1]], defs, depth + 1)
    if e[0] == "call":
        return ("call", e[1], [resolve(a, defs, depth) for a in e[2]])
    return e


def absorption_violations(circuit):
    wires = {w["name"] for w in circuit["wires"]}
    exprs = {a["lhs"]: parse_expr(a["rhs"]) for a in circuit["assignments"]}
    defs = {k: v for k, v in exprs.items() if k in wires}
    out = []
    for lhs, root in exprs.items():
        for e in walk(resolve(root, defs)):
            if e[0] != "call" or e[1] not in ("AND", "OR"):
                continue
            dual = "OR" if e[1] == "AND" else "AND"
            args = e[2]
            keys = [show(a) for a in args]
            for j, a in enumerate(args):
                if a[0] == "call" and a[1] == dual:
                    inner = {show(x) for x in a[2]}
                    for i, k in enumerate(keys):
                        if i != j and k in inner:
                            out.append(f"{lhs}: absorption in {show(e)}")
    return out


def run_opt(run, circ, tmp_path, src, *extra):
    name = circ(src, "src.circ")
    opt(run, name, "out.json", *extra)
    assert_check_ok(run, "out.json")
    assert_equiv(run, name, "out.json")
    return json.loads(read(tmp_path, "out.json"))


CASES = {
    "or_single_fanout": ("input a b\noutput y\nwire t\n"
                         "t = AND(a, b)\ny = OR(a, t)\n"),
    "and_single_fanout": ("input a b\noutput y\nwire t\n"
                          "t = OR(b, a)\ny = AND(t, a)\n"),
    "or_shared_wire": ("input a b c\noutput y z\nwire t\n"
                       "t = AND(a, b)\ny = OR(a, t)\nz = XOR(t, c)\n"),
    "and_shared_wire": ("input a b c\noutput y z\nwire t\n"
                        "t = OR(a, b)\ny = AND(a, t)\nz = XOR(t, c)\n"),
}


@pytest.mark.parametrize("pipeline", ["default", "clean", "area", "depth"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_absorption_through_wire(run, circ, tmp_path, case, pipeline):
    data = run_opt(run, circ, tmp_path, CASES[case], "--pipeline", pipeline)
    assert absorption_violations(data) == [], data["assignments"]
    assert structural_violations(data) == []
    rhs = {a["lhs"]: a["rhs"] for a in data["assignments"]}
    assert rhs["y"] == "a", rhs


def test_absorption_through_wire_multiple_terms(run, circ, tmp_path):
    src = ("input a b c d\noutput y\nwire t u\n"
           "t = AND(a, b)\nu = OR(c, d)\ny = AND(OR(t, a, d), u, c)\n")
    data = run_opt(run, circ, tmp_path, src)
    assert absorption_violations(data) == [], data["assignments"]
    assert structural_violations(data) == []
    # c AND (c OR d) = c; (a OR ab OR d) = (a OR d): both wires become dead.
    assert data["wires"] == [], data["assignments"]
    rhs = {a["lhs"]: a["rhs"] for a in data["assignments"]}
    assert sorted(rhs) == ["y"]
    y = parse_expr(rhs["y"])
    assert y[0] == "call" and y[1] == "AND" and len(y[2]) == 2, rhs
    assert sorted(show(a).replace(" ", "") for a in y[2]) == \
        sorted(["c", "OR(a,d)"]), rhs


def test_absorption_vector_through_wire(run, circ, tmp_path):
    src = ("input a[3:0] b[3:0]\noutput y[3:0]\nwire t[3:0]\n"
           "t = AND(b, a)\ny = OR(t, a)\n")
    data = run_opt(run, circ, tmp_path, src)
    assert absorption_violations(data) == [], data["assignments"]
    rhs = {a["lhs"]: a["rhs"] for a in data["assignments"]}
    assert rhs["y"] == "a", rhs
