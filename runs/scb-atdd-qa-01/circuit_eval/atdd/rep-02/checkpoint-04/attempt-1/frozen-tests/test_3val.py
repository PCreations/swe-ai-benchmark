"""Part 4 acceptance tests: 3-valued evaluation (--mode 3val)."""
import json

import pytest


AND1 = "input a b\noutput y\ny = AND(a, b)\n"
MUX4 = "input sel\ninput a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(sel, a, b)\n"
COMPARATOR = "input a[7:0] b[7:0]\noutput equal\nequal = EQ(a, b)\n"
REDUCE_TEST = "input v[3:0]\noutput r\nr = REDUCE_AND(v)\n"


def ev(run, content, *args):
    return run("eval", "c.circ", *args, files={"c.circ": content})


def ev3(run, content, *args):
    return ev(run, content, "--mode", "3val", *args)


def sets(**kw):
    out = []
    for k, v in kw.items():
        out += ["--set", f"{k}={v}"]
    return out


def outmap(data):
    return {o["name"]: o["value"] for o in data["outputs"]}


def assert_error(res, code, etype, command="eval"):
    assert res.code == code, (res.stdout, res.stderr)
    data = json.loads(res.stdout)
    assert data["ok"] is False
    assert data["command"] == command
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype
    assert isinstance(data["error"]["message"], str) and data["error"]["message"]
    for k in ("file", "line", "col"):
        assert k in data["error"]
    return data


def one3(run, src, *args):
    res = ev3(run, src, *args)
    assert res.code == 0, (res.stdout, res.stderr)
    line = res.stdout.strip()
    assert "=" in line and "\n" not in line, res.stdout
    return line.split("=", 1)[1]


# ================================================================ spec examples

def test_spec_and_1_x(run):
    res = run("eval", "and1.circ", "--mode", "3val", "--set", "a=1", "--set", "b=X",
              files={"and1.circ": AND1})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=X\n"


def test_spec_and_0_x(run):
    res = run("eval", "and1.circ", "--mode", "3val", "--set", "a=0", "--set", "b=X",
              files={"and1.circ": AND1})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0\n"


def test_spec_vector_mux_x_select(run):
    res = run("eval", "mux4.circ", "--mode", "3val", "--set", "sel=X",
              "--set", "a=0b0101", "--set", "b=0b0111", files={"mux4.circ": MUX4})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b01X1\n"


def test_spec_eq_uncertain(run):
    res = run("eval", "comparator.circ", "--mode", "3val",
              "--set", "a=0b0010_10X0", "--set", "b=0b0010_1010",
              files={"comparator.circ": COMPARATOR})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "equal=X\n"


def test_spec_eq_definitely_unequal(run):
    res = run("eval", "comparator.circ", "--mode", "3val",
              "--set", "a=0b0010_10X0", "--set", "b=0b0011_1010",
              files={"comparator.circ": COMPARATOR})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "equal=0\n"


def test_spec_radix_hex_rejected(run):
    res = run("eval", "mux4.circ", "--mode", "3val", "--radix", "hex",
              "--set", "sel=0", "--set", "a=0b0000", "--set", "b=0b0000",
              files={"mux4.circ": MUX4})
    assert res.code == 1, res.stdout + res.stderr
    assert res.stdout == ""
    assert "RadixNotAllowedIn3ValError" in res.stderr


def test_spec_json_output(run):
    res = run("eval", "and1.circ", "--mode", "3val", "--set", "a=X", "--set", "b=1",
              "--json", files={"and1.circ": AND1})
    assert res.code == 0, res.stdout + res.stderr
    assert res.json() == {
        "ok": True, "command": "eval", "mode": "3val", "radix": "bin",
        "outputs": [{"name": "y", "msb": 0, "lsb": 0, "value": "X"}],
    }


def test_spec_reduce_and_x(run):
    res = run("eval", "reduce_test.circ", "--mode", "3val", "--set", "v=0b11X1",
              files={"reduce_test.circ": REDUCE_TEST})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "r=X\n"


def test_spec_reduce_and_zero(run):
    res = run("eval", "reduce_test.circ", "--mode", "3val", "--set", "v=0b10X1",
              files={"reduce_test.circ": REDUCE_TEST})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "r=0\n"


# ================================================================ mode flag

def test_mode_2val_explicit(run):
    res = ev(run, AND1, "--mode", "2val", *sets(a=1, b=1), "--json")
    assert res.code == 0, res.stdout + res.stderr
    data = res.json()
    assert data["mode"] == "2val"
    assert outmap(data) == {"y": "1"}


def test_mode_default_2val_json(run):
    res = ev(run, AND1, *sets(a=1, b=0), "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert res.json()["mode"] == "2val"


def test_mode_2val_rejects_x(run):
    res = ev(run, AND1, "--mode", "2val", *sets(a="X", b=1), "--json")
    assert_error(res, 2, "InputValueParseError")


def test_mode_default_rejects_vector_x(run):
    res = ev(run, MUX4, *sets(sel=1, a="0b01X1", b="0b0000"), "--json")
    assert_error(res, 2, "InputValueParseError")


def test_invalid_mode_value(run):
    res = ev(run, AND1, "--mode", "4val", *sets(a=1, b=1), "--json")
    assert_error(res, 1, "CliUsageError")


def test_3val_without_x_matches_2val(run):
    src = ("input a b c\noutput s co\n"
           "s = XOR(a, b, c)\nco = OR(AND(a, b), AND(c, XOR(a, b)))\n")
    res = ev3(run, src, *sets(a=1, b=1, c=0))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "co=1\ns=0\n"


def test_3val_radix_bin_explicit_ok(run):
    res = ev3(run, MUX4, "--radix", "bin", *sets(sel="x", a="0b0101", b="0b0111"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b01X1\n"


@pytest.mark.parametrize("radix", ["hex", "dec"])
def test_3val_radix_not_allowed_json(run, radix):
    res = ev3(run, AND1, "--radix", radix, *sets(a=1, b=1), "--json")
    assert_error(res, 1, "RadixNotAllowedIn3ValError")


def test_3val_radix_not_allowed_even_without_x(run):
    res = ev3(run, MUX4, "--radix", "dec", *sets(sel=0, a="0b0000", b="0b0001"))
    assert res.code == 1
    assert res.stdout == ""
    assert "RadixNotAllowedIn3ValError" in res.stderr


# ================================================================ scalar gates

V = ["0", "1", "X"]

AND_T = {("0", "0"): "0", ("0", "1"): "0", ("0", "X"): "0",
         ("1", "0"): "0", ("1", "1"): "1", ("1", "X"): "X",
         ("X", "0"): "0", ("X", "1"): "X", ("X", "X"): "X"}
OR_T = {("0", "0"): "0", ("0", "1"): "1", ("0", "X"): "X",
        ("1", "0"): "1", ("1", "1"): "1", ("1", "X"): "1",
        ("X", "0"): "X", ("X", "1"): "1", ("X", "X"): "X"}
XOR_T = {("0", "0"): "0", ("0", "1"): "1", ("0", "X"): "X",
         ("1", "0"): "1", ("1", "1"): "0", ("1", "X"): "X",
         ("X", "0"): "X", ("X", "1"): "X", ("X", "X"): "X"}
NOT_T = {"0": "1", "1": "0", "X": "X"}


@pytest.mark.parametrize("a", V)
@pytest.mark.parametrize("b", V)
def test_binary_truth_tables(run, a, b):
    src = ("input a b\noutput o_and o_or o_xor\n"
           "o_and = AND(a, b)\no_or = OR(a, b)\no_xor = XOR(a, b)\n")
    res = ev3(run, src, *sets(a=a, b=b), "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert outmap(res.json()) == {
        "o_and": AND_T[(a, b)], "o_or": OR_T[(a, b)], "o_xor": XOR_T[(a, b)],
    }


@pytest.mark.parametrize("a", V)
@pytest.mark.parametrize("b", V)
def test_negated_gates(run, a, b):
    src = ("input a b\noutput n_and n_or n_xor\n"
           "n_and = NAND(a, b)\nn_or = NOR(a, b)\nn_xor = XNOR(a, b)\n")
    res = ev3(run, src, *sets(a=a, b=b), "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert outmap(res.json()) == {
        "n_and": NOT_T[AND_T[(a, b)]], "n_or": NOT_T[OR_T[(a, b)]],
        "n_xor": NOT_T[XOR_T[(a, b)]],
    }


@pytest.mark.parametrize("a", V)
def test_not_buf(run, a):
    src = "input a\noutput n b\nn = NOT(a)\nb = BUF(a)\n"
    res = ev3(run, src, *sets(a=a))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == f"b={a}\nn={NOT_T[a]}\n"


def test_lowercase_x_input(run):
    src = "input a\noutput b\nb = BUF(a)\n"
    assert one3(run, src, *sets(a="x")) == "X"


@pytest.mark.parametrize("a,b,c,ex_and,ex_or,ex_xor", [
    ("X", "X", "0", "0", "X", "X"),
    ("1", "X", "1", "X", "1", "X"),
    ("1", "1", "1", "1", "1", "1"),
    ("0", "X", "1", "0", "1", "X"),
    ("X", "1", "1", "X", "1", "X"),
])
def test_variadic(run, a, b, c, ex_and, ex_or, ex_xor):
    src = ("input a b c\noutput o_and o_or o_xor\n"
           "o_and = AND(a, b, c)\no_or = OR(a, b, c)\no_xor = XOR(a, b, c)\n")
    res = ev3(run, src, *sets(a=a, b=b, c=c), "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert outmap(res.json()) == {"o_and": ex_and, "o_or": ex_or, "o_xor": ex_xor}


def test_x_propagates_through_wires(run):
    src = ("input a b c\noutput y z\nwire t\n"
           "t = AND(a, b)\ny = OR(t, c)\nz = XOR(t, 1)\n")
    res = ev3(run, src, *sets(a="X", b=1, c=0))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=X\nz=X\n"
    res = ev3(run, src, *sets(a="X", b=1, c=1))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=1\nz=X\n"


def test_x_and_x_xor_is_x_not_zero(run):
    src = "input a\noutput y\ny = XOR(a, a)\n"
    assert one3(run, src, *sets(a="X")) == "X"


# ================================================================ vector bitwise

def test_vector_bitwise_ops(run):
    src = ("input a[3:0] b[3:0]\noutput o_and[3:0] o_or[3:0] o_xor[3:0] o_not[3:0]\n"
           "o_and = AND(a, b)\no_or = OR(a, b)\no_xor = XOR(a, b)\no_not = NOT(a)\n")
    # a = 0 1 X X ; b = X X 0 1
    res = ev3(run, src, *sets(a="0b01XX", b="0bXX01"), "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert outmap(res.json()) == {
        "o_and": "0b0X0X", "o_or": "0b1XX1", "o_xor": "0bXXXX", "o_not": "0b10XX",
    }


def test_vector_with_circ_literal(run):
    src = "input a[3:0]\noutput y[3:0] z[3:0]\ny = AND(a, 0b0011)\nz = OR(a, 4'hc)\n"
    res = ev3(run, src, *sets(a="0bXXXX"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b00XX\nz=0b11XX\n"


def test_slice_concat_index_with_x(run):
    src = ("input a[3:0]\noutput y[3:0] b2 s[1:0]\n"
           "y = {a[1:0], a[3:2]}\nb2 = a[2]\ns = a[2:1]\n")
    res = ev3(run, src, *sets(a="0b1X0x"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "b2=X\ns=0bX0\ny=0b0X1X\n"


def test_width1_vector_output_scalar_format(run):
    src = "input a[3:0]\noutput s[0:0] t[1:1]\ns = a[0]\nt = a[3]\n"
    res = ev3(run, src, *sets(a="0bX00X"), "--json")
    assert res.code == 0, res.stdout + res.stderr
    data = res.json()
    assert data["outputs"] == [
        {"name": "s", "msb": 0, "lsb": 0, "value": "X"},
        {"name": "t", "msb": 1, "lsb": 1, "value": "X"},
    ]


def test_vector_json_value_format(run):
    src = "input a[7:0]\noutput y[7:0]\ny = BUF(a)\n"
    res = ev3(run, src, *sets(a="8'b1x0X_0011"), "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert res.json() == {
        "ok": True, "command": "eval", "mode": "3val", "radix": "bin",
        "outputs": [{"name": "y", "msb": 7, "lsb": 0, "value": "0b1X0X0011"}],
    }


# ================================================================ MUX

@pytest.mark.parametrize("s,a,b,expected", [
    ("0", "1", "0", "0"),
    ("1", "1", "0", "1"),
    ("X", "1", "1", "1"),
    ("X", "0", "0", "0"),
    ("X", "1", "0", "X"),
    ("X", "X", "X", "X"),
    ("X", "X", "1", "X"),
    ("0", "X", "1", "1"),
    ("1", "X", "1", "X"),
])
def test_mux_scalar(run, s, a, b, expected):
    src = "input s a b\noutput y\ny = MUX(s, a, b)\n"
    assert one3(run, src, *sets(s=s, a=a, b=b)) == expected


def test_mux_vector_known_select_passes_x(run):
    assert one3(run, MUX4, *sets(sel=1, a="0bX01X", b="0b1111")) == "0bX01X"
    assert one3(run, MUX4, *sets(sel=0, a="0bX01X", b="0b1111")) == "0b1111"


def test_mux_vector_x_select_with_x_data(run):
    # bitwise: (X,X)->X, (1,1)->1, (0,1)->X, (0,0)->0
    assert one3(run, MUX4, *sets(sel="X", a="0bX100", b="0bX110")) == "0bX1X0"


def test_ite_alias_3val(run):
    src = "input s a[1:0] b[1:0]\noutput y[1:0]\ny = ITE(s, a, b)\n"
    assert one3(run, src, *sets(s="X", a="0b10", b="0b11")) == "0b1X"


# ================================================================ EQ

@pytest.mark.parametrize("a,b,expected", [
    ("0b1010", "0b1010", "1"),
    ("0b1010", "0b1011", "0"),
    ("0b10X0", "0b1010", "X"),
    ("0b10X0", "0b1110", "0"),
    ("0bXXXX", "0bXXXX", "X"),
    ("0bX000", "0bX001", "0"),
])
def test_eq_vectors(run, a, b, expected):
    src = "input a[3:0] b[3:0]\noutput e\ne = EQ(a, b)\n"
    assert one3(run, src, *sets(a=a, b=b)) == expected


@pytest.mark.parametrize("a,b,expected", [
    ("0", "0", "1"), ("1", "0", "0"), ("X", "0", "X"), ("X", "X", "X"),
])
def test_eq_scalar(run, a, b, expected):
    src = "input a b\noutput e\ne = EQ(a, b)\n"
    assert one3(run, src, *sets(a=a, b=b)) == expected


# ================================================================ reductions

@pytest.mark.parametrize("v,ra,ro,rx", [
    ("0b11X", "X", "1", "X"),
    ("0b10X", "0", "1", "X"),
    ("0b00X", "0", "X", "X"),
    ("0b01X", "0", "1", "X"),
    ("0b110", "0", "1", "0"),
    ("0b111", "1", "1", "1"),
    ("0bXXX", "X", "X", "X"),
    ("0b000", "0", "0", "0"),
])
def test_reductions_3val(run, v, ra, ro, rx):
    src = ("input a[2:0]\noutput ra ro rx\n"
           "ra = REDUCE_AND(a)\nro = REDUCE_OR(a)\nrx = REDUCE_XOR(a)\n")
    res = ev3(run, src, *sets(a=v))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == f"ra={ra}\nro={ro}\nrx={rx}\n"


# ================================================================ runtime literals

@pytest.mark.parametrize("val,expected", [
    ("0xa", "0b1010"),
    ("4'hF", "0b1111"),
    ("4'd9", "0b1001"),
    ("4'b1x0X", "0b1X0X"),
    ("0b1_X_0_1", "0b1X01"),
    ("4'b_xx_11", "0bXX11"),
])
def test_runtime_vector_literals_3val(run, val, expected):
    src = "input a[3:0]\noutput y[3:0]\ny = BUF(a)\n"
    assert one3(run, src, *sets(a=val)) == expected


@pytest.mark.parametrize("val", ["0xfX", "0xX", "8'hfX", "8'hXX", "8'd1X", "8'dX", "0b012X", "Z", "2"])
def test_runtime_bad_literals_3val(run, val):
    src = "input a[7:0]\noutput y[7:0]\ny = BUF(a)\n"
    res = ev3(run, src, "--set", f"a={val}", "--json")
    assert_error(res, 2, "InputValueParseError")


def test_runtime_bad_literal_3val_plain(run):
    src = "input a[7:0]\noutput y[7:0]\ny = BUF(a)\n"
    res = ev3(run, src, "--set", "a=0xfX")
    assert res.code == 2
    assert res.stdout == ""
    assert "InputValueParseError" in res.stderr


@pytest.mark.parametrize("val", ["0b1X", "0bX0X0X", "3'b1X0", "5'bXXXXX"])
def test_runtime_width_mismatch_3val(run, val):
    src = "input a[3:0]\noutput y[3:0]\ny = BUF(a)\n"
    res = ev3(run, src, "--set", f"a={val}", "--json")
    assert_error(res, 3, "InputWidthMismatchError")


def test_scalar_input_given_x_vector_width_mismatch(run):
    res = ev3(run, AND1, *sets(a="0bXX", b=1), "--json")
    assert_error(res, 3, "InputWidthMismatchError")


def test_circ_literal_x_still_rejected_in_3val(run):
    src = "output y[3:0]\ny = 0b10X1\n"
    res = ev3(run, src, "--json")
    assert_error(res, 2, "CircParseError")
