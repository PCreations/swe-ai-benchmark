import functools
import itertools
import json

import pytest

ADDER = """input a b cin
output sum cout
wire t1 t2 t3

t1 = XOR(a, b)
sum = XOR(t1, cin)
t2 = AND(a, b)
t3 = AND(cin, t1)
cout = OR(t2, t3)
"""


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", "%s=%s" % (k, v)]
    return args


def eval_json(run, path, extra):
    r = run(["eval", path.name, *extra, "--json"], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is True
    assert obj["command"] == "eval"
    assert obj["mode"] == "2val"
    assert obj["radix"] == "bin"
    return obj


def outputs_map(obj):
    return {o["name"]: o["value"] for o in obj["outputs"]}


def eval_err(run, path, extra, etype, code):
    r = run(["eval", path.name, *extra, "--json"], cwd=path.parent)
    assert r.code == code, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["command"] == "eval"
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype, obj
    assert isinstance(obj["error"]["message"], str) and obj["error"]["message"]
    return obj


# ---------------------------------------------------------------------------
# Spec example
# ---------------------------------------------------------------------------


def test_spec_example_text(run, circ):
    p = circ(ADDER, "adder.circ")
    r = run(["eval", p.name, *sets(a=1, b=0, cin=1)], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "cout=1\nsum=0\n"


def test_spec_example_json(run, circ):
    p = circ(ADDER, "adder.circ")
    r = run(["eval", p.name, *sets(a=1, b=0, cin=1), "--json"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert json.loads(r.out) == {
        "ok": True,
        "command": "eval",
        "mode": "2val",
        "radix": "bin",
        "outputs": [
            {"name": "cout", "msb": 0, "lsb": 0, "value": "1"},
            {"name": "sum", "msb": 0, "lsb": 0, "value": "0"},
        ],
    }


def test_json_flag_before_command(run, circ):
    p = circ(ADDER, "adder.circ")
    r = run(["--json", "eval", p.name, *sets(a=1, b=1, cin=0)], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert outputs_map(obj) == {"cout": "1", "sum": "0"}


@pytest.mark.parametrize("a,b,cin", list(itertools.product([0, 1], repeat=3)))
def test_full_adder_truth_table(run, circ, a, b, cin):
    p = circ(ADDER, "adder.circ")
    obj = eval_json(run, p, sets(a=a, b=b, cin=cin))
    total = a + b + cin
    assert obj["outputs"] == [
        {"name": "cout", "msb": 0, "lsb": 0, "value": str(total >> 1)},
        {"name": "sum", "msb": 0, "lsb": 0, "value": str(total & 1)},
    ]


def test_full_adder_truth_table_text(run, circ):
    p = circ(ADDER, "adder.circ")
    for a, b, cin in itertools.product([0, 1], repeat=3):
        r = run(["eval", p.name, *sets(a=a, b=b, cin=cin)], cwd=p.parent)
        assert r.code == 0, (r.out, r.err)
        total = a + b + cin
        assert r.out.splitlines() == ["cout=%d" % (total >> 1), "sum=%d" % (total & 1)]


# ---------------------------------------------------------------------------
# Operator semantics
# ---------------------------------------------------------------------------

OPS = {
    "AND": lambda xs: int(all(xs)),
    "OR": lambda xs: int(any(xs)),
    "XOR": lambda xs: functools.reduce(lambda x, y: x ^ y, xs),
    "NAND": lambda xs: 1 - int(all(xs)),
    "NOR": lambda xs: 1 - int(any(xs)),
    "XNOR": lambda xs: 1 - functools.reduce(lambda x, y: x ^ y, xs),
}


@pytest.mark.parametrize("op", sorted(OPS))
@pytest.mark.parametrize("n", [2, 3, 4])
def test_nary_operator_truth_tables(run, circ, op, n):
    names = ["i%d" % k for k in range(n)]
    p = circ("input %s\noutput y\ny = %s(%s)\n" % (" ".join(names), op, ", ".join(names)))
    for vals in itertools.product([0, 1], repeat=n):
        obj = eval_json(run, p, sets(**dict(zip(names, vals))))
        assert obj["outputs"] == [
            {"name": "y", "msb": 0, "lsb": 0, "value": str(OPS[op](vals))}
        ], (op, vals)


@pytest.mark.parametrize("a", [0, 1])
def test_not_and_buf(run, circ, a):
    p = circ("input a\noutput n b\nn = NOT(a)\nb = BUF(a)\n")
    obj = eval_json(run, p, sets(a=a))
    assert outputs_map(obj) == {"b": str(a), "n": str(1 - a)}


def test_lowercase_operators(run, circ):
    p = circ("input a b\noutput y z\ny = nand(a, b)\nz = Xnor(a, b)\n")
    obj = eval_json(run, p, sets(a=1, b=0))
    assert outputs_map(obj) == {"y": "1", "z": "0"}


def test_literals(run, circ):
    p = circ(
        "input a\noutput k0 k1 x y\n"
        "k0 = 0\nk1 = 1\nx = AND(a, 1)\ny = OR(a, 0, NOT(1))\n"
    )
    obj = eval_json(run, p, sets(a=1))
    assert outputs_map(obj) == {"k0": "0", "k1": "1", "x": "1", "y": "1"}
    obj = eval_json(run, p, sets(a=0))
    assert outputs_map(obj) == {"k0": "0", "k1": "1", "x": "0", "y": "0"}


def test_nested_expressions(run, circ):
    p = circ("input a b c\noutput y\ny = OR(AND(a, NOT(b)), XOR(b, c, NAND(a, c)))\n")
    for a, b, c in itertools.product([0, 1], repeat=3):
        exp = (a & (1 - b)) | (b ^ c ^ (1 - (a & c)))
        obj = eval_json(run, p, sets(a=a, b=b, c=c))
        assert outputs_map(obj) == {"y": str(exp)}, (a, b, c)


def test_output_used_by_other_output_and_wire_chain(run, circ):
    # assignments are written out of dependency order
    p = circ(
        "input a b\noutput y z\nwire w1 w2\n"
        "z = NOT(y)\n"
        "y = AND(w2, b)\n"
        "w2 = BUF(w1)\n"
        "w1 = OR(a, b)\n"
    )
    for a, b in itertools.product([0, 1], repeat=2):
        y = (a | b) & b
        obj = eval_json(run, p, sets(a=a, b=b))
        assert outputs_map(obj) == {"y": str(y), "z": str(1 - y)}


def test_output_directly_from_input(run, circ):
    p = circ("input a\noutput y\ny = a\n")
    assert outputs_map(eval_json(run, p, sets(a=1))) == {"y": "1"}
    assert outputs_map(eval_json(run, p, sets(a=0))) == {"y": "0"}


def test_wires_not_reported(run, circ):
    p = circ(ADDER)
    obj = eval_json(run, p, sets(a=0, b=0, cin=0))
    assert [o["name"] for o in obj["outputs"]] == ["cout", "sum"]
    r = run(["eval", p.name, *sets(a=0, b=0, cin=0)], cwd=p.parent)
    assert r.out == "cout=0\nsum=0\n"


def test_outputs_sorted_by_name(run, circ):
    p = circ("input a\noutput zeta Alpha b10 b2 mid\n"
             "zeta = a\nAlpha = NOT(a)\nb10 = 1\nb2 = 0\nmid = BUF(a)\n")
    names = sorted(["zeta", "Alpha", "b10", "b2", "mid"])
    obj = eval_json(run, p, sets(a=1))
    assert [o["name"] for o in obj["outputs"]] == names
    r = run(["eval", p.name, *sets(a=1)], cwd=p.parent)
    assert r.code == 0
    assert [ln.split("=")[0] for ln in r.out.splitlines()] == names
    vals = {"zeta": "1", "Alpha": "0", "b10": "1", "b2": "0", "mid": "1"}
    assert r.out.splitlines() == ["%s=%s" % (n, vals[n]) for n in names]


def test_set_order_irrelevant(run, circ):
    p = circ(ADDER)
    r1 = run(["eval", p.name, "--set", "cin=1", "--set", "a=1", "--set", "b=1"], cwd=p.parent)
    r2 = run(["eval", p.name, "--set", "b=1", "--set", "cin=1", "--set", "a=1"], cwd=p.parent)
    assert r1.code == 0 and r2.code == 0
    assert r1.out == r2.out == "cout=1\nsum=1\n"


def test_flags_before_file(run, circ):
    p = circ(ADDER)
    r = run(["eval", "--set", "a=1", "--set", "b=0", p.name, "--set", "cin=0"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "cout=0\nsum=1\n"


def test_circuit_without_inputs(run, circ):
    p = circ("output y z\ny = 1\nz = NOT(y)\n")
    obj = eval_json(run, p, [])
    assert outputs_map(obj) == {"y": "1", "z": "0"}


# ---------------------------------------------------------------------------
# --default
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("d", ["0", "1"])
def test_default_fills_all_inputs(run, circ, d):
    p = circ(ADDER)
    obj = eval_json(run, p, ["--default", d])
    if d == "0":
        assert outputs_map(obj) == {"cout": "0", "sum": "0"}
    else:
        assert outputs_map(obj) == {"cout": "1", "sum": "1"}


def test_default_does_not_override_set(run, circ):
    p = circ(ADDER)
    obj = eval_json(run, p, ["--default", "1", *sets(a=0)])
    # a=0, b=1, cin=1
    assert outputs_map(obj) == {"cout": "1", "sum": "0"}
    obj = eval_json(run, p, [*sets(b=1), "--default", "0"])
    # a=0, b=1, cin=0
    assert outputs_map(obj) == {"cout": "0", "sum": "1"}


def test_default_text_mode(run, circ):
    p = circ(ADDER)
    r = run(["eval", p.name, "--default", "1"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "cout=1\nsum=1\n"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


def test_missing_input_error(run, circ):
    p = circ(ADDER)
    eval_err(run, p, sets(a=1, b=0), "MissingInputError", 1)


def test_missing_all_inputs(run, circ):
    p = circ(ADDER)
    eval_err(run, p, [], "MissingInputError", 1)


def test_missing_input_plain_mode(run, circ):
    p = circ(ADDER)
    r = run(["eval", p.name, *sets(a=1)], cwd=p.parent)
    assert r.code == 1
    assert "MissingInputError" in r.err
    assert r.out == ""


def test_unknown_input_error(run, circ):
    p = circ(ADDER)
    eval_err(run, p, sets(a=1, b=0, cin=1, bogus=1), "UnknownInputError", 1)


def test_set_on_output_or_wire_is_unknown_input(run, circ):
    p = circ(ADDER)
    eval_err(run, p, sets(a=1, b=0, cin=1, sum=1), "UnknownInputError", 1)
    eval_err(run, p, sets(a=1, b=0, cin=1, t1=0), "UnknownInputError", 1)


def test_unknown_input_case_sensitive(run, circ):
    p = circ(ADDER)
    eval_err(run, p, sets(a=1, b=0, cin=1, A=1), "UnknownInputError", 1)


def test_unknown_input_plain_mode(run, circ):
    p = circ(ADDER)
    r = run(["eval", p.name, *sets(a=1, b=0, cin=1, bogus=1)], cwd=p.parent)
    assert r.code == 1
    assert "UnknownInputError" in r.err


def test_allow_extra_ignores_unknown(run, circ):
    p = circ(ADDER)
    obj = eval_json(run, p, ["--allow-extra", *sets(a=1, b=0, cin=1, bogus=1)])
    assert outputs_map(obj) == {"cout": "1", "sum": "0"}
    r = run(["eval", p.name, *sets(a=1, b=1, cin=1, zz=0), "--allow-extra"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "cout=1\nsum=1\n"


def test_allow_extra_still_requires_inputs(run, circ):
    p = circ(ADDER)
    eval_err(run, p, ["--allow-extra", *sets(a=1, bogus=1)], "MissingInputError", 1)


@pytest.mark.parametrize("val", ["2", "X", "x", "abc", "-1", "", "01x"])
def test_invalid_value_parse_error(run, circ, val):
    p = circ(ADDER)
    eval_err(run, p, ["--set", "a=%s" % val, *sets(b=0, cin=0)], "InputValueParseError", 2)


def test_invalid_value_plain_mode(run, circ):
    p = circ(ADDER)
    r = run(["eval", p.name, "--set", "a=7", *sets(b=0, cin=0)], cwd=p.parent)
    assert r.code == 2
    assert "InputValueParseError" in r.err
    assert r.out == ""


def test_file_not_found(run, tmp_path):
    r = run(["eval", "nope.circ", "--set", "a=1", "--json"], cwd=tmp_path)
    assert r.code == 1
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["command"] == "eval"
    assert obj["error"]["type"] == "FileNotFoundError"


def test_parse_error_propagates(run, circ):
    p = circ("input a\noutput y\ny = AND(a,\n")
    eval_err(run, p, sets(a=1), "CircParseError", 2)


def test_validation_error_propagates(run, circ):
    p = circ("input a\noutput y\ny = AND(a, q)\n")
    eval_err(run, p, sets(a=1), "UndefinedNameError", 3)


def test_missing_file_argument_is_usage_error(run, tmp_path):
    r = run(["eval", "--json"], cwd=tmp_path)
    assert r.code == 1
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["error"]["type"] == "CliUsageError"


def test_json_error_single_object(run, circ):
    p = circ(ADDER)
    r = run(["eval", p.name, "--json"], cwd=p.parent)
    obj = json.loads(r.out)
    assert isinstance(obj, dict)
    for k in ("type", "message", "file", "line", "col"):
        assert k in obj["error"]
