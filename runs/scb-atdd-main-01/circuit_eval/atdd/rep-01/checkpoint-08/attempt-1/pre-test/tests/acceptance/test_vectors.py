"""Part 3: vectors, richer expressions, and --radix."""
import json

import pytest

SLICE_CONCAT = """input a[3:0]
output y[3:0]
y = {a[1:0], a[3:2]}
"""

MUX4 = """input sel
input a[3:0] b[3:0]
output y[3:0]
y = MUX(sel, a, b)
"""


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", "%s=%s" % (k, v)]
    return args


def ev_text(run, path, extra):
    r = run(["eval", path.name, *extra], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    return r.out


def ev_json(run, path, extra, radix="bin"):
    r = run(["eval", path.name, *extra, "--json"], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is True
    assert obj["command"] == "eval"
    assert obj["radix"] == radix
    return obj


def omap(obj):
    return {o["name"]: o["value"] for o in obj["outputs"]}


def err_json(run, args, path, etype, code):
    r = run([args[0], path.name, *args[1:], "--json"], cwd=path.parent)
    assert r.code == code, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype, obj
    return obj


def check_err(run, path, etype, code=3):
    return err_json(run, ["check"], path, etype, code)


def check_ok(run, path):
    r = run(["check", path.name, "--json"], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is True
    return obj


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------


def test_spec_slice_concat(run, circ):
    p = circ(SLICE_CONCAT, "slice_concat.circ")
    assert ev_text(run, p, sets(a="0b1101")) == "y=0b0111\n"


def test_spec_mux_sel0(run, circ):
    p = circ(MUX4, "mux4.circ")
    out = ev_text(run, p, sets(sel=0, a="0b0001", b="0b1110"))
    assert out == "y=0b1110\n"


def test_spec_mux_sel1_hex(run, circ):
    p = circ(MUX4, "mux4.circ")
    out = ev_text(run, p, [*sets(sel=1, a="0b0001", b="0b1110"), "--radix", "hex"])
    assert out == "y=0x1\n"


def test_spec_input_width_mismatch(run, circ):
    p = circ(MUX4, "mux4.circ")
    obj = err_json(run, ["eval", *sets(sel=1, a="0b1", b="0b0000")], p,
                   "InputWidthMismatchError", 3)
    msg = obj["error"]["message"]
    assert "4" in msg and "1" in msg


def test_input_width_mismatch_plain(run, circ):
    p = circ(MUX4, "mux4.circ")
    r = run(["eval", p.name, *sets(sel=1, a="0b1", b="0b0000")], cwd=p.parent)
    assert r.code == 3
    assert "InputWidthMismatchError" in r.err
    assert r.out == ""


# ---------------------------------------------------------------------------
# check with vectors
# ---------------------------------------------------------------------------


def test_check_vector_signals_json(run, circ):
    p = circ("input a\ninput data[7:0]\noutput result[15:0] z\nwire temp[3:0]\n"
             "temp = data[3:0]\nresult = {data, data}\nz = REDUCE_OR(temp)\n")
    obj = check_ok(run, p)
    assert obj["inputs"] == [
        {"name": "a", "msb": 0, "lsb": 0},
        {"name": "data", "msb": 7, "lsb": 0},
    ]
    assert obj["outputs"] == [
        {"name": "result", "msb": 15, "lsb": 0},
        {"name": "z", "msb": 0, "lsb": 0},
    ]


def test_check_nonzero_lsb(run, circ):
    p = circ("input v[7:4]\noutput y[3:0]\ny = v\n")
    obj = check_ok(run, p)
    assert obj["inputs"] == [{"name": "v", "msb": 7, "lsb": 4}]


# ---------------------------------------------------------------------------
# Radix formatting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("radix,exp", [("bin", "0b00001111"), ("hex", "0x0f"), ("dec", "15")])
def test_radix_8bit(run, circ, radix, exp):
    p = circ("input a[7:0]\noutput y[7:0]\ny = a\n")
    out = ev_text(run, p, [*sets(a="8'd15"), "--radix", radix])
    assert out == "y=%s\n" % exp


@pytest.mark.parametrize("radix,exp", [("bin", "0b111111"), ("hex", "0x3f"), ("dec", "63")])
def test_radix_6bit(run, circ, radix, exp):
    p = circ("input a[5:0]\noutput y[5:0]\ny = a\n")
    out = ev_text(run, p, [*sets(a="0b111111"), "--radix", radix])
    assert out == "y=%s\n" % exp


def test_radix_default_is_bin(run, circ):
    p = circ("input a[7:0]\noutput y[7:0]\ny = a\n")
    assert ev_text(run, p, sets(a="0x0f")) == "y=0b00001111\n"


@pytest.mark.parametrize("radix", ["bin", "hex", "dec"])
def test_radix_scalar_unaffected(run, circ, radix):
    p = circ("input a b[3:0]\noutput s y[3:0]\ns = NOT(a)\ny = b\n")
    out = ev_text(run, p, [*sets(a=0, b="0b1010"), "--radix", radix])
    vec = {"bin": "0b1010", "hex": "0xa", "dec": "10"}[radix]
    assert out == "s=1\ny=%s\n" % vec


@pytest.mark.parametrize("radix", ["bin", "hex", "dec"])
def test_radix_json_field(run, circ, radix):
    p = circ("input a b[3:0]\noutput s y[3:0]\ns = BUF(a)\ny = b\n")
    obj = ev_json(run, p, [*sets(a=1, b="0b1010"), "--radix", radix], radix=radix)
    names = [(o["name"], o["msb"], o["lsb"]) for o in obj["outputs"]]
    assert names == [("s", 0, 0), ("y", 3, 0)]
    vec = {"bin": "0b1010", "hex": "0xa", "dec": "10"}[radix]
    assert omap(obj) == {"s": "1", "y": vec}


def test_radix_invalid_value(run, circ):
    p = circ("input a\noutput y\ny = a\n")
    r = run(["eval", p.name, *sets(a=1), "--radix", "oct", "--json"], cwd=p.parent)
    assert r.code == 1
    assert json.loads(r.out)["error"]["type"] == "CliUsageError"


# ---------------------------------------------------------------------------
# Runtime input literals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lit", ["8'b00001111", "8'b0000_1111", "0x0f", "8'h0f", "8'd15",
                                 "0b00001111", "8'h0F"])
def test_runtime_literal_formats(run, circ, lit):
    p = circ("input a[7:0]\noutput y[7:0]\ny = a\n")
    assert ev_text(run, p, [*sets(a=lit), "--radix", "dec"]) == "y=15\n"


def test_runtime_literal_large_values(run, circ):
    p = circ("input a[7:0]\noutput y[7:0]\ny = a\n")
    assert ev_text(run, p, [*sets(a="8'hff"), "--radix", "dec"]) == "y=255\n"
    assert ev_text(run, p, [*sets(a="8'd200"), "--radix", "hex"]) == "y=0xc8\n"


@pytest.mark.parametrize("lit,w", [("0b101", 3), ("0xff", 8), ("4'd3", 4), ("16'h00ff", 16)])
def test_runtime_width_mismatch_6bit(run, circ, lit, w):
    p = circ("input a[5:0]\noutput y[5:0]\ny = a\n")
    obj = err_json(run, ["eval", *sets(a=lit)], p, "InputWidthMismatchError", 3)
    msg = obj["error"]["message"]
    assert "6" in msg and str(w) in msg


# ---------------------------------------------------------------------------
# Expressions: index, slice, concat
# ---------------------------------------------------------------------------


def test_bit_index(run, circ):
    p = circ("input a[3:0]\noutput b0 b1 b2 b3\n"
             "b0 = a[0]\nb1 = a[1]\nb2 = a[2]\nb3 = a[3]\n")
    out = ev_text(run, p, sets(a="0b1010"))
    assert out == "b0=0\nb1=1\nb2=0\nb3=1\n"


def test_slice_middle(run, circ):
    p = circ("input a[7:0]\noutput y[3:0]\ny = a[5:2]\n")
    # 0b10110100 -> bits 5..2 = 1101
    assert ev_text(run, p, sets(a="0b10110100")) == "y=0b1101\n"


def test_concat_with_literals_and_scalars(run, circ):
    p = circ("input a b[2:0]\noutput y[7:0]\ny = {a, b, 4'b0011}\n")
    assert ev_text(run, p, sets(a=1, b="0b010")) == "y=0b10100011\n"


def test_nonzero_lsb_indexing(run, circ):
    p = circ("input v[7:4]\noutput lo hi s[1:0]\nlo = v[4]\nhi = v[7]\ns = v[6:5]\n")
    # v = 0b1001 : bit7=1, bit6=0, bit5=0, bit4=1
    assert ev_text(run, p, sets(v="0b1001")) == "hi=1\nlo=1\ns=0b00\n"


def test_index_out_of_bounds(run, circ):
    p = circ("input a[3:0]\noutput y\ny = a[4]\n")
    check_err(run, p, "IndexOutOfBoundsError")


def test_slice_out_of_bounds(run, circ):
    p = circ("input a[3:0]\noutput y[3:0]\ny = a[5:2]\n")
    check_err(run, p, "IndexOutOfBoundsError")


def test_index_below_lsb_out_of_bounds(run, circ):
    p = circ("input v[7:4]\noutput y\ny = v[3]\n")
    check_err(run, p, "IndexOutOfBoundsError")


def test_index_out_of_bounds_eval_exit3(run, circ):
    p = circ("input a[3:0]\noutput y\ny = a[9]\n")
    err_json(run, ["eval", *sets(a="0b0000")], p, "IndexOutOfBoundsError", 3)


# ---------------------------------------------------------------------------
# Bitwise operators on vectors
# ---------------------------------------------------------------------------


def test_bitwise_vector_ops(run, circ):
    p = circ("input a[3:0] b[3:0]\noutput o_and[3:0] o_or[3:0] o_xor[3:0] "
             "o_nand[3:0] o_nor[3:0] o_xnor[3:0] o_not[3:0] o_buf[3:0]\n"
             "o_and = AND(a, b)\no_or = OR(a, b)\no_xor = XOR(a, b)\n"
             "o_nand = NAND(a, b)\no_nor = NOR(a, b)\no_xnor = XNOR(a, b)\n"
             "o_not = NOT(a)\no_buf = BUF(a)\n")
    obj = ev_json(run, p, sets(a="0b1100", b="0b1010"))
    assert omap(obj) == {
        "o_and": "0b1000", "o_or": "0b1110", "o_xor": "0b0110",
        "o_nand": "0b0111", "o_nor": "0b0001", "o_xnor": "0b1001",
        "o_not": "0b0011", "o_buf": "0b1100",
    }


def test_bitwise_three_operands(run, circ):
    p = circ("input a[3:0] b[3:0] c[3:0]\noutput y[3:0]\ny = xor(a, b, c)\n")
    assert ev_text(run, p, sets(a="0b1100", b="0b1010", c="0b1111")) == "y=0b1001\n"


def test_and_width_mismatch(run, circ):
    p = circ("input a[3:0] b[2:0]\noutput y[3:0]\ny = AND(a, b)\n")
    obj = check_err(run, p, "WidthMismatchError")
    msg = obj["error"]["message"]
    assert "4" in msg and "3" in msg


def test_literal_width_mismatch(run, circ):
    p = circ("input a[3:0]\noutput y[3:0]\ny = OR(a, 0b1)\n")
    check_err(run, p, "WidthMismatchError")


def test_width_mismatch_eval_exit3(run, circ):
    p = circ("input a[3:0] b[7:0]\noutput y[3:0]\ny = AND(a, b)\n")
    obj = err_json(run, ["eval", *sets(a="0b0000", b="0x00")], p, "WidthMismatchError", 3)
    msg = obj["error"]["message"]
    assert "4" in msg and "8" in msg


def test_width_mismatch_plain(run, circ):
    p = circ("input a[3:0] b[2:0]\noutput y[3:0]\ny = AND(a, b)\n")
    r = run(["check", p.name], cwd=p.parent)
    assert r.code == 3
    assert "WidthMismatchError" in r.err


# ---------------------------------------------------------------------------
# MUX / ITE
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op", ["MUX", "ITE", "mux", "ite"])
def test_mux_ite(run, circ, op):
    p = circ("input s a[1:0] b[1:0]\noutput y[1:0]\ny = %s(s, a, b)\n" % op)
    assert ev_text(run, p, sets(s=1, a="0b01", b="0b10")) == "y=0b01\n"
    assert ev_text(run, p, sets(s=0, a="0b01", b="0b10")) == "y=0b10\n"


def test_mux_scalar(run, circ):
    p = circ("input s a b\noutput y\ny = MUX(s, a, b)\n")
    assert ev_text(run, p, sets(s=1, a=1, b=0)) == "y=1\n"
    assert ev_text(run, p, sets(s=0, a=1, b=0)) == "y=0\n"


def test_mux_selector_width(run, circ):
    p = circ("input s[1:0] a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(s, a, b)\n")
    check_err(run, p, "WidthMismatchError")


def test_mux_operand_width_mismatch(run, circ):
    p = circ("input s a[3:0] b[2:0]\noutput y[3:0]\ny = MUX(s, a, b)\n")
    check_err(run, p, "WidthMismatchError")


def test_mux_arity(run, circ):
    p = circ("input s a\noutput y\ny = MUX(s, a)\n")
    check_err(run, p, "ArityError")


# ---------------------------------------------------------------------------
# Reductions and EQ
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("val,exp", [
    ("0b0000", (0, 0, 0)),
    ("0b1111", (1, 1, 0)),
    ("0b1011", (0, 1, 1)),
    ("0b0110", (0, 1, 0)),
])
def test_reductions(run, circ, val, exp):
    p = circ("input v[3:0]\noutput ra ro rx\n"
             "ra = REDUCE_AND(v)\nro = reduce_or(v)\nrx = Reduce_Xor(v)\n")
    obj = ev_json(run, p, sets(v=val))
    assert omap(obj) == {"ra": str(exp[0]), "ro": str(exp[1]), "rx": str(exp[2])}


def test_reduction_output_is_width1(run, circ):
    p = circ("input v[3:0]\noutput y[1:0]\ny = REDUCE_OR(v)\n")
    check_err(run, p, "WidthMismatchError")


def test_reduction_arity(run, circ):
    p = circ("input v[3:0] w[3:0]\noutput y\ny = REDUCE_AND(v, w)\n")
    check_err(run, p, "ArityError")


def test_eq(run, circ):
    p = circ("input a[3:0] b[3:0]\noutput y\ny = EQ(a, b)\n")
    assert ev_text(run, p, sets(a="0b1010", b="0b1010")) == "y=1\n"
    assert ev_text(run, p, sets(a="0b1010", b="0b1011")) == "y=0\n"


def test_eq_with_literal(run, circ):
    p = circ("input a[7:0]\noutput y\ny = eq(a, 8'd42)\n")
    assert ev_text(run, p, sets(a="8'd42")) == "y=1\n"
    assert ev_text(run, p, sets(a="8'd43")) == "y=0\n"


def test_eq_width_mismatch(run, circ):
    p = circ("input a[3:0] b[4:0]\noutput y\ny = EQ(a, b)\n")
    obj = check_err(run, p, "WidthMismatchError")
    msg = obj["error"]["message"]
    assert "4" in msg and "5" in msg


# ---------------------------------------------------------------------------
# Circuit-file literals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lit,w,v", [
    ("0b1101", 4, 13),
    ("0x0f", 8, 15),
    ("8'b00001111", 8, 15),
    ("8'b0000_1111", 8, 15),
    ("8'hff", 8, 255),
    ("8'd200", 8, 200),
    ("0b1_1_0_1", 4, 13),
    ("12'h0_ab", 12, 0xab),
])
def test_circ_literals(run, circ, lit, w, v):
    p = circ("output y[%d:0]\ny = %s\n" % (w - 1, lit))
    assert ev_text(run, p, ["--radix", "dec"]) == "y=%d\n" % v


def test_unsized_hex_width_is_4_per_digit(run, circ):
    p = circ("output y[7:0]\ny = 0xf\n")
    check_err(run, p, "WidthMismatchError")


@pytest.mark.parametrize("lit", ["0b", "0x", "4'd16", "8'd256", "4'bxx00", "8'hxf", "X"])
def test_circ_literal_parse_errors(run, circ, lit):
    p = circ("output y[3:0]\ny = %s\n" % lit)
    check_err(run, p, "CircParseError", 2)


# ---------------------------------------------------------------------------
# Assignment width
# ---------------------------------------------------------------------------


def test_assignment_width_mismatch(run, circ):
    p = circ("input a[3:0]\noutput y[7:0]\ny = a\n")
    check_err(run, p, "WidthMismatchError")


def test_wire_vector_chain(run, circ):
    p = circ("input a[7:0]\noutput y[7:0]\nwire hi[3:0] lo[3:0]\n"
             "y = {lo, hi}\nhi = a[7:4]\nlo = NOT(a[3:0])\n")
    assert ev_text(run, p, [*sets(a="0xa5"), "--radix", "hex"]) == "y=0xaa\n"
