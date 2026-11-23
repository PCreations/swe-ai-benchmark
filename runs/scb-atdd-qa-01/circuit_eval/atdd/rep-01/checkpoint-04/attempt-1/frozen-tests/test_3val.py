"""Part 4 acceptance tests: 3-valued evaluation (--mode 3val)."""
import itertools

import pytest

AND1 = "input a b\noutput y\ny = AND(a, b)\n"
MUX4 = "input sel\ninput a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(sel, a, b)\n"
COMPARATOR = "input a[7:0] b[7:0]\noutput equal\nequal = EQ(a, b)\n"
REDUCE_TEST = "input v[3:0]\noutput r\nr = REDUCE_AND(v)\n"

V = ("0", "1", "X")


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", f"{k}={v}"]
    return args


def ev3(run, name, *args):
    r = run("eval", name, "--mode", "3val", *args)
    assert r.code == 0, (r.out, r.err)
    return r.out


def ev3_json(run, name, *args):
    r = run("eval", name, "--mode", "3val", *args, "--json")
    assert r.code == 0, (r.out, r.err)
    data = r.json()
    assert data["ok"] is True
    assert data["command"] == "eval"
    assert data["mode"] == "3val"
    assert data["radix"] == "bin"
    return data


def omap(data):
    return {o["name"]: o["value"] for o in data["outputs"]}


def err(run, args, etype, code):
    r = run(*args, "--json")
    assert r.code == code, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype
    assert isinstance(data["error"]["message"], str) and data["error"]["message"]
    return data


# reference 3-valued ops
def r_and(a, b):
    if a == "0" or b == "0":
        return "0"
    if a == "1" and b == "1":
        return "1"
    return "X"


def r_or(a, b):
    if a == "1" or b == "1":
        return "1"
    if a == "0" and b == "0":
        return "0"
    return "X"


def r_xor(a, b):
    if "X" in (a, b):
        return "X"
    return str(int(a) ^ int(b))


def r_not(a):
    return {"0": "1", "1": "0", "X": "X"}[a]


# ---------------- spec examples ----------------

def test_spec_and_1_x(run, circ):
    name = circ(AND1, "and1.circ")
    assert ev3(run, name, *sets(a=1, b="X")) == "y=X\n"


def test_spec_and_0_x(run, circ):
    name = circ(AND1, "and1.circ")
    assert ev3(run, name, *sets(a=0, b="X")) == "y=0\n"


def test_spec_mux_x_select(run, circ):
    name = circ(MUX4, "mux4.circ")
    out = ev3(run, name, *sets(sel="X", a="0b0101", b="0b0111"))
    assert out == "y=0b01X1\n"


def test_spec_eq_x_maybe(run, circ):
    name = circ(COMPARATOR, "comparator.circ")
    out = ev3(run, name, *sets(a="0b0010_10X0", b="0b0010_1010"))
    assert out == "equal=X\n"


def test_spec_eq_x_definitely_unequal(run, circ):
    name = circ(COMPARATOR, "comparator.circ")
    out = ev3(run, name, *sets(a="0b0010_10X0", b="0b0011_1010"))
    assert out == "equal=0\n"


def test_spec_radix_hex_rejected(run, circ):
    name = circ(MUX4, "mux4.circ")
    args = ["eval", name, "--mode", "3val", "--radix", "hex",
            *sets(sel=0, a="0b0000", b="0b0000")]
    err(run, args, "RadixNotAllowedIn3ValError", 1)
    r = run(*args)
    assert r.code == 1


def test_spec_json_output(run, circ):
    name = circ(AND1, "and1.circ")
    r = run("eval", name, "--mode", "3val", *sets(a="X", b=1), "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json() == {
        "ok": True, "command": "eval", "mode": "3val", "radix": "bin",
        "outputs": [{"name": "y", "msb": 0, "lsb": 0, "value": "X"}],
    }


def test_spec_reduce_and_x(run, circ):
    name = circ(REDUCE_TEST, "reduce_test.circ")
    assert ev3(run, name, "--set", "v=0b11X1") == "r=X\n"


def test_spec_reduce_and_zero(run, circ):
    name = circ(REDUCE_TEST, "reduce_test.circ")
    assert ev3(run, name, "--set", "v=0b10X1") == "r=0\n"


# ---------------- mode flag ----------------

def test_mode_2val_explicit(run, circ):
    name = circ(AND1)
    r = run("eval", name, "--mode", "2val", *sets(a=1, b=1), "--json")
    assert r.code == 0, (r.out, r.err)
    data = r.json()
    assert data["mode"] == "2val"
    assert omap(data) == {"y": "1"}


def test_mode_default_is_2val(run, circ):
    name = circ(AND1)
    r = run("eval", name, *sets(a=1, b=0), "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json()["mode"] == "2val"


def test_mode_3val_without_x(run, circ):
    name = circ(AND1)
    assert ev3(run, name, *sets(a=1, b=1)) == "y=1\n"


def test_mode_after_set(run, circ):
    name = circ(AND1)
    r = run("eval", name, *sets(a=1, b="X"), "--mode", "3val")
    assert r.code == 0, (r.out, r.err)
    assert r.out == "y=X\n"


def test_mode_equals_form(run, circ):
    name = circ(AND1)
    r = run("eval", name, "--mode=3val", *sets(a=1, b="X"))
    assert r.code == 0, (r.out, r.err)
    assert r.out == "y=X\n"


def test_lowercase_x_scalar(run, circ):
    name = circ(AND1)
    assert ev3(run, name, *sets(a=1, b="x")) == "y=X\n"


def test_radix_dec_rejected(run, circ):
    name = circ(AND1)
    err(run, ["eval", name, "--mode", "3val", "--radix", "dec",
              *sets(a=1, b=1)], "RadixNotAllowedIn3ValError", 1)


def test_radix_bin_allowed(run, circ):
    name = circ(AND1)
    data = ev3_json(run, name, "--radix", "bin", *sets(a=1, b="X"))
    assert omap(data) == {"y": "X"}


def test_radix_hex_rejected_before_mode(run, circ):
    name = circ(AND1)
    err(run, ["eval", name, "--radix", "hex", "--mode", "3val",
              *sets(a=1, b=1)], "RadixNotAllowedIn3ValError", 1)


# ---------------- scalar truth tables ----------------

GATES = "input a b\noutput o_and o_or o_xor o_nand o_nor o_xnor\n" \
        "o_and = AND(a, b)\no_or = OR(a, b)\no_xor = XOR(a, b)\n" \
        "o_nand = NAND(a, b)\no_nor = NOR(a, b)\no_xnor = XNOR(a, b)\n"


@pytest.mark.parametrize("a,b", list(itertools.product(V, V)))
def test_binary_truth_tables(run, circ, a, b):
    name = circ(GATES)
    data = ev3_json(run, name, *sets(a=a, b=b))
    assert omap(data) == {
        "o_and": r_and(a, b),
        "o_or": r_or(a, b),
        "o_xor": r_xor(a, b),
        "o_nand": r_not(r_and(a, b)),
        "o_nor": r_not(r_or(a, b)),
        "o_xnor": r_not(r_xor(a, b)),
    }


@pytest.mark.parametrize("a", V)
def test_not_buf(run, circ, a):
    name = circ("input a\noutput n b\nn = NOT(a)\nb = BUF(a)\n")
    data = ev3_json(run, name, *sets(a=a))
    assert omap(data) == {"n": r_not(a), "b": a}


@pytest.mark.parametrize("a,b,c", list(itertools.product(V, V, V)))
def test_variadic(run, circ, a, b, c):
    name = circ("input a b c\noutput p q r\n"
                "p = AND(a, b, c)\nq = OR(a, b, c)\nr = XOR(a, b, c)\n")
    data = ev3_json(run, name, *sets(a=a, b=b, c=c))
    assert omap(data) == {
        "p": r_and(r_and(a, b), c),
        "q": r_or(r_or(a, b), c),
        "r": r_xor(r_xor(a, b), c),
    }


@pytest.mark.parametrize("s,a,b", list(itertools.product(V, V, V)))
def test_scalar_mux(run, circ, s, a, b):
    name = circ("input s a b\noutput y\ny = MUX(s, a, b)\n")
    data = ev3_json(run, name, *sets(s=s, a=a, b=b))
    if s == "0":
        exp = b
    elif s == "1":
        exp = a
    else:
        exp = a if a == b else "X"
    assert omap(data) == {"y": exp}


def test_x_propagates_through_chain(run, circ):
    name = circ("input a b c\noutput y\nwire t\nt = XOR(a, b)\n"
                "y = OR(t, c)\n")
    assert ev3(run, name, *sets(a="X", b=0, c=0)) == "y=X\n"
    assert ev3(run, name, *sets(a="X", b=0, c=1)) == "y=1\n"


def test_and_x_x_is_x_not_simplified(run, circ):
    # XOR(a, a) with a = X is X (no algebraic simplification)
    name = circ("input a\noutput y\ny = XOR(a, a)\n")
    assert ev3(run, name, *sets(a="X")) == "y=X\n"


# ---------------- vectors ----------------

VEC_GATES = "input a[3:0] b[3:0]\noutput p[3:0] q[3:0] r[3:0] n[3:0]\n" \
            "p = AND(a, b)\nq = OR(a, b)\nr = XOR(a, b)\nn = NOT(a)\n"


def test_vector_bitwise(run, circ):
    name = circ(VEC_GATES)
    a, b = "01X1", "XX10"
    data = ev3_json(run, name, *sets(a="0b" + a, b="0b" + b))
    exp = {
        "p": "0b" + "".join(r_and(x, y) for x, y in zip(a, b)),
        "q": "0b" + "".join(r_or(x, y) for x, y in zip(a, b)),
        "r": "0b" + "".join(r_xor(x, y) for x, y in zip(a, b)),
        "n": "0b" + "".join(r_not(x) for x in a),
    }
    assert omap(data) == exp


def test_vector_text_output_order_and_format(run, circ):
    name = circ(VEC_GATES)
    out = ev3(run, name, *sets(a="0b01X1", b="0bXX10"))
    assert out == "n=0b10X0\np=0b0X10\nq=0bX1X1\nr=0bXXX1\n"


def test_vector_json_msb_lsb(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\ny = NOT(a)\n")
    data = ev3_json(run, name, "--set", "a=0b1X0x")
    assert data["outputs"] == [
        {"name": "y", "msb": 3, "lsb": 0, "value": "0b0X1X"}]


def test_sized_binary_with_x(run, circ):
    name = circ(MUX4)
    out = ev3(run, name, *sets(sel=1, a="4'b1x_0X", b="4'b0000"))
    assert out == "y=0b1X0X\n"


def test_hex_input_allowed_in_3val(run, circ):
    name = circ(MUX4)
    out = ev3(run, name, *sets(sel="X", a="0xa", b="4'hb"))
    assert out == "y=0b101X\n"


def test_dec_input_allowed_in_3val(run, circ):
    name = circ(MUX4)
    out = ev3(run, name, *sets(sel="X", a="4'd5", b="0b0111"))
    assert out == "y=0b01X1\n"


def test_vector_all_x_output(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\ny = BUF(a)\n")
    assert ev3(run, name, "--set", "a=0bXXXX") == "y=0bXXXX\n"


def test_width1_vector_scalar_format(run, circ):
    name = circ("input a[0:0] b\noutput y[0:0]\ny = AND(a, b)\n")
    assert ev3(run, name, *sets(a="0bX", b=1)) == "y=X\n"


def test_slice_and_concat_with_x(run, circ):
    name = circ("input a[3:0]\noutput y[3:0] z\n"
                "y = {a[1:0], a[3:2]}\nz = a[1]\n")
    out = ev3(run, name, "--set", "a=0b10X1")
    assert out == "y=0bX110\nz=X\n"


def test_vector_mux_per_bit(run, circ):
    name = circ("input s\ninput a[7:0] b[7:0]\noutput y[7:0]\n"
                "y = MUX(s, a, b)\n")
    out = ev3(run, name, *sets(s="X", a="0b01X0_1100", b="0b01X1_0110"))
    assert out == "y=0b01XXX1X0\n"


def test_vector_mux_known_select(run, circ):
    name = circ(MUX4)
    assert ev3(run, name, *sets(sel=0, a="0b1111", b="0b0X01")) == "y=0b0X01\n"
    assert ev3(run, name, *sets(sel=1, a="0bX111", b="0b0X01")) == "y=0bX111\n"


# ---------------- EQ ----------------

@pytest.mark.parametrize("a,b,exp", [
    ("0b1010", "0b1010", "1"),
    ("0b1010", "0b1011", "0"),
    ("0b10X0", "0b1010", "X"),
    ("0b10X0", "0b1110", "0"),
    ("0bXXXX", "0bXXXX", "X"),
    ("0bX0X0", "0bX1X1", "0"),
])
def test_eq_vectors(run, circ, a, b, exp):
    name = circ("input a[3:0] b[3:0]\noutput e\ne = EQ(a, b)\n")
    data = ev3_json(run, name, *sets(a=a, b=b))
    assert omap(data) == {"e": exp}


@pytest.mark.parametrize("a,b", list(itertools.product(V, V)))
def test_eq_scalar(run, circ, a, b):
    name = circ("input a b\noutput e\ne = EQ(a, b)\n")
    data = ev3_json(run, name, *sets(a=a, b=b))
    exp = "X" if "X" in (a, b) else ("1" if a == b else "0")
    assert omap(data) == {"e": exp}


# ---------------- reductions ----------------

def _ref_reduce(bits, op):
    acc = bits[0]
    for b in bits[1:]:
        acc = op(acc, b)
    return acc


@pytest.mark.parametrize("v", ["11X", "10X", "00X", "01X", "110", "111",
                               "000", "XXX", "X0X", "1X1"])
def test_reductions(run, circ, v):
    name = circ("input v[2:0]\noutput ra ro rx\n"
                "ra = REDUCE_AND(v)\nro = REDUCE_OR(v)\nrx = REDUCE_XOR(v)\n")
    data = ev3_json(run, name, "--set", f"v=0b{v}")
    assert omap(data) == {
        "ra": _ref_reduce(v, r_and),
        "ro": _ref_reduce(v, r_or),
        "rx": _ref_reduce(v, r_xor),
    }


def test_spec_reduction_examples(run, circ):
    name = circ("input v[2:0]\noutput ra ro rx\n"
                "ra = REDUCE_AND(v)\nro = REDUCE_OR(v)\nrx = REDUCE_XOR(v)\n")
    assert ev3(run, name, "--set", "v=0b11X") == "ra=X\nro=1\nrx=X\n"
    assert ev3(run, name, "--set", "v=0b10X") == "ra=0\nro=1\nrx=X\n"
    assert ev3(run, name, "--set", "v=0b00X") == "ra=0\nro=X\nrx=X\n"
    assert ev3(run, name, "--set", "v=0b110") == "ra=0\nro=1\nrx=0\n"


# ---------------- input errors ----------------

@pytest.mark.parametrize("val", ["0xfX", "0xX", "8'hfX", "8'hXf", "8'dX"])
def test_hex_dec_with_x_rejected(run, circ, val):
    name = circ("input a[7:0]\noutput y[7:0]\ny = BUF(a)\n")
    err(run, ["eval", name, "--mode", "3val", "--set", f"a={val}"],
        "InputValueParseError", 2)


@pytest.mark.parametrize("val", ["Z", "2", "XX", "?"])
def test_bad_scalar_rejected(run, circ, val):
    name = circ(AND1)
    err(run, ["eval", name, "--mode", "3val", "--set", f"a={val}",
              "--set", "b=1"], "InputValueParseError", 2)


def test_width_mismatch_with_x(run, circ):
    name = circ(MUX4)
    err(run, ["eval", name, "--mode", "3val",
              *sets(sel="X", a="0b01X", b="0b0000")],
        "InputWidthMismatchError", 3)


def test_sized_width_mismatch_with_x(run, circ):
    name = circ(MUX4)
    err(run, ["eval", name, "--mode", "3val",
              *sets(sel="X", a="3'b01X", b="0b0000")],
        "InputWidthMismatchError", 3)


def test_scalar_x_on_vector_input_mismatch(run, circ):
    name = circ(MUX4)
    err(run, ["eval", name, "--mode", "3val",
              *sets(sel=0, a="X", b="0b0000")],
        "InputWidthMismatchError", 3)
