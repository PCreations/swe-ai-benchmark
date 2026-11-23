import itertools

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


def out(name, value):
    return {"name": name, "msb": 0, "lsb": 0, "value": str(value)}


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", f"{k}={v}"]
    return args


def eval_json(run, name, *args):
    r = run("eval", name, *args, "--json")
    assert r.code == 0, (r.out, r.err)
    data = r.json()
    assert data["ok"] is True
    assert data["command"] == "eval"
    assert data["mode"] == "2val"
    assert data["radix"] == "bin"
    return data


def outputs_map(data):
    return {o["name"]: o["value"] for o in data["outputs"]}


def eval_err(run, name, args, etype, code):
    r = run("eval", name, *args, "--json")
    assert r.code == code, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["command"] == "eval"
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype
    assert isinstance(data["error"]["message"], str) and data["error"]["message"]
    return data


# ---------- spec example ----------

def test_spec_example_text(run, circ):
    name = circ(ADDER, "adder.circ")
    r = run("eval", name, "--set", "a=1", "--set", "b=0", "--set", "cin=1")
    assert r.code == 0, r.err
    assert r.out == "cout=1\nsum=0\n"


def test_spec_example_json(run, circ):
    name = circ(ADDER, "adder.circ")
    data = eval_json(run, name, *sets(a=1, b=0, cin=1))
    assert data == {
        "ok": True,
        "command": "eval",
        "mode": "2val",
        "radix": "bin",
        "outputs": [out("cout", 1), out("sum", 0)],
    }


@pytest.mark.parametrize("a,b,cin", list(itertools.product([0, 1], repeat=3)))
def test_full_adder_truth_table(run, circ, a, b, cin):
    name = circ(ADDER)
    data = eval_json(run, name, *sets(a=a, b=b, cin=cin))
    total = a + b + cin
    assert data["outputs"] == [out("cout", total // 2), out("sum", total % 2)]


def test_json_flag_before_command(run, circ):
    name = circ(ADDER)
    r = run("--json", "eval", name, *sets(a=1, b=1, cin=1))
    assert r.code == 0, (r.out, r.err)
    data = r.json()
    assert data["command"] == "eval"
    assert data["outputs"] == [out("cout", 1), out("sum", 1)]


def test_json_single_line(run, circ):
    name = circ(ADDER)
    r = run("eval", name, *sets(a=0, b=0, cin=0), "--json")
    assert r.code == 0
    assert len(r.out.strip().splitlines()) == 1


# ---------- operator semantics ----------

def _truth(op, vals):
    if op == "AND":
        return int(all(vals))
    if op == "OR":
        return int(any(vals))
    if op == "XOR":
        return sum(vals) % 2
    if op == "NAND":
        return 1 - int(all(vals))
    if op == "NOR":
        return 1 - int(any(vals))
    if op == "XNOR":
        return 1 - sum(vals) % 2
    raise AssertionError(op)


@pytest.mark.parametrize("op", ["AND", "OR", "XOR", "NAND", "NOR", "XNOR"])
def test_binary_ops_truth_table(run, circ, op):
    name = circ(f"input a b\noutput y\ny = {op}(a, b)\n")
    for a, b in itertools.product([0, 1], repeat=2):
        data = eval_json(run, name, *sets(a=a, b=b))
        assert data["outputs"] == [out("y", _truth(op, [a, b]))], (op, a, b)


@pytest.mark.parametrize("op", ["AND", "OR", "XOR", "NAND", "NOR", "XNOR"])
def test_ternary_ops_truth_table(run, circ, op):
    name = circ(f"input a b c\noutput y\ny = {op}(a, b, c)\n")
    for a, b, c in itertools.product([0, 1], repeat=3):
        data = eval_json(run, name, *sets(a=a, b=b, c=c))
        assert data["outputs"] == [out("y", _truth(op, [a, b, c]))], (op, a, b, c)


@pytest.mark.parametrize("a", [0, 1])
def test_not_and_buf(run, circ, a):
    name = circ("input a\noutput n b\nn = NOT(a)\nb = BUF(a)\n")
    data = eval_json(run, name, *sets(a=a))
    assert outputs_map(data) == {"n": str(1 - a), "b": str(a)}


def test_constants(run, circ):
    name = circ("input a\noutput p q r s\np = AND(a, 1)\nq = OR(a, 0)\nr = 1\ns = 0\n")
    data = eval_json(run, name, *sets(a=0))
    assert outputs_map(data) == {"p": "0", "q": "0", "r": "1", "s": "0"}
    data = eval_json(run, name, *sets(a=1))
    assert outputs_map(data) == {"p": "1", "q": "1", "r": "1", "s": "0"}


def test_keyword_ops_case_insensitive(run, circ):
    name = circ("input a b\noutput y\ny = and(a, Not(b))\n")
    data = eval_json(run, name, *sets(a=1, b=0))
    assert data["outputs"] == [out("y", 1)]


def test_nested_and_out_of_order_assignments(run, circ):
    text = "input a b c\noutput y z\nwire t\nz = NOT(y)\ny = OR(t, c)\nt = AND(a, NOT(b))\n"
    name = circ(text)
    data = eval_json(run, name, *sets(a=1, b=0, c=0))
    assert outputs_map(data) == {"y": "1", "z": "0"}
    data = eval_json(run, name, *sets(a=1, b=1, c=0))
    assert outputs_map(data) == {"y": "0", "z": "1"}


def test_output_is_input_passthrough(run, circ):
    name = circ("input a\noutput y\ny = a\n")
    assert eval_json(run, name, *sets(a=1))["outputs"] == [out("y", 1)]
    assert eval_json(run, name, *sets(a=0))["outputs"] == [out("y", 0)]


def test_outputs_sorted_by_name_text(run, circ):
    name = circ("input a\noutput zz Bb aa m\nzz = a\nBb = NOT(a)\naa = a\nm = NOT(a)\n")
    r = run("eval", name, "--set", "a=1")
    assert r.code == 0, r.err
    assert r.out == "Bb=0\naa=1\nm=0\nzz=1\n"


def test_outputs_sorted_by_name_json(run, circ):
    name = circ("input a\noutput zz Bb aa m\nzz = a\nBb = NOT(a)\naa = a\nm = NOT(a)\n")
    data = eval_json(run, name, *sets(a=1))
    assert [o["name"] for o in data["outputs"]] == ["Bb", "aa", "m", "zz"]


def test_wires_not_in_output(run, circ):
    name = circ(ADDER)
    r = run("eval", name, *sets(a=1, b=0, cin=0))
    assert r.code == 0
    names = [line.split("=")[0] for line in r.out.strip().splitlines()]
    assert names == ["cout", "sum"]


def test_set_order_irrelevant(run, circ):
    name = circ(ADDER)
    d1 = eval_json(run, name, "--set", "cin=1", "--set", "a=1", "--set", "b=0")
    d2 = eval_json(run, name, "--set", "a=1", "--set", "b=0", "--set", "cin=1")
    assert d1 == d2


def test_no_inputs_circuit(run, circ):
    name = circ("output y\ny = NOT(0)\n")
    data = eval_json(run, name)
    assert data["outputs"] == [out("y", 1)]


# ---------- --default ----------

@pytest.mark.parametrize("d", [0, 1])
def test_default_fills_all(run, circ, d):
    name = circ(ADDER)
    data = eval_json(run, name, "--default", str(d))
    total = 3 * d
    assert data["outputs"] == [out("cout", total // 2), out("sum", total % 2)]


def test_default_does_not_override_set(run, circ):
    name = circ(ADDER)
    data = eval_json(run, name, "--default", "1", "--set", "a=0")
    # a=0, b=1, cin=1 -> sum=0, cout=1
    assert data["outputs"] == [out("cout", 1), out("sum", 0)]
    data = eval_json(run, name, "--default", "0", "--set", "b=1")
    # a=0, b=1, cin=0 -> sum=1, cout=0
    assert data["outputs"] == [out("cout", 0), out("sum", 1)]


# ---------- errors ----------

def test_missing_input(run, circ):
    name = circ(ADDER)
    eval_err(run, name, sets(a=1, b=0), "MissingInputError", 1)


def test_missing_all_inputs(run, circ):
    name = circ(ADDER)
    eval_err(run, name, [], "MissingInputError", 1)


def test_missing_input_text_mode(run, circ):
    name = circ(ADDER)
    r = run("eval", name, *sets(a=1, b=0))
    assert r.code == 1
    assert "MissingInputError" in r.err
    assert r.out == ""


def test_unknown_input(run, circ):
    name = circ(ADDER)
    eval_err(run, name, sets(a=1, b=0, cin=1, zzz=1), "UnknownInputError", 1)


def test_set_on_wire_is_unknown_input(run, circ):
    name = circ(ADDER)
    eval_err(run, name, sets(a=1, b=0, cin=1, t1=1), "UnknownInputError", 1)


def test_set_on_output_is_unknown_input(run, circ):
    name = circ(ADDER)
    eval_err(run, name, sets(a=1, b=0, cin=1, sum=1), "UnknownInputError", 1)


def test_unknown_input_case_sensitive(run, circ):
    name = circ(ADDER)
    eval_err(run, name, sets(A=1, b=0, cin=1, a=1), "UnknownInputError", 1)


def test_allow_extra_ignores_unknown(run, circ):
    name = circ(ADDER)
    data = eval_json(run, name, *sets(a=1, b=0, cin=1, zzz=1), "--allow-extra")
    assert data["outputs"] == [out("cout", 1), out("sum", 0)]


def test_allow_extra_does_not_override_wire(run, circ):
    name = circ(ADDER)
    # t1 is a wire; even with --allow-extra the computed value is used
    data = eval_json(run, name, *sets(a=1, b=1, cin=0, t1=1), "--allow-extra")
    assert data["outputs"] == [out("cout", 1), out("sum", 0)]


def test_allow_extra_still_requires_inputs(run, circ):
    name = circ(ADDER)
    eval_err(run, name, sets(a=1, zzz=0) + ["--allow-extra"], "MissingInputError", 1)


@pytest.mark.parametrize("value", ["2", "foo", "-1", "11"])
def test_invalid_input_value(run, circ, value):
    name = circ(ADDER)
    args = sets(a=1, b=0) + ["--set", f"cin={value}"]
    eval_err(run, name, args, "InputValueParseError", 2)


def test_invalid_input_value_text_mode(run, circ):
    name = circ(ADDER)
    r = run("eval", name, *sets(a=1, b=0, cin=7))
    assert r.code == 2
    assert "InputValueParseError" in r.err
    assert r.out == ""


def test_invalid_default_value_fails(run, circ):
    name = circ(ADDER)
    r = run("eval", name, "--default", "5", "--json")
    assert r.code != 0
    data = r.json()
    assert data["ok"] is False
    assert data["command"] == "eval"


def test_eval_nonexistent_file(run):
    r = run("eval", "nope.circ", "--json")
    assert r.code == 1
    data = r.json()
    assert data["ok"] is False
    assert data["command"] == "eval"
    assert data["error"]["type"] == "FileNotFoundError"


def test_eval_parse_error_propagates(run, circ):
    name = circ("input a\noutput y\ny = AND(a,\n")
    r = run("eval", name, "--set", "a=1", "--json")
    assert r.code == 2
    data = r.json()
    assert data["error"]["type"] == "CircParseError"
    assert data["command"] == "eval"


def test_eval_validation_error_propagates(run, circ):
    name = circ("input a\noutput y\ny = AND(a, q)\n")
    r = run("eval", name, "--set", "a=1", "--json")
    assert r.code == 3
    data = r.json()
    assert data["error"]["type"] == "UndefinedNameError"


def test_eval_missing_file_arg(run):
    r = run("eval", "--json")
    assert r.code == 1
    data = r.json()
    assert data["ok"] is False
    assert data["error"]["type"] == "CliUsageError"
