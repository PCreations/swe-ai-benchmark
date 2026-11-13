"""Part 3 acceptance tests: vectors, richer expressions, literals, --radix."""
import re

import pytest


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


def err_json(run, args, code, etype, command):
    res = run(*args, "--json")
    assert res.code == code, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is False
    assert obj["command"] == command
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype, obj
    assert isinstance(obj["error"]["message"], str)
    return obj


def check_ok(run, circ, text):
    name = circ(text)
    res = run("check", name, "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is True
    return obj


def check_err(run, circ, text, code, etype):
    name = circ(text)
    return err_json(run, ("check", name), code, etype, "check")


def ints_in(msg):
    return set(int(x) for x in re.findall(r"\d+", msg))


SLICE_CONCAT = "input a[3:0]\noutput y[3:0]\ny = {a[1:0], a[3:2]}\n"
MUX4 = ("input sel\ninput a[3:0] b[3:0]\noutput y[3:0]\n"
        "y = MUX(sel, a, b)\n")


# ---------------------------------------------------------------- spec examples

def test_spec_slice_concat_text(run, circ):
    name = circ(SLICE_CONCAT, "slice_concat.circ")
    res = run("eval", name, "--set", "a=0b1101")
    assert res.code == 0, res.stderr
    assert res.stdout == "y=0b0111\n"


def test_spec_mux_sel0_text(run, circ):
    name = circ(MUX4, "mux4.circ")
    res = run("eval", name, *sets(sel=0, a="0b0001", b="0b1110"))
    assert res.code == 0, res.stderr
    assert res.stdout == "y=0b1110\n"


def test_spec_mux_sel1_hex(run, circ):
    name = circ(MUX4, "mux4.circ")
    res = run("eval", name, *sets(sel=1, a="0b0001", b="0b1110"),
              "--radix", "hex")
    assert res.code == 0, res.stderr
    assert res.stdout == "y=0x1\n"


def test_spec_input_width_mismatch(run, circ):
    name = circ(MUX4, "mux4.circ")
    res = run("eval", name, *sets(sel=1, a="0b1", b="0b0000"))
    assert res.code == 3
    assert "InputWidthMismatchError" in res.stderr


def test_spec_input_width_mismatch_json(run, circ):
    name = circ(MUX4, "mux4.circ")
    obj = err_json(run, ("eval", name, *sets(sel=1, a="0b1", b="0b0000")),
                   3, "InputWidthMismatchError", "eval")
    assert {1, 4} <= ints_in(obj["error"]["message"])


# ---------------------------------------------------------------- check / interface

def test_check_vector_interface(run, circ):
    obj = check_ok(run, circ,
                   "input sel\ninput data[7:0]\noutput result[15:0]\n"
                   "wire temp[3:0]\ntemp = data[3:0]\n"
                   "result = {data, temp, temp}\n")
    assert obj["inputs"] == [
        {"name": "data", "msb": 7, "lsb": 0},
        {"name": "sel", "msb": 0, "lsb": 0},
    ]
    assert obj["outputs"] == [{"name": "result", "msb": 15, "lsb": 0}]


def test_check_nonzero_lsb(run, circ):
    obj = check_ok(run, circ, "input v[7:4]\noutput y[3:0]\ny = v\n")
    assert obj["inputs"] == [{"name": "v", "msb": 7, "lsb": 4}]
    assert obj["outputs"] == [{"name": "y", "msb": 3, "lsb": 0}]


def test_scalar_index_zero_is_valid(run, circ):
    check_ok(run, circ, "input a\noutput y\ny = BUF(a[0])\n")


def test_eval_json_vector_fields(run, circ):
    name = circ(SLICE_CONCAT)
    obj = eval_json(run, name, "--set", "a=0b1101")
    assert obj["radix"] == "bin"
    assert obj["outputs"] == [{"name": "y", "msb": 3, "lsb": 0,
                               "value": "0b0111"}]


@pytest.mark.parametrize("radix", ["bin", "hex", "dec"])
def test_eval_json_radix_field(run, circ, radix):
    name = circ(SLICE_CONCAT)
    obj = eval_json(run, name, "--set", "a=0b1101", "--radix", radix)
    assert obj["radix"] == radix
    assert outvals(obj)["y"] == {"bin": "0b0111", "hex": "0x7", "dec": "7"}[radix]


# ---------------------------------------------------------------- radix formatting

BUF8 = "input a[7:0]\noutput y[7:0]\ny = a\n"
BUF6 = "input a[5:0]\noutput y[5:0]\ny = a\n"


@pytest.mark.parametrize("radix,exp", [
    ("bin", "0b00001111"), ("hex", "0x0f"), ("dec", "15"),
])
def test_radix_8bit_15(run, circ, radix, exp):
    name = circ(BUF8)
    res = run("eval", name, "--set", "a=8'd15", "--radix", radix)
    assert res.code == 0, res.stderr
    assert res.stdout == "y=%s\n" % exp


@pytest.mark.parametrize("radix,exp", [
    ("bin", "0b111111"), ("hex", "0x3f"), ("dec", "63"),
])
def test_radix_6bit_63(run, circ, radix, exp):
    name = circ(BUF6)
    res = run("eval", name, "--set", "a=0b111111", "--radix", radix)
    assert res.code == 0, res.stderr
    assert res.stdout == "y=%s\n" % exp


def test_radix_default_is_bin(run, circ):
    name = circ(BUF8)
    res = run("eval", name, "--set", "a=0x0f")
    assert res.code == 0, res.stderr
    assert res.stdout == "y=0b00001111\n"


@pytest.mark.parametrize("radix", ["bin", "hex", "dec"])
def test_scalar_output_ignores_radix(run, circ, radix):
    name = circ("input a[3:0]\noutput y z[3:0]\ny = a[2]\nz = a\n")
    res = run("eval", name, "--set", "a=0b0100", "--radix", radix)
    assert res.code == 0, res.stderr
    lines = res.stdout.splitlines()
    assert lines[0] == "y=1"
    assert lines[1] == "z=" + {"bin": "0b0100", "hex": "0x4", "dec": "4"}[radix]


def test_radix_dec_zero(run, circ):
    name = circ(BUF8)
    res = run("eval", name, "--set", "a=8'h00", "--radix", "dec")
    assert res.code == 0, res.stderr
    assert res.stdout == "y=0\n"


def test_radix_inline_equals(run, circ):
    name = circ(BUF8)
    res = run("eval", name, "--set", "a=8'hff", "--radix=hex")
    assert res.code == 0, res.stderr
    assert res.stdout == "y=0xff\n"


def test_radix_invalid_value(run, circ):
    name = circ(BUF8)
    res = run("eval", name, "--set", "a=8'hff", "--radix", "oct", "--json")
    assert res.code != 0
    assert res.json()["ok"] is False


def test_radix_scalar_circuit_unchanged(run, circ):
    name = circ("input a b\noutput y\ny = AND(a, b)\n")
    obj = eval_json(run, name, *sets(a=1, b=1), "--radix", "hex")
    assert obj["radix"] == "hex"
    assert obj["outputs"] == [{"name": "y", "msb": 0, "lsb": 0, "value": "1"}]


# ---------------------------------------------------------------- runtime literals

@pytest.mark.parametrize("lit", [
    "0b00001111", "0x0f", "8'b00001111", "8'h0f", "8'd15",
    "8'b0000_1111", "0b0000_1111", "8'd1_5",
])
def test_runtime_literal_formats(run, circ, lit):
    name = circ(BUF8)
    obj = eval_json(run, name, "--set", "a=" + lit, "--radix", "dec")
    assert outvals(obj) == {"y": "15"}


@pytest.mark.parametrize("lit", ["8'd200", "8'hc8", "0xc8", "8'b11001000"])
def test_runtime_literal_200(run, circ, lit):
    name = circ(BUF8)
    obj = eval_json(run, name, "--set", "a=" + lit, "--radix", "dec")
    assert outvals(obj) == {"y": "200"}


@pytest.mark.parametrize("lit,declw,litw", [
    ("0b1", 4, 1), ("0b11111", 4, 5), ("0x0f", 4, 8), ("0xf_f", 4, 8), ("8'd3", 4, 8),
    ("3'b101", 4, 3),
])
def test_runtime_width_mismatch(run, circ, lit, declw, litw):
    name = circ("input a[3:0]\noutput y[3:0]\ny = a\n")
    obj = err_json(run, ("eval", name, "--set", "a=" + lit), 3,
                   "InputWidthMismatchError", "eval")
    assert {declw, litw} <= ints_in(obj["error"]["message"])


def test_runtime_width_mismatch_vector_given_bit(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\ny = a\n")
    err_json(run, ("eval", name, "--set", "a=1"), 3,
             "InputWidthMismatchError", "eval")


@pytest.mark.parametrize("lit", ["0b", "0x", "8'd256", "0b102", "0xfg", "8'q12"])
def test_runtime_literal_parse_error(run, circ, lit):
    name = circ("input a[7:0]\noutput y[7:0]\ny = a\n")
    err_json(run, ("eval", name, "--set", "a=" + lit), 2,
             "InputValueParseError", "eval")


# ---------------------------------------------------------------- circuit literals

@pytest.mark.parametrize("lit,dec", [
    ("8'b00001111", "15"), ("8'b0000_1111", "15"), ("8'hff", "255"),
    ("8'd200", "200"), ("0x0f", "15"), ("8'd0", "0"), ("8'd255", "255"),
])
def test_circ_literals_8bit(run, circ, lit, dec):
    name = circ("output y[7:0]\ny = %s\n" % lit)
    obj = eval_json(run, name, "--radix", "dec")
    assert outvals(obj) == {"y": dec}


def test_circ_unsized_binary_width(run, circ):
    name = circ("output y[3:0]\ny = 0b1101\n")
    obj = eval_json(run, name, "--radix", "dec")
    assert outvals(obj) == {"y": "13"}
    assert obj["outputs"][0]["msb"] == 3


def test_circ_unsized_hex_width_is_4_per_digit(run, circ):
    # 0x0f has width 8: concatenated with a 4-bit literal gives 12 bits
    name = circ("output y[11:0]\ny = {0x0f, 0b1010}\n")
    obj = eval_json(run, name, "--radix", "hex")
    assert outvals(obj) == {"y": "0x0fa"}


def test_circ_unsized_hex_width_mismatch(run, circ):
    check_err(run, circ, "input a[3:0]\noutput y[3:0]\ny = AND(a, 0x0f)\n",
              3, "WidthMismatchError")


def test_circ_scalar_literals_in_vector_ops(run, circ):
    name = circ("input a[1:0]\noutput y[3:0]\ny = {1, a, 0}\n")
    obj = eval_json(run, name, "--set", "a=0b01", "--radix", "bin")
    assert outvals(obj) == {"y": "0b1010"}


@pytest.mark.parametrize("text", [
    "output y[7:0]\ny = 8'd256\n",
    "output y[3:0]\ny = 4'd16\n",
    "output y[3:0]\ny = 0b\n",
    "output y[7:0]\ny = 0x\n",
    "output y[3:0]\ny = 4'bxx01\n",
    "output y[3:0]\ny = 4'b0X01\n",
    "output y[3:0]\ny = 0b1x01\n",
    "output y[3:0]\ny = 4'b1201\n",
])
def test_circ_literal_parse_errors(run, circ, text):
    check_err(run, circ, text, 2, "CircParseError")


# ---------------------------------------------------------------- slicing / indexing / concat

def test_index_and_slice_eval(run, circ):
    name = circ("input a[7:0]\noutput b0 b7 lo[3:0] mid[3:0] hi[1:0]\n"
                "b0 = a[0]\nb7 = a[7]\nlo = a[3:0]\nmid = a[5:2]\nhi = a[7:6]\n")
    obj = eval_json(run, name, "--set", "a=0b10110110")
    assert outvals(obj) == {"b0": "0", "b7": "1", "lo": "0b0110",
                            "mid": "0b1101", "hi": "0b10"}


def test_slice_with_nonzero_lsb(run, circ):
    name = circ("input v[7:4]\noutput lo hi y[1:0]\n"
                "lo = v[4]\nhi = v[7]\ny = v[6:5]\n")
    obj = eval_json(run, name, "--set", "v=0b1001")
    assert outvals(obj) == {"lo": "1", "hi": "1", "y": "0b00"}
    obj = eval_json(run, name, "--set", "v=0b0110")
    assert outvals(obj) == {"lo": "0", "hi": "0", "y": "0b11"}


def test_concat_msb_first(run, circ):
    name = circ("input a b c\noutput y[2:0]\ny = {a, b, c}\n")
    obj = eval_json(run, name, *sets(a=1, b=0, c=0))
    assert outvals(obj) == {"y": "0b100"}


def test_concat_single_and_nested(run, circ):
    name = circ("input a[1:0] b\noutput y[1:0] z[4:0]\n"
                "y = {a}\nz = {{b, a}, {a[0], b}}\n")
    obj = eval_json(run, name, *sets(a="0b10", b=1))
    assert outvals(obj) == {"y": "0b10", "z": "0b11001"}


def test_concat_bit_reverse(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\ny = {a[0], a[1], a[2], a[3]}\n")
    obj = eval_json(run, name, "--set", "a=0b0011")
    assert outvals(obj) == {"y": "0b1100"}


def test_vector_wire_chain(run, circ):
    name = circ("input a[3:0] b[3:0]\noutput y[3:0]\nwire t[3:0]\n"
                "y = NOT(t)\nt = AND(a, b)\n")
    obj = eval_json(run, name, *sets(a="0b1100", b="0b1010"))
    assert outvals(obj) == {"y": "0b0111"}


@pytest.mark.parametrize("expr", ["a[4]", "a[8]", "a[4:1]", "a[5:3]"])
def test_index_out_of_bounds(run, circ, expr):
    obj = check_err(run, circ, "input a[3:0]\noutput y\nwire w\n"
                    "w = BUF(a[0])\ny = REDUCE_OR(%s)\n" % expr,
                    3, "IndexOutOfBoundsError")
    assert isinstance(obj["error"]["message"], str)


@pytest.mark.parametrize("expr", ["v[3]", "v[8]", "v[5:3]"])
def test_index_out_of_bounds_nonzero_lsb(run, circ, expr):
    check_err(run, circ, "input v[7:4]\noutput y\ny = REDUCE_OR(%s)\n" % expr,
              3, "IndexOutOfBoundsError")


def test_scalar_index_one_out_of_bounds(run, circ):
    check_err(run, circ, "input a\noutput y\ny = a[1]\n",
              3, "IndexOutOfBoundsError")


def test_index_out_of_bounds_eval(run, circ):
    name = circ("input a[3:0]\noutput y\ny = a[4]\n")
    err_json(run, ("eval", name, "--set", "a=0b0000"), 3,
             "IndexOutOfBoundsError", "eval")


@pytest.mark.parametrize("decl", ["input a[3:-1]\n",
                                  "input a[3]\n", "input a[3:]\n"])
def test_bad_vector_declaration(run, circ, decl):
    check_err(run, circ, decl + "output y\ny = BUF(1)\n", 2, "CircParseError")


# ---------------------------------------------------------------- bitwise ops on vectors

def test_bitwise_vector_ops(run, circ):
    name = circ("input a[3:0] b[3:0] c[3:0]\n"
                "output n[3:0] bf[3:0] an[3:0] o[3:0] x[3:0] na[3:0] no[3:0] xn[3:0] a3[3:0]\n"
                "n = NOT(a)\nbf = BUF(a)\nan = AND(a, b)\no = OR(a, b)\n"
                "x = XOR(a, b)\nna = NAND(a, b)\nno = NOR(a, b)\nxn = XNOR(a, b)\n"
                "a3 = and(a, b, c)\n")
    obj = eval_json(run, name, *sets(a="0b1100", b="0b1010", c="0b0110"))
    assert outvals(obj) == {
        "n": "0b0011", "bf": "0b1100", "an": "0b1000", "o": "0b1110",
        "x": "0b0110", "na": "0b0111", "no": "0b0001", "xn": "0b1001",
        "a3": "0b0000",
    }


@pytest.mark.parametrize("op", ["AND", "OR", "XOR", "NAND", "NOR", "XNOR"])
def test_bitwise_width_mismatch(run, circ, op):
    obj = check_err(run, circ, "input a[3:0] b[2:0]\noutput y[3:0]\n"
                    "y = %s(a, b)\n" % op, 3, "WidthMismatchError")
    assert {3, 4} <= ints_in(obj["error"]["message"])


def test_bitwise_width_mismatch_nary(run, circ):
    check_err(run, circ, "input a[3:0] b[3:0] c\noutput y[3:0]\n"
              "y = OR(a, b, c)\n", 3, "WidthMismatchError")


def test_assignment_width_mismatch(run, circ):
    check_err(run, circ, "input a[3:0]\noutput y\ny = BUF(a)\n",
              3, "WidthMismatchError")


def test_assignment_width_mismatch_concat(run, circ):
    check_err(run, circ, "input a[3:0]\noutput y[3:0]\ny = {a, a}\n",
              3, "WidthMismatchError")


def test_width_mismatch_eval_exit(run, circ):
    name = circ("input a[3:0] b[1:0]\noutput y[3:0]\ny = XOR(a, b)\n")
    res = run("eval", name, *sets(a="0b0000", b="0b00"))
    assert res.code == 3
    assert "WidthMismatchError" in res.stderr


# ---------------------------------------------------------------- MUX / ITE

@pytest.mark.parametrize("op", ["MUX", "ITE", "mux", "Ite"])
def test_mux_ite_semantics(run, circ, op):
    name = circ("input s\ninput a[3:0] b[3:0]\noutput y[3:0]\n"
                "y = %s(s, a, b)\n" % op)
    obj = eval_json(run, name, *sets(s=1, a="0b0001", b="0b1110"))
    assert outvals(obj) == {"y": "0b0001"}
    obj = eval_json(run, name, *sets(s=0, a="0b0001", b="0b1110"))
    assert outvals(obj) == {"y": "0b1110"}


def test_mux_scalar(run, circ):
    name = circ("input s a b\noutput y\ny = MUX(s, a, b)\n")
    for s, a, b in [(0, 0, 1), (0, 1, 0), (1, 0, 1), (1, 1, 0)]:
        obj = eval_json(run, name, *sets(s=s, a=a, b=b))
        assert outvals(obj) == {"y": str(a if s else b)}


def test_mux_selector_from_index(run, circ):
    name = circ("input c[1:0] a[1:0] b[1:0]\noutput y[1:0]\n"
                "y = MUX(c[1], a, b)\n")
    obj = eval_json(run, name, *sets(c="0b10", a="0b01", b="0b10"))
    assert outvals(obj) == {"y": "0b01"}


def test_mux_selector_width_error(run, circ):
    obj = check_err(run, circ, "input s[1:0] a[3:0] b[3:0]\noutput y[3:0]\n"
                    "y = MUX(s, a, b)\n", 3, "WidthMismatchError")
    assert {2} <= ints_in(obj["error"]["message"])


def test_mux_operand_width_error(run, circ):
    obj = check_err(run, circ, "input s a[3:0] b[2:0]\noutput y[3:0]\n"
                    "y = MUX(s, a, b)\n", 3, "WidthMismatchError")
    assert {3, 4} <= ints_in(obj["error"]["message"])


@pytest.mark.parametrize("expr", ["MUX(s, a)", "MUX(s, a, a, a)", "ITE(s)"])
def test_mux_arity(run, circ, expr):
    check_err(run, circ, "input s a\noutput y\ny = %s\n" % expr, 3, "ArityError")


# ---------------------------------------------------------------- reductions

@pytest.mark.parametrize("val,rand,ror,rxor", [
    ("0b0000", "0", "0", "0"),
    ("0b1111", "1", "1", "0"),
    ("0b0100", "0", "1", "1"),
    ("0b1101", "0", "1", "1"),
    ("0b0110", "0", "1", "0"),
])
def test_reductions(run, circ, val, rand, ror, rxor):
    name = circ("input v[3:0]\noutput ra ro rx\n"
                "ra = REDUCE_AND(v)\nro = reduce_or(v)\nrx = Reduce_Xor(v)\n")
    obj = eval_json(run, name, "--set", "v=" + val)
    assert outvals(obj) == {"ra": rand, "ro": ror, "rx": rxor}
    for o in obj["outputs"]:
        assert o["msb"] == 0 and o["lsb"] == 0


def test_reduction_on_scalar(run, circ):
    name = circ("input a\noutput y z w\ny = REDUCE_AND(a)\nz = REDUCE_OR(a)\n"
                "w = REDUCE_XOR(a)\n")
    assert outvals(eval_json(run, name, *sets(a=1))) == {"y": "1", "z": "1", "w": "1"}
    assert outvals(eval_json(run, name, *sets(a=0))) == {"y": "0", "z": "0", "w": "0"}


def test_reduction_result_width_mismatch(run, circ):
    check_err(run, circ, "input v[3:0]\noutput y[3:0]\ny = REDUCE_OR(v)\n",
              3, "WidthMismatchError")


@pytest.mark.parametrize("expr", ["REDUCE_AND(v, v)", "REDUCE_OR()", "REDUCE_XOR(v, v)"])
def test_reduction_arity(run, circ, expr):
    name = circ("input v[3:0]\noutput y\ny = %s\n" % expr)
    res = run("check", name, "--json")
    assert res.code in (2, 3)
    obj = res.json()
    assert obj["ok"] is False
    if res.code == 3:
        assert obj["error"]["type"] == "ArityError"


# ---------------------------------------------------------------- EQ

@pytest.mark.parametrize("a,b,exp", [
    ("0b1010", "0b1010", "1"), ("0b1010", "0b1011", "0"),
    ("0b0000", "0b0000", "1"), ("0b1000", "0b0000", "0"),
])
def test_eq(run, circ, a, b, exp):
    name = circ("input a[3:0] b[3:0]\noutput y\ny = EQ(a, b)\n")
    obj = eval_json(run, name, *sets(a=a, b=b), "--radix", "hex")
    assert obj["outputs"] == [{"name": "y", "msb": 0, "lsb": 0, "value": exp}]


def test_eq_with_literal_case_insensitive(run, circ):
    name = circ("input a[7:0]\noutput y\ny = eq(a, 8'hA5)\n")
    assert outvals(eval_json(run, name, "--set", "a=0xa5")) == {"y": "1"}
    assert outvals(eval_json(run, name, "--set", "a=0xa4")) == {"y": "0"}


def test_eq_width_mismatch(run, circ):
    obj = check_err(run, circ, "input a[3:0] b[4:0]\noutput y\ny = EQ(a, b)\n",
                    3, "WidthMismatchError")
    assert {4, 5} <= ints_in(obj["error"]["message"])


@pytest.mark.parametrize("expr", ["EQ(a)", "EQ(a, a, a)"])
def test_eq_arity(run, circ, expr):
    check_err(run, circ, "input a[3:0]\noutput y\ny = %s\n" % expr, 3, "ArityError")


# ---------------------------------------------------------------- composite

def test_composite_circuit(run, circ):
    text = ("input sel\ninput a[7:0] b[7:0]\noutput y[7:0] same par\n"
            "wire hi[3:0] lo[3:0]\n"
            "hi = MUX(sel, a[7:4], b[7:4])\n"
            "lo = XOR(a[3:0], b[3:0])\n"
            "y = {hi, lo}\n"
            "same = EQ(a, b)\n"
            "par = REDUCE_XOR(y)\n")
    name = circ(text)
    obj = eval_json(run, name, *sets(sel=1, a="8'hA5", b="8'h3C"), "--radix", "hex")
    # hi = a[7:4] = 0xA; lo = 0x5 ^ 0xC = 0x9 -> y = 0xa9 (4 ones -> parity 0)
    assert outvals(obj) == {"y": "0xa9", "same": "0", "par": "0"}
    obj = eval_json(run, name, *sets(sel=0, a="8'hA5", b="8'h3C"), "--radix", "dec")
    # hi = 0x3; y = 0x39 = 57 (4 ones -> parity 0)
    assert outvals(obj) == {"y": "57", "same": "0", "par": "0"}
    obj = eval_json(run, name, *sets(sel=0, a="8'h01", b="8'h01"))
    # y = {0x0, 0x0} = 0, same = 1
    assert outvals(obj) == {"y": "0b00000000", "same": "1", "par": "0"}


def test_wide_vector(run, circ):
    name = circ("input a[31:0]\noutput y[31:0]\ny = NOT(a)\n")
    obj = eval_json(run, name, "--set", "a=32'h0000ffff", "--radix", "hex")
    assert outvals(obj) == {"y": "0xffff0000"}


def test_msb_less_than_lsb_rejected(run, circ):
    name = circ("input a[0:3]\noutput y\ny = BUF(1)\n")
    res = run("check", name, "--json")
    assert res.code in (2, 3)
    assert res.json()["ok"] is False
