"""Part 4: 3-valued evaluation (--mode 3val)."""
import itertools
import json

import pytest

AND1 = "input a b\noutput y\ny = AND(a, b)\n"

MUX4 = """input sel
input a[3:0] b[3:0]
output y[3:0]
y = MUX(sel, a, b)
"""

COMPARATOR = """input a[7:0] b[7:0]
output equal
equal = EQ(a, b)
"""

REDUCE_TEST = """input v[3:0]
output r
r = REDUCE_AND(v)
"""

V = ["0", "1", "X"]


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", "%s=%s" % (k, v)]
    return args


def ev3(run, path, extra):
    r = run(["eval", path.name, "--mode", "3val", *extra], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    return r.out


def ev3_json(run, path, extra):
    r = run(["eval", path.name, "--mode", "3val", *extra, "--json"], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is True
    assert obj["command"] == "eval"
    assert obj["mode"] == "3val"
    assert obj["radix"] == "bin"
    return {o["name"]: o["value"] for o in obj["outputs"]}


def err_json(run, path, extra, etype, code):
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
# reference 3-valued semantics
# ---------------------------------------------------------------------------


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
    return "1" if a != b else "0"


def r_not(a):
    return {"0": "1", "1": "0", "X": "X"}[a]


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------


def test_spec_and_1_x(run, circ):
    p = circ(AND1, "and1.circ")
    assert ev3(run, p, sets(a=1, b="X")) == "y=X\n"


def test_spec_and_0_x(run, circ):
    p = circ(AND1, "and1.circ")
    assert ev3(run, p, sets(a=0, b="X")) == "y=0\n"


def test_spec_vector_mux_x_select(run, circ):
    p = circ(MUX4, "mux4.circ")
    assert ev3(run, p, sets(sel="X", a="0b0101", b="0b0111")) == "y=0b01X1\n"


def test_spec_eq_maybe_equal(run, circ):
    p = circ(COMPARATOR, "comparator.circ")
    out = ev3(run, p, sets(a="0b0010_10X0", b="0b0010_1010"))
    assert out == "equal=X\n"


def test_spec_eq_definitely_unequal(run, circ):
    p = circ(COMPARATOR, "comparator.circ")
    out = ev3(run, p, sets(a="0b0010_10X0", b="0b0011_1010"))
    assert out == "equal=0\n"


def test_spec_radix_hex_not_allowed(run, circ):
    p = circ(MUX4, "mux4.circ")
    err_json(run, p, ["--mode", "3val", "--radix", "hex",
                      *sets(sel=0, a="0b0000", b="0b0000")],
             "RadixNotAllowedIn3ValError", 1)


def test_spec_radix_hex_not_allowed_plain(run, circ):
    p = circ(MUX4, "mux4.circ")
    r = run(["eval", p.name, "--mode", "3val", "--radix", "hex",
             *sets(sel=0, a="0b0000", b="0b0000")], cwd=p.parent)
    assert r.code == 1
    assert "RadixNotAllowedIn3ValError" in r.err
    assert r.out == ""


def test_spec_json_output(run, circ):
    p = circ(AND1, "and1.circ")
    r = run(["eval", p.name, "--mode", "3val", *sets(a="X", b=1), "--json"],
            cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert json.loads(r.out) == {
        "ok": True,
        "command": "eval",
        "mode": "3val",
        "radix": "bin",
        "outputs": [{"name": "y", "msb": 0, "lsb": 0, "value": "X"}],
    }


def test_spec_reduce_and_x(run, circ):
    p = circ(REDUCE_TEST, "reduce_test.circ")
    assert ev3(run, p, sets(v="0b11X1")) == "r=X\n"


def test_spec_reduce_and_zero(run, circ):
    p = circ(REDUCE_TEST, "reduce_test.circ")
    assert ev3(run, p, sets(v="0b10X1")) == "r=0\n"


# ---------------------------------------------------------------------------
# --mode flag
# ---------------------------------------------------------------------------


def test_default_mode_is_2val_json(run, circ):
    p = circ(AND1)
    r = run(["eval", p.name, *sets(a=1, b=1), "--json"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert json.loads(r.out)["mode"] == "2val"


def test_explicit_2val_mode(run, circ):
    p = circ(AND1)
    r = run(["eval", p.name, "--mode", "2val", *sets(a=1, b=1), "--json"],
            cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["mode"] == "2val"
    assert obj["outputs"][0]["value"] == "1"


def test_2val_hex_radix_still_works_with_mode_flag(run, circ):
    p = circ(MUX4)
    r = run(["eval", p.name, "--mode", "2val", "--radix", "hex",
             *sets(sel=1, a="0b0001", b="0b1110")], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "y=0x1\n"


def test_x_rejected_in_2val(run, circ):
    p = circ(AND1)
    err_json(run, p, sets(a=1, b="X"), "InputValueParseError", 2)


def test_x_vector_rejected_in_2val(run, circ):
    p = circ(MUX4)
    err_json(run, p, ["--mode", "2val", *sets(sel=1, a="0b01X1", b="0b0000")],
             "InputValueParseError", 2)


def test_invalid_mode_value(run, circ):
    p = circ(AND1)
    r = run(["eval", p.name, "--mode", "4val", *sets(a=1, b=1), "--json"],
            cwd=p.parent)
    assert r.code == 1, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["error"]["type"] == "CliUsageError"


def test_mode_flag_after_sets(run, circ):
    p = circ(AND1)
    r = run(["eval", p.name, *sets(a=1, b="X"), "--mode", "3val"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "y=X\n"


def test_radix_dec_not_allowed(run, circ):
    p = circ(MUX4)
    err_json(run, p, ["--mode", "3val", "--radix", "dec",
                      *sets(sel=0, a="0b0000", b="0b0000")],
             "RadixNotAllowedIn3ValError", 1)


def test_radix_before_mode_not_allowed(run, circ):
    p = circ(MUX4)
    err_json(run, p, ["--radix", "hex", "--mode", "3val",
                      *sets(sel=0, a="0b0000", b="0b0000")],
             "RadixNotAllowedIn3ValError", 1)


def test_radix_bin_allowed(run, circ):
    p = circ(MUX4)
    out = ev3(run, p, ["--radix", "bin", *sets(sel=1, a="0b1X00", b="0b0000")])
    assert out == "y=0b1X00\n"


# ---------------------------------------------------------------------------
# Gate truth tables
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("a", V)
def test_not_buf_truth_table(run, circ, a):
    p = circ("input a\noutput n b\nn = NOT(a)\nb = BUF(a)\n")
    assert ev3_json(run, p, sets(a=a)) == {"n": r_not(a), "b": a}


def test_binary_gate_truth_tables(run, circ):
    p = circ("input a b\noutput o_and o_or o_xor o_nand o_nor o_xnor\n"
             "o_and = AND(a, b)\no_or = OR(a, b)\no_xor = XOR(a, b)\n"
             "o_nand = NOT(AND(a, b))\no_nor = NOT(OR(a, b))\n"
             "o_xnor = NOT(XOR(a, b))\n")
    for a, b in itertools.product(V, V):
        got = ev3_json(run, p, sets(a=a, b=b))
        assert got == {
            "o_and": r_and(a, b),
            "o_or": r_or(a, b),
            "o_xor": r_xor(a, b),
            "o_nand": r_not(r_and(a, b)),
            "o_nor": r_not(r_or(a, b)),
            "o_xnor": r_not(r_xor(a, b)),
        }, (a, b, got)


def test_variadic_gates(run, circ):
    p = circ("input a b c\noutput ya yo yx\n"
             "ya = AND(a, b, c)\nyo = OR(a, b, c)\nyx = XOR(a, b, c)\n")
    for a, b, c in itertools.product(V, V, V):
        got = ev3_json(run, p, sets(a=a, b=b, c=c))
        assert got == {
            "ya": r_and(r_and(a, b), c),
            "yo": r_or(r_or(a, b), c),
            "yx": r_xor(r_xor(a, b), c),
        }, (a, b, c, got)


def test_scalar_mux_truth_table(run, circ):
    p = circ("input s a b\noutput y\ny = MUX(s, a, b)\n")
    for s, a, b in itertools.product(V, V, V):
        if s == "0":
            exp = b
        elif s == "1":
            exp = a
        else:
            exp = a if (a == b and a != "X") else "X"
        got = ev3_json(run, p, sets(s=s, a=a, b=b))
        assert got == {"y": exp}, (s, a, b, got)


def test_lowercase_x_input_accepted(run, circ):
    p = circ(AND1)
    assert ev3(run, p, sets(a="x", b=1)) == "y=X\n"


def test_known_inputs_match_2val(run, circ):
    p = circ("input a b cin\noutput sum cout\nwire t1 t2 t3\n"
             "t1 = XOR(a, b)\nsum = XOR(t1, cin)\nt2 = AND(a, b)\n"
             "t3 = AND(cin, t1)\ncout = OR(t2, t3)\n")
    assert ev3(run, p, sets(a=1, b=0, cin=1)) == "cout=1\nsum=0\n"


def test_full_adder_with_x(run, circ):
    p = circ("input a b cin\noutput sum cout\nwire t1 t2 t3\n"
             "t1 = XOR(a, b)\nsum = XOR(t1, cin)\nt2 = AND(a, b)\n"
             "t3 = AND(cin, t1)\ncout = OR(t2, t3)\n")
    # a=1,b=1 => t2=1 => cout=1 regardless of cin; sum depends on cin
    assert ev3(run, p, sets(a=1, b=1, cin="X")) == "cout=1\nsum=X\n"


# ---------------------------------------------------------------------------
# Vector operations
# ---------------------------------------------------------------------------


def test_vector_bitwise_ops(run, circ):
    p = circ("input a[3:0] b[3:0]\noutput ya[3:0] yo[3:0] yx[3:0] yn[3:0]\n"
             "ya = AND(a, b)\nyo = OR(a, b)\nyx = XOR(a, b)\nyn = NOT(a)\n")
    got = ev3_json(run, p, sets(a="0b01X0", b="0bXXX1"))
    assert got == {
        "ya": "0b0XX0",
        "yo": "0bX1X1",
        "yx": "0bXXX1",  # bit0: 0 XOR 1 = 1 per spec table
        "yn": "0b10X1",
    }


def test_vector_bitwise_ops_more(run, circ):
    p = circ("input a[5:0] b[5:0]\noutput ya[5:0] yo[5:0] yx[5:0]\n"
             "ya = AND(a, b)\nyo = OR(a, b)\nyx = XOR(a, b)\n")
    a = "01X01X"
    b = "000111"
    got = ev3_json(run, p, sets(a="0b" + a, b="0b" + b))
    assert got == {
        "ya": "0b" + "".join(r_and(x, y) for x, y in zip(a, b)),
        "yo": "0b" + "".join(r_or(x, y) for x, y in zip(a, b)),
        "yx": "0b" + "".join(r_xor(x, y) for x, y in zip(a, b)),
    }


def test_vector_mux_known_select(run, circ):
    p = circ(MUX4)
    assert ev3(run, p, sets(sel=0, a="0b1111", b="0bX01X")) == "y=0bX01X\n"
    assert ev3(run, p, sets(sel=1, a="0b1X11", b="0b0000")) == "y=0b1X11\n"


def test_vector_mux_x_select_with_x_data(run, circ):
    p = circ(MUX4)
    assert ev3(run, p, sets(sel="X", a="0bX100", b="0bX110")) == "y=0bX1X0\n"


def test_vector_mux_x_select_all_equal(run, circ):
    p = circ(MUX4)
    assert ev3(run, p, sets(sel="X", a="0b1010", b="0b1010")) == "y=0b1010\n"


def test_eq_definitely_equal(run, circ):
    p = circ(COMPARATOR)
    assert ev3(run, p, sets(a="0b1010_1010", b="0b1010_1010")) == "equal=1\n"


def test_eq_definitely_unequal_known(run, circ):
    p = circ(COMPARATOR)
    assert ev3(run, p, sets(a="0b1010_1010", b="0b1010_1011")) == "equal=0\n"


def test_eq_small_spec_cases(run, circ):
    p = circ("input a[3:0] b[3:0]\noutput y\ny = EQ(a, b)\n")
    assert ev3(run, p, sets(a="0b1010", b="0b1010")) == "y=1\n"
    assert ev3(run, p, sets(a="0b1010", b="0b1011")) == "y=0\n"
    assert ev3(run, p, sets(a="0b10X0", b="0b1010")) == "y=X\n"
    assert ev3(run, p, sets(a="0b10X0", b="0b1110")) == "y=0\n"


def test_eq_both_x(run, circ):
    p = circ("input a[3:0] b[3:0]\noutput y\ny = EQ(a, b)\n")
    assert ev3(run, p, sets(a="0bXXXX", b="0bXXXX")) == "y=X\n"
    assert ev3(run, p, sets(a="0bXXX0", b="0bXXX1")) == "y=0\n"


@pytest.mark.parametrize("v,exp", [
    ("0b111", "1"), ("0b11X", "X"), ("0b10X", "0"), ("0bXXX", "X"), ("0b000", "0"),
])
def test_reduce_and(run, circ, v, exp):
    p = circ("input v[2:0]\noutput r\nr = REDUCE_AND(v)\n")
    assert ev3(run, p, sets(v=v)) == "r=%s\n" % exp


@pytest.mark.parametrize("v,exp", [
    ("0b000", "0"), ("0b00X", "X"), ("0b01X", "1"), ("0bXXX", "X"), ("0b100", "1"),
])
def test_reduce_or(run, circ, v, exp):
    p = circ("input v[2:0]\noutput r\nr = REDUCE_OR(v)\n")
    assert ev3(run, p, sets(v=v)) == "r=%s\n" % exp


@pytest.mark.parametrize("v,exp", [
    ("0b11X", "X"), ("0b110", "0"), ("0b100", "1"), ("0bX00", "X"),
])
def test_reduce_xor(run, circ, v, exp):
    p = circ("input v[2:0]\noutput r\nr = REDUCE_XOR(v)\n")
    assert ev3(run, p, sets(v=v)) == "r=%s\n" % exp


def test_slice_concat_preserve_x(run, circ):
    p = circ("input a[3:0]\noutput y[3:0] hi[1:0] b0\n"
             "y = {a[1:0], a[3:2]}\nhi = a[3:2]\nb0 = a[0]\n")
    got = ev3_json(run, p, sets(a="0b1X0X"))
    assert got == {"y": "0b0X1X", "hi": "0b1X", "b0": "X"}


def test_vector_output_exact_width_digits(run, circ):
    p = circ("input a[7:0]\noutput y[7:0]\ny = BUF(a)\n")
    assert ev3(run, p, sets(a="0b0000_000X")) == "y=0b0000000X\n"


def test_width1_vector_output_scalar_format(run, circ):
    p = circ("input a[3:0]\noutput y[0:0]\ny = a[1]\n")
    assert ev3(run, p, sets(a="0b00X0")) == "y=X\n"


def test_output_x_uppercase_from_lowercase_input(run, circ):
    p = circ("input a[3:0]\noutput y[3:0]\ny = BUF(a)\n")
    assert ev3(run, p, sets(a="0b1x0x")) == "y=0b1X0X\n"


# ---------------------------------------------------------------------------
# Runtime literal parsing in 3val
# ---------------------------------------------------------------------------


def test_sized_binary_with_x(run, circ):
    p = circ("input a[3:0]\noutput y[3:0]\ny = BUF(a)\n")
    assert ev3(run, p, sets(a="4'b10X1")) == "y=0b10X1\n"
    assert ev3(run, p, sets(a="4'b1_0x_1")) == "y=0b10X1\n"


def test_hex_and_dec_inputs_valid_in_3val(run, circ):
    p = circ("input a[7:0]\noutput y[7:0]\ny = BUF(a)\n")
    assert ev3(run, p, sets(a="0xff")) == "y=0b11111111\n"
    assert ev3(run, p, sets(a="8'hff")) == "y=0b11111111\n"
    assert ev3(run, p, sets(a="8'd200")) == "y=0b11001000\n"


@pytest.mark.parametrize("val", ["0xfX", "8'hfX", "8'hxx", "8'dX"])
def test_hex_dec_with_x_invalid(run, circ, val):
    p = circ("input a[7:0]\noutput y[7:0]\ny = BUF(a)\n")
    err_json(run, p, ["--mode", "3val", *sets(a=val)], "InputValueParseError", 2)


@pytest.mark.parametrize("val", ["2", "Z", "XX", "0bX2"])
def test_invalid_literal_3val(run, circ, val):
    p = circ("input a\noutput y\ny = BUF(a)\n")
    err_json(run, p, ["--mode", "3val", *sets(a=val)], "InputValueParseError", 2)


def test_width_mismatch_with_x(run, circ):
    p = circ(MUX4)
    err_json(run, p, ["--mode", "3val", *sets(sel="X", a="0b1X1", b="0b0000")],
             "InputWidthMismatchError", 3)


def test_sized_width_mismatch_with_x(run, circ):
    p = circ(MUX4)
    err_json(run, p, ["--mode", "3val", *sets(sel=1, a="5'b0X101", b="0b0000")],
             "InputWidthMismatchError", 3)


def test_scalar_x_into_vector_mismatch(run, circ):
    p = circ(MUX4)
    err_json(run, p, ["--mode", "3val", *sets(sel=1, a="X", b="0b0000")],
             "InputWidthMismatchError", 3)


def test_unsized_binary_x_for_scalar(run, circ):
    p = circ(AND1)
    assert ev3(run, p, sets(a="0bX", b="1")) == "y=X\n"
