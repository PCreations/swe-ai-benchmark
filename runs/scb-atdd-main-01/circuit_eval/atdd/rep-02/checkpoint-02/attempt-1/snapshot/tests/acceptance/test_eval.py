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


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", "%s=%s" % (k, v)]
    return args


def eval_json(run, name, *args):
    res = run("eval", name, *args, "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is True
    assert obj["command"] == "eval"
    return obj


def outvals(obj):
    return {o["name"]: o["value"] for o in obj["outputs"]}


def assert_error(res, code, etype):
    assert res.code == code, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is False
    assert obj["command"] == "eval"
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype
    assert isinstance(obj["error"]["message"], str)
    return obj


# ---------------------------------------------------------------- text mode

def test_spec_example_text(run, circ):
    name = circ(ADDER, "adder.circ")
    res = run("eval", name, *sets(a=1, b=0, cin=1))
    assert res.code == 0, res.stderr
    assert res.stdout == "cout=1\nsum=0\n"


def test_text_sorted_by_name(run, circ):
    name = circ("input a\noutput zeta alpha mid\n"
                "zeta = BUF(a)\nalpha = NOT(a)\nmid = BUF(a)\n")
    res = run("eval", name, *sets(a=1))
    assert res.code == 0, res.stderr
    assert res.stdout.splitlines() == ["alpha=0", "mid=1", "zeta=1"]


def test_text_only_outputs_listed(run, circ):
    name = circ("input a b\noutput y\nwire w\nw = AND(a, b)\ny = NOT(w)\n")
    res = run("eval", name, *sets(a=1, b=1))
    assert res.code == 0, res.stderr
    assert res.stdout.splitlines() == ["y=0"]


# ---------------------------------------------------------------- json mode

def test_spec_example_json_exact(run, circ):
    name = circ(ADDER, "adder.circ")
    obj = eval_json(run, name, *sets(a=1, b=0, cin=1))
    assert obj == {
        "ok": True, "command": "eval", "mode": "2val", "radix": "bin",
        "outputs": [
            {"name": "cout", "msb": 0, "lsb": 0, "value": "1"},
            {"name": "sum", "msb": 0, "lsb": 0, "value": "0"},
        ],
    }


def test_json_flag_before_command(run, circ):
    name = circ(ADDER)
    res = run("--json", "eval", name, *sets(a=0, b=0, cin=0))
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["command"] == "eval"
    assert outvals(obj) == {"cout": "0", "sum": "0"}


def test_json_outputs_sorted(run, circ):
    name = circ("input a\noutput zeta alpha mid\n"
                "zeta = BUF(a)\nalpha = NOT(a)\nmid = BUF(a)\n")
    obj = eval_json(run, name, *sets(a=0))
    assert [o["name"] for o in obj["outputs"]] == ["alpha", "mid", "zeta"]
    assert outvals(obj) == {"alpha": "1", "mid": "0", "zeta": "0"}


@pytest.mark.parametrize("a,b,cin", list(itertools.product([0, 1], repeat=3)))
def test_full_adder_truth_table(run, circ, a, b, cin):
    name = circ(ADDER)
    obj = eval_json(run, name, *sets(a=a, b=b, cin=cin))
    total = a + b + cin
    assert outvals(obj) == {"sum": str(total % 2), "cout": str(total // 2)}


# ---------------------------------------------------------------- operators

OPS_CIRC = """input a b
output o_not o_buf o_and o_or o_xor o_nand o_nor o_xnor
o_not = NOT(a)
o_buf = BUF(a)
o_and = AND(a, b)
o_or = OR(a, b)
o_xor = XOR(a, b)
o_nand = NAND(a, b)
o_nor = NOR(a, b)
o_xnor = XNOR(a, b)
"""


@pytest.mark.parametrize("a,b", list(itertools.product([0, 1], repeat=2)))
def test_binary_operators(run, circ, a, b):
    name = circ(OPS_CIRC)
    obj = eval_json(run, name, *sets(a=a, b=b))
    exp = {
        "o_not": 1 - a, "o_buf": a,
        "o_and": a & b, "o_or": a | b, "o_xor": a ^ b,
        "o_nand": 1 - (a & b), "o_nor": 1 - (a | b), "o_xnor": 1 - (a ^ b),
    }
    assert outvals(obj) == {k: str(v) for k, v in exp.items()}
    for o in obj["outputs"]:
        assert o["msb"] == 0 and o["lsb"] == 0


NARY_CIRC = """input a b c
output o_and o_or o_xor o_nand o_nor o_xnor
o_and = AND(a, b, c)
o_or = OR(a, b, c)
o_xor = XOR(a, b, c)
o_nand = NAND(a, b, c)
o_nor = NOR(a, b, c)
o_xnor = XNOR(a, b, c)
"""


@pytest.mark.parametrize("a,b,c", list(itertools.product([0, 1], repeat=3)))
def test_nary_operators(run, circ, a, b, c):
    name = circ(NARY_CIRC)
    obj = eval_json(run, name, *sets(a=a, b=b, c=c))
    andv, orv, xorv = a & b & c, a | b | c, a ^ b ^ c
    exp = {"o_and": andv, "o_or": orv, "o_xor": xorv,
           "o_nand": 1 - andv, "o_nor": 1 - orv, "o_xnor": 1 - xorv}
    assert outvals(obj) == {k: str(v) for k, v in exp.items()}


def test_constants_and_nesting(run, circ):
    name = circ("input a\noutput y z k\n"
                "y = AND(OR(a, 0), NOT(XOR(a, 1)))\n"
                "z = OR(0, AND(1, a))\n"
                "k = XOR(1, 0)\n")
    assert outvals(eval_json(run, name, *sets(a=1))) == {"y": "1", "z": "1", "k": "1"}
    assert outvals(eval_json(run, name, *sets(a=0))) == {"y": "0", "z": "0", "k": "1"}


def test_wire_chain_out_of_order(run, circ):
    name = circ("input a b\noutput y\nwire w1 w2\n"
                "y = NOT(w2)\nw2 = AND(w1, b)\nw1 = OR(a, b)\n")
    assert outvals(eval_json(run, name, *sets(a=0, b=1))) == {"y": "0"}
    assert outvals(eval_json(run, name, *sets(a=1, b=0))) == {"y": "1"}


def test_output_used_as_operand(run, circ):
    name = circ("input a b\noutput x y\nx = AND(a, b)\ny = NOT(x)\n")
    assert outvals(eval_json(run, name, *sets(a=1, b=1))) == {"x": "1", "y": "0"}


def test_output_directly_from_input(run, circ):
    name = circ("input a\noutput y\ny = a\n")
    assert outvals(eval_json(run, name, *sets(a=1))) == {"y": "1"}


def test_no_inputs_constant_circuit(run, circ):
    name = circ("output y\ny = NOT(0)\n")
    assert outvals(eval_json(run, name)) == {"y": "1"}


# ---------------------------------------------------------------- --default

def test_default_fills_missing(run, circ):
    name = circ(ADDER)
    obj = eval_json(run, name, "--default", "1")
    assert outvals(obj) == {"sum": "1", "cout": "1"}
    obj = eval_json(run, name, "--default", "0")
    assert outvals(obj) == {"sum": "0", "cout": "0"}


def test_default_does_not_override_set(run, circ):
    name = circ(ADDER)
    obj = eval_json(run, name, "--default", "1", *sets(a=0))
    # a=0, b=1, cin=1 -> sum=0, cout=1
    assert outvals(obj) == {"sum": "0", "cout": "1"}


def test_default_text_mode(run, circ):
    name = circ(ADDER)
    res = run("eval", name, "--default", "0", *sets(b=1))
    assert res.code == 0, res.stderr
    assert res.stdout == "cout=0\nsum=1\n"


# ---------------------------------------------------------------- errors

def test_missing_input_error(run, circ):
    name = circ(ADDER)
    res = run("eval", name, *sets(a=1, b=0), "--json")
    assert_error(res, 1, "MissingInputError")


def test_missing_all_inputs_error(run, circ):
    name = circ(ADDER)
    res = run("eval", name, "--json")
    assert_error(res, 1, "MissingInputError")


def test_missing_input_text_mode_exit_code(run, circ):
    name = circ(ADDER)
    res = run("eval", name, *sets(a=1))
    assert res.code == 1
    assert res.stdout.strip() == ""
    assert "MissingInputError" in res.stderr


def test_unknown_input_error(run, circ):
    name = circ(ADDER)
    res = run("eval", name, *sets(a=1, b=0, cin=1, bogus=1), "--json")
    assert_error(res, 1, "UnknownInputError")


def test_set_on_non_input_signal_is_unknown(run, circ):
    name = circ(ADDER)
    res = run("eval", name, *sets(a=1, b=0, cin=1, sum=1), "--json")
    assert_error(res, 1, "UnknownInputError")


def test_allow_extra_ignores_unknown(run, circ):
    name = circ(ADDER, "adder.circ")
    res = run("eval", name, *sets(a=1, b=0, cin=1, bogus=1), "--allow-extra")
    assert res.code == 0, res.stderr
    assert res.stdout == "cout=1\nsum=0\n"


def test_allow_extra_json(run, circ):
    name = circ(ADDER)
    obj = eval_json(run, name, *sets(a=1, b=1, cin=0, extra=0), "--allow-extra")
    assert outvals(obj) == {"sum": "0", "cout": "1"}


def test_allow_extra_still_requires_inputs(run, circ):
    name = circ(ADDER)
    res = run("eval", name, *sets(a=1, extra=0), "--allow-extra", "--json")
    assert_error(res, 1, "MissingInputError")


@pytest.mark.parametrize("bad", ["2", "abc", "11", "-1"])
def test_input_value_parse_error(run, circ, bad):
    name = circ(ADDER)
    res = run("eval", name, *sets(a=1, b=0), "--set", "cin=" + bad, "--json")
    assert_error(res, 2, "InputValueParseError")


def test_input_value_parse_error_empty(run, circ):
    name = circ(ADDER)
    res = run("eval", name, *sets(a=1, b=0), "--set", "cin=", "--json")
    assert_error(res, 2, "InputValueParseError")


def test_input_value_parse_error_text_mode(run, circ):
    name = circ(ADDER)
    res = run("eval", name, *sets(a=1, b=0, cin=7))
    assert res.code == 2
    assert res.stdout.strip() == ""
    assert "InputValueParseError" in res.stderr


def test_eval_nonexistent_file(run):
    res = run("eval", "nope.circ", "--json")
    assert_error(res, 1, "FileNotFoundError")


def test_eval_missing_file_arg(run):
    res = run("eval", "--json")
    assert_error(res, 1, "CliUsageError")


def test_eval_parse_error(run, circ):
    name = circ("input a\noutput y\ny = AND(a,\n")
    res = run("eval", name, *sets(a=1), "--json")
    assert_error(res, 2, "CircParseError")


def test_eval_validation_error(run, circ):
    name = circ("input a\noutput y\ny = AND(a, q)\n")
    res = run("eval", name, *sets(a=1), "--json")
    assert_error(res, 3, "UndefinedNameError")


def test_eval_cycle_error(run, circ):
    name = circ("input a\noutput y\nwire w\nw = AND(a, y)\ny = BUF(w)\n")
    res = run("eval", name, *sets(a=1), "--json")
    assert_error(res, 3, "CycleError")


def test_json_single_object(run, circ):
    import json
    name = circ(ADDER)
    res = run("eval", name, *sets(a=1, b=1, cin=1), "--json")
    assert res.code == 0
    obj = json.loads(res.stdout)
    assert outvals(obj) == {"sum": "1", "cout": "1"}


def test_deterministic_repeat(run, circ):
    name = circ(ADDER)
    outs = {run("eval", name, *sets(a=0, b=1, cin=1), "--json").stdout
            for _ in range(3)}
    assert len(outs) == 1
