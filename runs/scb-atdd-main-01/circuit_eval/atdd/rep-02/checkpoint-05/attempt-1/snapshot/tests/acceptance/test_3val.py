"""Part 4 acceptance tests: 3-valued evaluation (--mode 3val)."""
import itertools

import pytest


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", "%s=%s" % (k, v)]
    return args


def eval3(run, name, *args):
    res = run("eval", name, "--mode", "3val", *args, "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is True
    assert obj["command"] == "eval"
    assert obj["mode"] == "3val"
    return {o["name"]: o["value"] for o in obj["outputs"]}


def assert_error(res, code, etype):
    assert res.code == code, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is False
    assert obj["command"] == "eval"
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype, obj
    assert isinstance(obj["error"]["message"], str)
    return obj


AND1 = "input a b\noutput y\ny = AND(a, b)\n"
MUX4 = ("input sel\ninput a[3:0] b[3:0]\noutput y[3:0]\n"
        "y = MUX(sel, a, b)\n")
COMPARATOR = "input a[7:0] b[7:0]\noutput equal\nequal = EQ(a, b)\n"
REDUCE_TEST = "input v[3:0]\noutput r\nr = REDUCE_AND(v)\n"

V = ["0", "1", "X"]


def t_not(a):
    return {"0": "1", "1": "0", "X": "X"}[a]


def t_and(a, b):
    if a == "0" or b == "0":
        return "0"
    if a == "1" and b == "1":
        return "1"
    return "X"


def t_or(a, b):
    if a == "1" or b == "1":
        return "1"
    if a == "0" and b == "0":
        return "0"
    return "X"


def t_xor(a, b):
    if a == "X" or b == "X":
        return "X"
    return str(int(a) ^ int(b))


def t_mux(s, a, b):
    if s == "0":
        return b
    if s == "1":
        return a
    return a if a == b else "X"


# ---------------------------------------------------------------- spec examples

def test_spec_and_1_x_text(run, circ):
    name = circ(AND1, "and1.circ")
    res = run("eval", name, "--mode", "3val", *sets(a=1, b="X"))
    assert res.code == 0, res.stderr
    assert res.stdout == "y=X\n"


def test_spec_and_0_x_text(run, circ):
    name = circ(AND1, "and1.circ")
    res = run("eval", name, "--mode", "3val", *sets(a=0, b="X"))
    assert res.code == 0, res.stderr
    assert res.stdout == "y=0\n"


def test_spec_mux_x_select_text(run, circ):
    name = circ(MUX4, "mux4.circ")
    res = run("eval", name, "--mode", "3val",
              *sets(sel="X", a="0b0101", b="0b0111"))
    assert res.code == 0, res.stderr
    assert res.stdout == "y=0b01X1\n"


def test_spec_eq_uncertain_text(run, circ):
    name = circ(COMPARATOR, "comparator.circ")
    res = run("eval", name, "--mode", "3val",
              *sets(a="0b0010_10X0", b="0b0010_1010"))
    assert res.code == 0, res.stderr
    assert res.stdout == "equal=X\n"


def test_spec_eq_definitely_unequal_text(run, circ):
    name = circ(COMPARATOR, "comparator.circ")
    res = run("eval", name, "--mode", "3val",
              *sets(a="0b0010_10X0", b="0b0011_1010"))
    assert res.code == 0, res.stderr
    assert res.stdout == "equal=0\n"


def test_spec_radix_hex_rejected(run, circ):
    name = circ(MUX4, "mux4.circ")
    res = run("eval", name, "--mode", "3val", "--radix", "hex",
              *sets(sel=0, a="0b0000", b="0b0000"))
    assert res.code == 1
    assert "RadixNotAllowedIn3ValError" in res.stderr


def test_spec_json_output(run, circ):
    name = circ(AND1, "and1.circ")
    res = run("eval", name, "--mode", "3val", *sets(a="X", b=1), "--json")
    assert res.code == 0, res.stderr
    assert res.json() == {
        "ok": True, "command": "eval", "mode": "3val", "radix": "bin",
        "outputs": [{"name": "y", "msb": 0, "lsb": 0, "value": "X"}],
    }


def test_spec_reduce_and_x(run, circ):
    name = circ(REDUCE_TEST, "reduce_test.circ")
    res = run("eval", name, "--mode", "3val", "--set", "v=0b11X1")
    assert res.code == 0, res.stderr
    assert res.stdout == "r=X\n"


def test_spec_reduce_and_zero(run, circ):
    name = circ(REDUCE_TEST, "reduce_test.circ")
    res = run("eval", name, "--mode", "3val", "--set", "v=0b10X1")
    assert res.code == 0, res.stderr
    assert res.stdout == "r=0\n"


# ---------------------------------------------------------------- mode flag

def test_default_mode_is_2val_json(run, circ):
    name = circ(AND1)
    res = run("eval", name, *sets(a=1, b=1), "--json")
    assert res.code == 0, res.stderr
    assert res.json()["mode"] == "2val"


def test_explicit_2val_mode(run, circ):
    name = circ(AND1)
    res = run("eval", name, "--mode", "2val", *sets(a=1, b=1), "--json")
    assert res.code == 0, res.stderr
    obj = res.json()
    assert obj["mode"] == "2val"
    assert obj["outputs"][0]["value"] == "1"


def test_mode_equals_syntax(run, circ):
    name = circ(AND1)
    res = run("eval", name, "--mode=3val", *sets(a=1, b="X"))
    assert res.code == 0, res.stderr
    assert res.stdout == "y=X\n"


def test_invalid_mode_value(run, circ):
    name = circ(AND1)
    res = run("eval", name, "--mode", "4val", *sets(a=1, b=1), "--json")
    assert res.code == 1, (res.stdout, res.stderr)
    assert res.json()["ok"] is False


def test_x_rejected_in_2val(run, circ):
    name = circ(AND1)
    res = run("eval", name, *sets(a=1, b="X"), "--json")
    assert_error(res, 2, "InputValueParseError")


def test_x_vector_rejected_in_2val(run, circ):
    name = circ(MUX4)
    res = run("eval", name, *sets(sel=0, a="0b01X1", b="0b0000"), "--json")
    assert_error(res, 2, "InputValueParseError")


# ---------------------------------------------------------------- radix

@pytest.mark.parametrize("radix", ["hex", "dec"])
def test_radix_not_allowed_json(run, circ, radix):
    name = circ(MUX4)
    res = run("eval", name, "--mode", "3val", "--radix", radix,
              *sets(sel=0, a="0b0000", b="0b0000"), "--json")
    assert_error(res, 1, "RadixNotAllowedIn3ValError")


def test_radix_dec_rejected_text(run, circ):
    name = circ(AND1)
    res = run("eval", name, "--mode", "3val", "--radix", "dec",
              *sets(a=1, b=1))
    assert res.code == 1
    assert "RadixNotAllowedIn3ValError" in res.stderr
    assert res.stdout == ""


def test_radix_bin_allowed_in_3val(run, circ):
    name = circ(MUX4)
    res = run("eval", name, "--mode", "3val", "--radix", "bin",
              *sets(sel=1, a="0b1X01", b="0b0000"), "--json")
    assert res.code == 0, res.stderr
    obj = res.json()
    assert obj["radix"] == "bin"
    assert obj["mode"] == "3val"
    assert obj["outputs"][0]["value"] == "0b1X01"


def test_radix_hex_still_allowed_in_2val(run, circ):
    name = circ(MUX4)
    res = run("eval", name, "--mode", "2val", "--radix", "hex",
              *sets(sel=1, a="0b1010", b="0b0000"))
    assert res.code == 0, res.stderr
    assert res.stdout == "y=0xa\n"


# ---------------------------------------------------------------- truth tables

@pytest.mark.parametrize("a", V)
def test_not_buf_tables(run, circ, a):
    name = circ("input a\noutput n b\nn = NOT(a)\nb = BUF(a)\n")
    assert eval3(run, name, *sets(a=a)) == {"n": t_not(a), "b": a}


@pytest.mark.parametrize("a,b", list(itertools.product(V, V)))
def test_binary_gate_tables(run, circ, a, b):
    name = circ("input a b\noutput o_and o_or o_xor\n"
                "o_and = AND(a, b)\no_or = OR(a, b)\no_xor = XOR(a, b)\n")
    assert eval3(run, name, *sets(a=a, b=b)) == {
        "o_and": t_and(a, b), "o_or": t_or(a, b), "o_xor": t_xor(a, b)}


@pytest.mark.parametrize("a,b", list(itertools.product(V, V)))
def test_nand_nor_xnor_tables(run, circ, a, b):
    name = circ("input a b\noutput p q r\n"
                "p = NAND(a, b)\nq = NOR(a, b)\nr = XNOR(a, b)\n")
    assert eval3(run, name, *sets(a=a, b=b)) == {
        "p": t_not(t_and(a, b)), "q": t_not(t_or(a, b)),
        "r": t_not(t_xor(a, b))}


@pytest.mark.parametrize("s,a,b", list(itertools.product(V, V, V)))
def test_scalar_mux_table(run, circ, s, a, b):
    name = circ("input s a b\noutput y\ny = MUX(s, a, b)\n")
    assert eval3(run, name, *sets(s=s, a=a, b=b)) == {"y": t_mux(s, a, b)}


@pytest.mark.parametrize("a,b,c", [
    ("1", "1", "X"), ("1", "X", "0"), ("X", "X", "X"), ("1", "1", "1"),
    ("0", "X", "X"),
])
def test_variadic_gates(run, circ, a, b, c):
    name = circ("input a b c\noutput p q r\n"
                "p = AND(a, b, c)\nq = OR(a, b, c)\nr = XOR(a, b, c)\n")
    assert eval3(run, name, *sets(a=a, b=b, c=c)) == {
        "p": t_and(t_and(a, b), c), "q": t_or(t_or(a, b), c),
        "r": t_xor(t_xor(a, b), c)}


# ---------------------------------------------------------------- literals

def test_lowercase_x_scalar(run, circ):
    name = circ(AND1)
    assert eval3(run, name, *sets(a=1, b="x")) == {"y": "X"}


def test_lowercase_x_vector_output_uppercase(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\ny = BUF(a)\n")
    assert eval3(run, name, *sets(a="0b1x0x")) == {"y": "0b1X0X"}


def test_sized_binary_with_x(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\ny = a\n")
    assert eval3(run, name, *sets(a="4'b1X_0x")) == {"y": "0b1X0X"}


def test_hex_and_dec_inputs_valid_in_3val(run, circ):
    name = circ("input a[7:0] b[7:0] c[7:0]\noutput p[7:0] q[7:0] r[7:0]\n"
                "p = a\nq = b\nr = c\n")
    assert eval3(run, name, *sets(a="0xff", b="8'hff", c="8'd200")) == {
        "p": "0b11111111", "q": "0b11111111", "r": "0b11001000"}


@pytest.mark.parametrize("bad", ["0xfX", "8'hfX", "8'dX", "0xX", "8'hxx"])
def test_hex_dec_with_x_rejected(run, circ, bad):
    name = circ("input a[7:0]\noutput y[7:0]\ny = a\n")
    res = run("eval", name, "--mode", "3val", "--set", "a=" + bad, "--json")
    assert_error(res, 2, "InputValueParseError")


@pytest.mark.parametrize("bad", ["2", "Z", "xx", "0bZ"])
def test_invalid_scalar_3val(run, circ, bad):
    name = circ(AND1)
    res = run("eval", name, "--mode", "3val", *sets(a=1), "--set",
              "b=" + bad, "--json")
    assert res.code in (2, 3), (res.stdout, res.stderr)
    assert res.json()["ok"] is False


def test_invalid_binary_char_3val(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\ny = a\n")
    res = run("eval", name, "--mode", "3val", "--set", "a=0b10Z1", "--json")
    assert_error(res, 2, "InputValueParseError")


def test_width_mismatch_with_x(run, circ):
    name = circ(MUX4)
    res = run("eval", name, "--mode", "3val",
              *sets(sel=0, a="0b1X1", b="0b0000"), "--json")
    assert_error(res, 3, "InputWidthMismatchError")


def test_sized_width_mismatch_with_x(run, circ):
    name = circ(MUX4)
    res = run("eval", name, "--mode", "3val",
              *sets(sel=0, a="5'b1X1X0", b="0b0000"), "--json")
    assert_error(res, 3, "InputWidthMismatchError")


def test_circuit_file_cannot_contain_x_literal(run, circ):
    name = circ("input a\noutput y\ny = AND(a, 0bX)\n")
    res = run("check", name, "--json")
    assert res.code != 0
    assert res.json()["ok"] is False


def test_circuit_file_cannot_contain_x_literal_eval_3val(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\ny = AND(a, 4'b1X10)\n")
    res = run("eval", name, "--mode", "3val", "--set", "a=0b1111", "--json")
    assert res.code != 0
    assert res.json()["ok"] is False


# ---------------------------------------------------------------- vector ops

def test_vector_mux_x_select_per_bit(run, circ):
    name = circ(MUX4)
    assert eval3(run, name, *sets(sel="X", a="0b01X0", b="0b0110")) == {
        "y": "0b01X0"}


def test_vector_mux_known_select_passes_x(run, circ):
    name = circ(MUX4)
    assert eval3(run, name, *sets(sel=0, a="0b1111", b="0bX0X0")) == {
        "y": "0bX0X0"}
    assert eval3(run, name, *sets(sel=1, a="0bX1X1", b="0b0000")) == {
        "y": "0bX1X1"}


def test_vector_bitwise_ops(run, circ):
    name = circ("input a[3:0] b[3:0]\noutput p[3:0] q[3:0] r[3:0] n[3:0]\n"
                "p = AND(a, b)\nq = OR(a, b)\nr = XOR(a, b)\nn = NOT(a)\n")
    # a = 0 1 X X ; b = X X 0 1
    assert eval3(run, name, *sets(a="0b01XX", b="0bXX01")) == {
        "p": "0b0X0X", "q": "0bX1X1", "r": "0bXXXX", "n": "0b10XX"}


@pytest.mark.parametrize("a,b,exp", [
    ("0b1010", "0b1010", "1"),
    ("0b1010", "0b1011", "0"),
    ("0b10X0", "0b1010", "X"),
    ("0b10X0", "0b1110", "0"),
    ("0bXXXX", "0bXXXX", "X"),
    ("0bX0X0", "0bX1X0", "0"),
])
def test_eq_3val(run, circ, a, b, exp):
    name = circ("input a[3:0] b[3:0]\noutput y\ny = EQ(a, b)\n")
    assert eval3(run, name, *sets(a=a, b=b)) == {"y": exp}


@pytest.mark.parametrize("v,ra,ro,rx", [
    ("0b011X", "0", "1", "X"),
    ("0b111X", "X", "1", "X"),
    ("0b000X", "0", "X", "X"),
    ("0b0110", "0", "1", "0"),
    ("0b1111", "1", "1", "0"),
    ("0b0000", "0", "0", "0"),
    ("0bXXXX", "X", "X", "X"),
])
def test_reductions_3val(run, circ, v, ra, ro, rx):
    name = circ("input v[3:0]\noutput ra ro rx\n"
                "ra = REDUCE_AND(v)\nro = REDUCE_OR(v)\nrx = REDUCE_XOR(v)\n")
    assert eval3(run, name, *sets(v=v)) == {"ra": ra, "ro": ro, "rx": rx}


@pytest.mark.parametrize("v,ra,ro,rx", [
    ("0b11X", "X", "1", "X"),
    ("0b10X", "0", "1", "X"),
    ("0b00X", "0", "X", "X"),
    ("0b01X", "0", "1", "X"),
    ("0b110", "0", "1", "0"),
])
def test_reductions_spec_values(run, circ, v, ra, ro, rx):
    name = circ("input v[2:0]\noutput ra ro rx\n"
                "ra = REDUCE_AND(v)\nro = REDUCE_OR(v)\nrx = REDUCE_XOR(v)\n")
    assert eval3(run, name, *sets(v=v)) == {"ra": ra, "ro": ro, "rx": rx}


def test_slice_concat_preserve_x(run, circ):
    name = circ("input a[3:0]\noutput y[3:0] z[5:0]\n"
                "y = {a[1:0], a[3:2]}\nz = {a, a[0], a[3]}\n")
    assert eval3(run, name, *sets(a="0b1X01")) == {
        "y": "0b011X", "z": "0b1X0111"}


def test_width1_vector_scalar_format(run, circ):
    name = circ("input a[3:0]\noutput y[0:0] z\ny = a[2]\nz = a[1]\n")
    res = run("eval", name, "--mode", "3val", "--set", "a=0b0X10")
    assert res.code == 0, res.stderr
    assert res.stdout == "y=X\nz=1\n"


def test_constants_with_x_inputs(run, circ):
    name = circ("input a\noutput p q r s\n"
                "p = AND(a, 0)\nq = OR(a, 1)\nr = AND(a, 1)\ns = XOR(a, 0)\n")
    assert eval3(run, name, *sets(a="X")) == {
        "p": "0", "q": "1", "r": "X", "s": "X"}


def test_x_propagates_through_wires(run, circ):
    name = circ("input a b c\noutput y\nwire t u\n"
                "t = AND(a, b)\nu = OR(t, c)\ny = NOT(u)\n")
    assert eval3(run, name, *sets(a="X", b=1, c=0)) == {"y": "X"}
    assert eval3(run, name, *sets(a="X", b=0, c=0)) == {"y": "1"}
    assert eval3(run, name, *sets(a="X", b=1, c=1)) == {"y": "0"}


def test_3val_without_x_matches_2val(run, circ):
    name = circ("input a[3:0] b[3:0]\noutput s[3:0] e\n"
                "s = XOR(a, b)\ne = EQ(a, b)\n")
    assert eval3(run, name, *sets(a="0b1100", b="0b1010")) == {
        "s": "0b0110", "e": "0"}


def test_3val_text_outputs_sorted(run, circ):
    name = circ("input a b\noutput zeta alpha[1:0]\n"
                "zeta = AND(a, b)\nalpha = {a, b}\n")
    res = run("eval", name, "--mode", "3val", *sets(a="X", b=1))
    assert res.code == 0, res.stderr
    assert res.stdout == "alpha=0bX1\nzeta=X\n"


def test_3val_missing_input_still_error(run, circ):
    name = circ(AND1)
    res = run("eval", name, "--mode", "3val", *sets(a="X"), "--json")
    assert_error(res, 1, "MissingInputError")


def test_3val_unknown_input_still_error(run, circ):
    name = circ(AND1)
    res = run("eval", name, "--mode", "3val",
              *sets(a="X", b=1, c="X"), "--json")
    assert_error(res, 1, "UnknownInputError")
