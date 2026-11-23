import itertools
import json
from functools import reduce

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


def ev(run, content, *args):
    return run("eval", "c.circ", *args, files={"c.circ": content})


def sets(**kw):
    out = []
    for k, v in kw.items():
        out += ["--set", f"{k}={v}"]
    return out


def outmap(data):
    return {o["name"]: o["value"] for o in data["outputs"]}


def assert_error(res, code, etype):
    assert res.code == code, (res.stdout, res.stderr)
    data = json.loads(res.stdout)
    assert data["ok"] is False
    assert data["command"] == "eval"
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype
    assert isinstance(data["error"]["message"], str) and data["error"]["message"]
    for k in ("file", "line", "col"):
        assert k in data["error"]
    return data


# ---------------------------------------------------------------- success

def test_spec_example_text(run):
    res = run("eval", "adder.circ", "--set", "a=1", "--set", "b=0", "--set", "cin=1",
              files={"adder.circ": ADDER})
    assert res.code == 0, res.stderr
    assert res.stdout == "cout=1\nsum=0\n"


def test_spec_example_json(run):
    res = run("eval", "adder.circ", "--set", "a=1", "--set", "b=0", "--set", "cin=1",
              "--json", files={"adder.circ": ADDER})
    assert res.code == 0, res.stderr
    assert res.json() == {
        "ok": True,
        "command": "eval",
        "mode": "2val",
        "radix": "bin",
        "outputs": [
            {"name": "cout", "msb": 0, "lsb": 0, "value": "1"},
            {"name": "sum", "msb": 0, "lsb": 0, "value": "0"},
        ],
    }


def test_json_flag_before_command(run):
    res = run("--json", "eval", "adder.circ", "--set", "a=1", "--set", "b=1",
              "--set", "cin=0", files={"adder.circ": ADDER})
    assert res.code == 0, res.stderr
    data = res.json()
    assert data["command"] == "eval"
    assert outmap(data) == {"cout": "1", "sum": "0"}


@pytest.mark.parametrize("a,b,cin", list(itertools.product([0, 1], repeat=3)))
def test_adder_full_truth_table(run, a, b, cin):
    res = ev(run, ADDER, *sets(a=a, b=b, cin=cin), "--json")
    assert res.code == 0, res.stderr
    total = a + b + cin
    assert outmap(res.json()) == {"cout": str(total >> 1), "sum": str(total & 1)}


def test_set_order_irrelevant(run):
    r1 = ev(run, ADDER, *sets(cin=1, b=1, a=0))
    r2 = ev(run, ADDER, *sets(a=0, b=1, cin=1))
    assert r1.code == 0 and r2.code == 0
    assert r1.stdout == r2.stdout == "cout=1\nsum=0\n"


def test_flags_interleaved_with_file(run):
    res = run("eval", "--set", "a=1", "adder.circ", "--set", "b=1", "--set", "cin=1",
              files={"adder.circ": ADDER})
    assert res.code == 0, res.stderr
    assert res.stdout == "cout=1\nsum=1\n"


TWO_IN_OPS = {
    "AND": lambda xs: int(all(xs)),
    "OR": lambda xs: int(any(xs)),
    "XOR": lambda xs: reduce(lambda p, q: p ^ q, xs),
    "NAND": lambda xs: 1 - int(all(xs)),
    "NOR": lambda xs: 1 - int(any(xs)),
    "XNOR": lambda xs: 1 - reduce(lambda p, q: p ^ q, xs),
}


@pytest.mark.parametrize("a,b", list(itertools.product([0, 1], repeat=2)))
def test_binary_operators(run, a, b):
    names = sorted(TWO_IN_OPS)
    src = "input a b\noutput " + " ".join(f"o_{n.lower()}" for n in names) + "\n"
    for n in names:
        src += f"o_{n.lower()} = {n}(a, b)\n"
    res = ev(run, src, *sets(a=a, b=b), "--json")
    assert res.code == 0, res.stdout + res.stderr
    expected = {f"o_{n.lower()}": str(TWO_IN_OPS[n]([a, b])) for n in names}
    assert outmap(res.json()) == expected


@pytest.mark.parametrize("a,b,c", list(itertools.product([0, 1], repeat=3)))
def test_variadic_operators(run, a, b, c):
    names = sorted(TWO_IN_OPS)
    src = "input a b c\noutput " + " ".join(f"o_{n.lower()}" for n in names) + "\n"
    for n in names:
        src += f"o_{n.lower()} = {n}(a, b, c)\n"
    res = ev(run, src, *sets(a=a, b=b, c=c), "--json")
    assert res.code == 0, res.stdout + res.stderr
    expected = {f"o_{n.lower()}": str(TWO_IN_OPS[n]([a, b, c])) for n in names}
    assert outmap(res.json()) == expected


def test_four_input_xor_parity_and_xnor(run):
    src = "input a b c d\noutput p q\np = XOR(a, b, c, d)\nq = XNOR(a, b, c, d)\n"
    for bits in itertools.product([0, 1], repeat=4):
        res = ev(run, src, *sets(a=bits[0], b=bits[1], c=bits[2], d=bits[3]))
        assert res.code == 0, res.stderr
        par = sum(bits) & 1
        assert res.stdout == f"p={par}\nq={1 - par}\n", bits


@pytest.mark.parametrize("a", [0, 1])
def test_not_and_buf(run, a):
    src = "input a\noutput n b\nn = NOT(a)\nb = BUF(a)\n"
    res = ev(run, src, *sets(a=a))
    assert res.code == 0, res.stderr
    assert res.stdout == f"b={a}\nn={1 - a}\n"


def test_constants_and_nested_expressions(run):
    src = (
        "input a b\n"
        "output one zero y z\n"
        "one = 1\n"
        "zero = 0\n"
        "y = AND(1, OR(a, NOT(b)), 1)\n"
        "z = OR(0, AND(a, 0))\n"
    )
    res = ev(run, src, *sets(a=0, b=1))
    assert res.code == 0, res.stderr
    assert res.stdout == "one=1\ny=0\nz=0\nzero=0\n"
    res = ev(run, src, *sets(a=0, b=0))
    assert res.stdout == "one=1\ny=1\nz=0\nzero=0\n"


def test_case_insensitive_ops(run):
    src = "INPUT a b\nOutput y\ny = nAnD(a, b)\n"
    res = ev(run, src, *sets(a=1, b=1))
    assert res.code == 0, res.stderr
    assert res.stdout == "y=0\n"


def test_output_depends_on_output_and_wires_not_printed(run):
    src = (
        "input a b\n"
        "output y z\n"
        "wire w\n"
        "z = NOT(y)\n"
        "y = AND(w, b)\n"
        "w = OR(a, b)\n"
    )
    res = ev(run, src, *sets(a=1, b=1))
    assert res.code == 0, res.stderr
    assert res.stdout == "y=1\nz=0\n"
    res = ev(run, src, *sets(a=1, b=1), "--json")
    assert [o["name"] for o in res.json()["outputs"]] == ["y", "z"]


def test_output_sorted_by_name(run):
    src = "input a\noutput zz b A a1\nzz = BUF(a)\nb = NOT(a)\nA = 1\na1 = 0\n"
    res = ev(run, src, *sets(a=1))
    assert res.code == 0, res.stderr
    names = ["A", "a1", "b", "zz"]
    assert res.stdout == "A=1\na1=0\nb=0\nzz=1\n"
    res = ev(run, src, *sets(a=1), "--json")
    data = res.json()
    assert [o["name"] for o in data["outputs"]] == names
    for o in data["outputs"]:
        assert o["msb"] == 0 and o["lsb"] == 0
        assert isinstance(o["value"], str)


def test_output_that_is_also_read_from_input_directly(run):
    src = "input a\noutput y\ny = a\n"
    for v in (0, 1):
        res = ev(run, src, *sets(a=v))
        assert res.code == 0, res.stderr
        assert res.stdout == f"y={v}\n"


def test_no_inputs_circuit(run):
    src = "output y\ny = NOR(0, 0)\n"
    res = ev(run, src, "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert res.json()["outputs"] == [{"name": "y", "msb": 0, "lsb": 0, "value": "1"}]


# ---------------------------------------------------------------- --default

@pytest.mark.parametrize("d", ["0", "1"])
def test_default_fills_all_inputs(run, d):
    res = ev(run, ADDER, "--default", d)
    assert res.code == 0, res.stdout + res.stderr
    if d == "0":
        assert res.stdout == "cout=0\nsum=0\n"
    else:
        assert res.stdout == "cout=1\nsum=1\n"


def test_default_with_explicit_override(run):
    res = ev(run, ADDER, "--default", "1", *sets(b=0), "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert outmap(res.json()) == {"cout": "1", "sum": "0"}
    res = ev(run, ADDER, *sets(a=1), "--default", "0")
    assert res.code == 0
    assert res.stdout == "cout=0\nsum=1\n"


def test_default_ignored_when_all_set(run):
    res = ev(run, ADDER, "--default", "1", *sets(a=0, b=0, cin=0))
    assert res.code == 0
    assert res.stdout == "cout=0\nsum=0\n"


# ---------------------------------------------------------------- --allow-extra

def test_allow_extra_ignores_unknown_input(run):
    res = ev(run, ADDER, *sets(a=1, b=1, cin=0, bogus=1), "--allow-extra", "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert outmap(res.json()) == {"cout": "1", "sum": "0"}


def test_allow_extra_without_extra_is_fine(run):
    res = ev(run, ADDER, "--allow-extra", *sets(a=0, b=0, cin=1))
    assert res.code == 0
    assert res.stdout == "cout=0\nsum=1\n"


def test_allow_extra_with_default(run):
    res = ev(run, ADDER, "--allow-extra", "--default", "0", *sets(zzz=1, cin=1))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "cout=0\nsum=1\n"


# ---------------------------------------------------------------- errors

def test_missing_input(run):
    res = ev(run, ADDER, *sets(a=1, b=0), "--json")
    data = assert_error(res, 1, "MissingInputError")
    assert "cin" in data["error"]["message"]


def test_missing_all_inputs(run):
    res = ev(run, ADDER, "--json")
    assert_error(res, 1, "MissingInputError")


def test_missing_input_plain_mode(run):
    res = ev(run, ADDER, *sets(a=1, b=0))
    assert res.code == 1
    assert res.stdout == ""
    assert "MissingInputError" in res.stderr


def test_unknown_input(run):
    res = ev(run, ADDER, *sets(a=1, b=0, cin=1, bogus=0), "--json")
    data = assert_error(res, 1, "UnknownInputError")
    assert "bogus" in data["error"]["message"]


def test_set_output_name_is_unknown_input(run):
    res = ev(run, ADDER, *sets(a=1, b=0, cin=1, sum=0), "--json")
    assert_error(res, 1, "UnknownInputError")


def test_set_wire_name_is_unknown_input(run):
    res = ev(run, ADDER, *sets(a=1, b=0, cin=1, t1=0), "--json")
    assert_error(res, 1, "UnknownInputError")


def test_unknown_input_is_case_sensitive(run):
    res = ev(run, ADDER, *sets(A=1, b=0, cin=1, a=1), "--json")
    assert_error(res, 1, "UnknownInputError")


def test_unknown_input_plain_mode(run):
    res = ev(run, ADDER, *sets(a=1, b=0, cin=1, nope=1))
    assert res.code == 1
    assert res.stdout == ""
    assert "UnknownInputError" in res.stderr


@pytest.mark.parametrize("val", ["2", "x", "X", "abc", "", "-1", "10"])
def test_bad_input_value(run, val):
    res = ev(run, ADDER, "--set", f"a={val}", *sets(b=0, cin=0), "--json")
    assert_error(res, 2, "InputValueParseError")


def test_bad_input_value_plain_mode(run):
    res = ev(run, ADDER, *sets(a=7, b=0, cin=0))
    assert res.code == 2
    assert res.stdout == ""
    assert "InputValueParseError" in res.stderr


def test_eval_parse_error_propagates(run):
    res = ev(run, "input a\noutput y\ny = AND(a,\n", *sets(a=1), "--json")
    assert_error(res, 2, "CircParseError")


def test_eval_validation_error_propagates(run):
    res = ev(run, "input a\noutput y\ny = AND(a, q)\n", *sets(a=1), "--json")
    assert_error(res, 3, "UndefinedNameError")


def test_eval_cycle_error_propagates(run):
    src = "input a\noutput y\nwire w\nw = AND(a, y)\ny = OR(w, a)\n"
    res = ev(run, src, *sets(a=1), "--json")
    assert_error(res, 3, "CycleError")


def test_eval_nonexistent_file(run):
    res = run("eval", "nope.circ", "--set", "a=1", "--json")
    assert_error(res, 1, "FileNotFoundError")


def test_eval_missing_file_arg(run):
    res = run("eval", "--json")
    assert_error(res, 1, "CliUsageError")


def test_eval_unknown_flag(run):
    res = ev(run, ADDER, *sets(a=1, b=0, cin=1), "--frobnicate", "--json")
    assert_error(res, 1, "CliUsageError")
