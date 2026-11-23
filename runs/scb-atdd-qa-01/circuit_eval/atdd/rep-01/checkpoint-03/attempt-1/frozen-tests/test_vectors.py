"""Part 3 acceptance tests: vectors, richer expressions, --radix."""
import itertools

import pytest


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", f"{k}={v}"]
    return args


def ev(run, name, *args):
    r = run("eval", name, *args)
    assert r.code == 0, (r.out, r.err)
    return r.out


def ev_json(run, name, *args, radix="bin"):
    r = run("eval", name, *args, "--json")
    assert r.code == 0, (r.out, r.err)
    data = r.json()
    assert data["ok"] is True
    assert data["command"] == "eval"
    assert data["radix"] == radix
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
    msg = data["error"]["message"]
    assert isinstance(msg, str) and msg
    return data


def check_ok(run, circ, text):
    name = circ(text)
    r = run("check", name, "--json")
    assert r.code == 0, (r.out, r.err)
    data = r.json()
    assert data["ok"] is True
    return data


def check_err(run, circ, text, etype, code):
    name = circ(text)
    return err(run, ["check", name], etype, code)


# ---------------- spec examples ----------------

SLICE_CONCAT = "input a[3:0]\noutput y[3:0]\ny = {a[1:0], a[3:2]}\n"
MUX4 = "input sel\ninput a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(sel, a, b)\n"


def test_spec_slice_concat(run, circ):
    name = circ(SLICE_CONCAT, "slice_concat.circ")
    assert ev(run, name, "--set", "a=0b1101") == "y=0b0111\n"


def test_spec_mux_sel0(run, circ):
    name = circ(MUX4, "mux4.circ")
    out = ev(run, name, *sets(sel=0, a="0b0001", b="0b1110"))
    assert out == "y=0b1110\n"


def test_spec_mux_sel1_hex(run, circ):
    name = circ(MUX4, "mux4.circ")
    out = ev(run, name, *sets(sel=1, a="0b0001", b="0b1110"), "--radix", "hex")
    assert out == "y=0x1\n"


def test_spec_input_width_mismatch(run, circ):
    name = circ(MUX4, "mux4.circ")
    data = err(run, ["eval", name, *sets(sel=1, a="0b1", b="0b0000")],
               "InputWidthMismatchError", 3)
    msg = data["error"]["message"]
    assert "1" in msg and "4" in msg


def test_spec_input_width_mismatch_text_mode(run, circ):
    name = circ(MUX4, "mux4.circ")
    r = run("eval", name, *sets(sel=1, a="0b1", b="0b0000"))
    assert r.code == 3
    assert "InputWidthMismatchError" in r.err
    assert r.out == ""


# ---------------- radix formatting ----------------

PASS8 = "input a[7:0]\noutput y[7:0]\ny = a\n"


@pytest.mark.parametrize("radix,expected", [
    ("bin", "y=0b00001111\n"),
    ("hex", "y=0x0f\n"),
    ("dec", "y=15\n"),
])
def test_radix_8bit_15(run, circ, radix, expected):
    name = circ(PASS8)
    assert ev(run, name, "--set", "a=8'd15", "--radix", radix) == expected


def test_radix_default_is_bin(run, circ):
    name = circ(PASS8)
    assert ev(run, name, "--set", "a=0x0f") == "y=0b00001111\n"


@pytest.mark.parametrize("radix,expected", [
    ("bin", "y=0b111111\n"),
    ("hex", "y=0x3f\n"),
    ("dec", "y=63\n"),
])
def test_radix_6bit_63(run, circ, radix, expected):
    name = circ("input a[5:0]\noutput y[5:0]\ny = a\n")
    assert ev(run, name, "--set", "a=0b111111", "--radix", radix) == expected


def test_hex_lowercase_and_zero_padded(run, circ):
    name = circ("input a[11:0]\noutput y[11:0]\ny = a\n")
    assert ev(run, name, "--set", "a=12'hAB", "--radix", "hex") == "y=0x0ab\n"


def test_dec_zero(run, circ):
    name = circ(PASS8)
    assert ev(run, name, "--set", "a=8'd0", "--radix", "dec") == "y=0\n"


@pytest.mark.parametrize("radix", ["bin", "hex", "dec"])
def test_scalar_output_ignores_radix(run, circ, radix):
    name = circ("input a\noutput y z\ny = a\nz = NOT(a)\n")
    assert ev(run, name, "--set", "a=1", "--radix", radix) == "y=1\nz=0\n"


@pytest.mark.parametrize("radix", ["bin", "hex", "dec"])
def test_json_radix_field(run, circ, radix):
    name = circ("input a\noutput y\ny = a\n")
    data = ev_json(run, name, "--set", "a=1", "--radix", radix, radix=radix)
    assert data["outputs"] == [{"name": "y", "msb": 0, "lsb": 0, "value": "1"}]


def test_json_vector_output(run, circ):
    name = circ(PASS8)
    data = ev_json(run, name, "--set", "a=8'hff", "--radix", "hex", radix="hex")
    assert data["outputs"] == [{"name": "y", "msb": 7, "lsb": 0, "value": "0xff"}]


def test_json_vector_output_bin(run, circ):
    name = circ(PASS8)
    data = ev_json(run, name, "--set", "a=8'd5")
    assert data["outputs"] == [{"name": "y", "msb": 7, "lsb": 0, "value": "0b00000101"}]


def test_invalid_radix(run, circ):
    name = circ(PASS8)
    r = run("eval", name, "--set", "a=8'd5", "--radix", "oct", "--json")
    assert r.code == 1, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["error"]["type"] == "CliUsageError"


# ---------------- runtime input literals ----------------

@pytest.mark.parametrize("lit", [
    "0b11001000", "0xc8", "8'b11001000", "8'b1100_1000", "8'hc8", "8'hC8", "8'd200",
])
def test_runtime_literal_formats(run, circ, lit):
    name = circ(PASS8)
    assert ev(run, name, "--set", f"a={lit}", "--radix", "dec") == "y=200\n"


@pytest.mark.parametrize("lit,width", [
    ("0b1111", 4), ("0xff", 8), ("0x0ff", 12), ("4'd15", 4), ("16'h00ff", 16), ("1", 1),
])
def test_runtime_width_mismatch(run, circ, lit, width):
    name = circ(PASS8)
    data = err(run, ["eval", name, "--set", f"a={lit}"], "InputWidthMismatchError", 3)
    msg = data["error"]["message"]
    assert "8" in msg and str(width) in msg


def test_runtime_hex_width_is_four_per_digit(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\ny = a\n")
    assert ev(run, name, "--set", "a=0xa") == "y=0b1010\n"
    err(run, ["eval", name, "--set", "a=0x0a"], "InputWidthMismatchError", 3)


def test_runtime_vector_input_nonzero_lsb(run, circ):
    name = circ("input v[7:4]\noutput y[3:0]\ny = v\n")
    assert ev(run, name, "--set", "v=0b1001") == "y=0b1001\n"


# ---------------- slicing / indexing / concatenation ----------------

def test_bit_index_each_bit(run, circ):
    name = circ("input a[3:0]\noutput b0 b1 b2 b3\n"
                "b0 = a[0]\nb1 = a[1]\nb2 = a[2]\nb3 = a[3]\n")
    assert ev(run, name, "--set", "a=0b1010") == "b0=0\nb1=1\nb2=0\nb3=1\n"


def test_slice_middle(run, circ):
    name = circ("input a[7:0]\noutput y[3:0]\ny = a[5:2]\n")
    assert ev(run, name, "--set", "a=0b10110100") == "y=0b1101\n"


def test_index_on_nonzero_lsb_vector(run, circ):
    name = circ("input v[7:4]\noutput lo hi\noutput s[1:0]\n"
                "lo = v[4]\nhi = v[7]\ns = v[6:5]\n")
    assert ev(run, name, "--set", "v=0b1001") == "hi=1\nlo=1\ns=0b00\n"


def test_scalar_index_zero(run, circ):
    name = circ("input a\noutput y\ny = a[0]\n")
    assert ev(run, name, "--set", "a=1") == "y=1\n"


def test_concat_scalars_and_literals(run, circ):
    name = circ("input a b\noutput y[5:0]\ny = {a, 2'b10, b, 0b01}\n")
    assert ev(run, name, *sets(a=1, b=0)) == "y=0b110001\n"


def test_concat_widening(run, circ):
    name = circ("input a[3:0]\noutput y[7:0]\ny = {4'h0, a}\n")
    assert ev(run, name, "--set", "a=0b1111", "--radix", "hex") == "y=0x0f\n"


def test_nested_concat_and_ops(run, circ):
    name = circ("input a[1:0] b[1:0]\noutput y[3:0]\n"
                "y = {NOT(a), {b[0], b[1]}}\n")
    assert ev(run, name, *sets(a="0b01", b="0b10")) == "y=0b1001\n"


def test_wire_vector(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\nwire t[3:0]\nt = NOT(a)\ny = {t[0], t[3:1]}\n")
    assert ev(run, name, "--set", "a=0b0011") == "y=0b0110\n"


@pytest.mark.parametrize("expr", ["a[4]", "a[7:2]", "a[4:4]", "a[5:4]"])
def test_index_out_of_bounds(run, circ, expr):
    data = check_err(run, circ, f"input a[3:0]\noutput y\nwire t\nt = BUF(a[0])\ny = REDUCE_OR({expr})\n",
                     "IndexOutOfBoundsError", 3)
    assert data["command"] == "check"


def test_index_below_lsb_out_of_bounds(run, circ):
    check_err(run, circ, "input v[7:4]\noutput y\ny = v[3]\n", "IndexOutOfBoundsError", 3)


def test_scalar_index_one_out_of_bounds(run, circ):
    check_err(run, circ, "input a\noutput y\ny = a[1]\n", "IndexOutOfBoundsError", 3)


def test_index_out_of_bounds_in_eval(run, circ):
    name = circ("input a[3:0]\noutput y\ny = a[9]\n")
    err(run, ["eval", name, "--set", "a=0b0000"], "IndexOutOfBoundsError", 3)


# ---------------- bitwise operators on vectors ----------------

def _bitop(op, vals, width):
    mask = (1 << width) - 1
    if op in ("AND", "NAND"):
        r = mask
        for v in vals:
            r &= v
    elif op in ("OR", "NOR"):
        r = 0
        for v in vals:
            r |= v
    else:
        r = 0
        for v in vals:
            r ^= v
    if op in ("NAND", "NOR", "XNOR"):
        r = ~r & mask
    return r


@pytest.mark.parametrize("op", ["AND", "OR", "XOR", "NAND", "NOR", "XNOR"])
def test_bitwise_vector_ops(run, circ, op):
    name = circ(f"input a[3:0] b[3:0]\noutput y[3:0]\ny = {op}(a, b)\n")
    a, b = 0b1100, 0b1010
    out = ev(run, name, *sets(a="0b1100", b="0b1010"), "--radix", "dec")
    assert out == f"y={_bitop(op, [a, b], 4)}\n"


@pytest.mark.parametrize("op", ["AND", "OR", "XOR"])
def test_bitwise_vector_ternary(run, circ, op):
    name = circ(f"input a[3:0] b[3:0] c[3:0]\noutput y[3:0]\ny = {op}(a, b, c)\n")
    out = ev(run, name, *sets(a="0b1100", b="0b1010", c="0b0110"), "--radix", "dec")
    assert out == f"y={_bitop(op, [0b1100, 0b1010, 0b0110], 4)}\n"


def test_not_buf_vector(run, circ):
    name = circ("input a[7:0]\noutput n[7:0] b[7:0]\nn = NOT(a)\nb = BUF(a)\n")
    out = ev(run, name, "--set", "a=0x3c", "--radix", "hex")
    assert out == "b=0x3c\nn=0xc3\n"


def test_bitwise_with_vector_literal(run, circ):
    name = circ("input a[7:0]\noutput y[7:0]\ny = AND(a, 8'b0000_1111)\n")
    assert ev(run, name, "--set", "a=0xff", "--radix", "hex") == "y=0x0f\n"


@pytest.mark.parametrize("op", ["AND", "OR", "XOR", "NAND", "NOR", "XNOR"])
def test_bitwise_width_mismatch(run, circ, op):
    data = check_err(run, circ, f"input a[3:0] b[1:0]\noutput y[3:0]\ny = {op}(a, b)\n",
                     "WidthMismatchError", 3)
    msg = data["error"]["message"]
    assert "4" in msg and "2" in msg


def test_bitwise_width_mismatch_scalar_vs_vector(run, circ):
    data = check_err(run, circ, "input a[7:0] b\noutput y[7:0]\ny = OR(a, b)\n",
                     "WidthMismatchError", 3)
    msg = data["error"]["message"]
    assert "8" in msg and "1" in msg


def test_width_mismatch_in_eval(run, circ):
    name = circ("input a[3:0] b[2:0]\noutput y[3:0]\ny = AND(a, b)\n")
    err(run, ["eval", name, *sets(a="0b0000", b="0b000")], "WidthMismatchError", 3)


def test_assignment_width_mismatch(run, circ):
    data = check_err(run, circ, "input a[3:0]\noutput y[7:0]\ny = a\n", "WidthMismatchError", 3)
    msg = data["error"]["message"]
    assert "4" in msg and "8" in msg


def test_assignment_literal_width_mismatch(run, circ):
    check_err(run, circ, "output y[3:0]\ny = 0b101\n", "WidthMismatchError", 3)


# ---------------- MUX / ITE ----------------

@pytest.mark.parametrize("op", ["MUX", "ITE", "mux", "Ite"])
@pytest.mark.parametrize("sel,expected", [(1, "0b0001"), (0, "0b1110")])
def test_mux_ite(run, circ, op, sel, expected):
    name = circ(f"input s\ninput a[3:0] b[3:0]\noutput y[3:0]\ny = {op}(s, a, b)\n")
    assert ev(run, name, *sets(s=sel, a="0b0001", b="0b1110")) == f"y={expected}\n"


@pytest.mark.parametrize("s,a,b", list(itertools.product([0, 1], repeat=3)))
def test_mux_scalar(run, circ, s, a, b):
    name = circ("input s a b\noutput y\ny = MUX(s, a, b)\n")
    assert ev(run, name, *sets(s=s, a=a, b=b)) == f"y={a if s else b}\n"


def test_mux_selector_from_index(run, circ):
    name = circ("input c[1:0] a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(c[1], a, b)\n")
    assert ev(run, name, *sets(c="0b10", a="0xa", b="0x5"), "--radix", "hex") == "y=0xa\n"


def test_mux_wide_selector(run, circ):
    data = check_err(run, circ, "input s[1:0] a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(s, a, b)\n",
                     "WidthMismatchError", 3)
    assert "2" in data["error"]["message"]


def test_mux_branch_width_mismatch(run, circ):
    data = check_err(run, circ, "input s a[3:0] b[2:0]\noutput y[3:0]\ny = MUX(s, a, b)\n",
                     "WidthMismatchError", 3)
    msg = data["error"]["message"]
    assert "4" in msg and "3" in msg


@pytest.mark.parametrize("expr", ["MUX(s, a)", "MUX(s, a, b, a)", "ITE(s)"])
def test_mux_arity(run, circ, expr):
    check_err(run, circ, f"input s a b\noutput y\ny = {expr}\n", "ArityError", 3)


# ---------------- reductions ----------------

@pytest.mark.parametrize("val", ["0b0000", "0b1111", "0b1011", "0b0001", "0b0110"])
def test_reductions(run, circ, val):
    name = circ("input a[3:0]\noutput ra ro rx\n"
                "ra = REDUCE_AND(a)\nro = REDUCE_OR(a)\nrx = REDUCE_XOR(a)\n")
    v = int(val, 2)
    exp_and = int(v == 0b1111)
    exp_or = int(v != 0)
    exp_xor = bin(v).count("1") % 2
    out = ev(run, name, "--set", f"a={val}", "--radix", "hex")
    assert out == f"ra={exp_and}\nro={exp_or}\nrx={exp_xor}\n"


@pytest.mark.parametrize("a", [0, 1])
def test_reduction_on_scalar(run, circ, a):
    name = circ("input a\noutput x y z\nx = reduce_and(a)\ny = Reduce_Or(a)\nz = REDUCE_XOR(a)\n")
    assert ev(run, name, "--set", f"a={a}") == f"x={a}\ny={a}\nz={a}\n"


def test_reduction_result_width_one(run, circ):
    check_err(run, circ, "input a[3:0]\noutput y[3:0]\ny = REDUCE_OR(a)\n",
              "WidthMismatchError", 3)


@pytest.mark.parametrize("expr", ["REDUCE_AND(a, a)", "REDUCE_OR()", "REDUCE_XOR(a, a)"])
def test_reduction_arity(run, circ, expr):
    check_err(run, circ, f"input a[3:0]\noutput y\ny = {expr}\n", "ArityError", 3)


# ---------------- EQ ----------------

@pytest.mark.parametrize("a,b,expected", [
    ("0b1010", "0b1010", 1), ("0b1010", "0b1011", 0), ("0b0000", "0b1000", 0),
])
def test_eq(run, circ, a, b, expected):
    name = circ("input a[3:0] b[3:0]\noutput y\ny = EQ(a, b)\n")
    assert ev(run, name, *sets(a=a, b=b)) == f"y={expected}\n"


def test_eq_with_literal_case_insensitive(run, circ):
    name = circ("input a[7:0]\noutput y\ny = eq(a, 8'd42)\n")
    assert ev(run, name, "--set", "a=8'd42") == "y=1\n"
    assert ev(run, name, "--set", "a=8'd43") == "y=0\n"


def test_eq_width_mismatch(run, circ):
    data = check_err(run, circ, "input a[3:0] b[4:0]\noutput y\ny = EQ(a, b)\n",
                     "WidthMismatchError", 3)
    msg = data["error"]["message"]
    assert "4" in msg and "5" in msg


@pytest.mark.parametrize("expr", ["EQ(a)", "EQ(a, a, a)"])
def test_eq_arity(run, circ, expr):
    check_err(run, circ, f"input a[3:0]\noutput y\ny = {expr}\n", "ArityError", 3)


# ---------------- circuit-file literals ----------------

@pytest.mark.parametrize("lit", [
    "0b11001000", "0xc8", "0xC8", "8'b11001000", "8'b1100_1000", "8'hc8", "8'd200", "8'd2_00",
    "0b1100_1000",
])
def test_circuit_literal_formats(run, circ, lit):
    name = circ(f"output y[7:0]\ny = {lit}\n")
    assert ev(run, name, "--radix", "dec") == "y=200\n"


def test_unsized_hex_literal_width(run, circ):
    # 0x0f is 8 bits wide
    name = circ("output y[7:0]\ny = 0x0f\n")
    assert ev(run, name, "--radix", "hex") == "y=0x0f\n"
    check_err(run, circ, "output y[3:0]\ny = 0x0f\n", "WidthMismatchError", 3)


def test_unsized_binary_literal_width(run, circ):
    name = circ("output y[3:0]\ny = 0b1101\n")
    assert ev(run, name, "--radix", "dec") == "y=13\n"


def test_sized_literal_leading_zero_value(run, circ):
    name = circ("output y[15:0]\ny = 16'd5\n")
    assert ev(run, name, "--radix", "hex") == "y=0x0005\n"


@pytest.mark.parametrize("lit", [
    "8'd256", "4'd16", "1'd2", "0b", "0x", "4'bxx01", "4'bX", "8'hxf", "0bx1",
])
def test_bad_circuit_literal(run, circ, lit):
    data = check_err(run, circ, f"output y[7:0]\ny = {lit}\n", "CircParseError", 2)
    assert data["error"]["line"] == 2


def test_sized_decimal_max_value_ok(run, circ):
    name = circ("output y[7:0]\ny = 8'd255\n")
    assert ev(run, name, "--radix", "hex") == "y=0xff\n"


# ---------------- check output with vectors ----------------

def test_check_json_vector_signals(run, circ):
    data = check_ok(run, circ,
                    "input sel\ninput data[7:0] b[11:4]\noutput result[15:0] f\n"
                    "wire t[3:0]\nt = data[3:0]\n"
                    "result = {data, MUX(sel, data, b)}\nf = REDUCE_XOR(t)\n")
    assert data["inputs"] == [
        {"name": "b", "msb": 11, "lsb": 4},
        {"name": "data", "msb": 7, "lsb": 0},
        {"name": "sel", "msb": 0, "lsb": 0},
    ]
    assert data["outputs"] == [
        {"name": "f", "msb": 0, "lsb": 0},
        {"name": "result", "msb": 15, "lsb": 0},
    ]


def test_check_vector_text_mode_exit_zero(run, circ):
    name = circ(SLICE_CONCAT)
    r = run("check", name)
    assert r.code == 0, (r.out, r.err)


def test_width_mismatch_text_mode(run, circ):
    name = circ("input a[3:0] b[1:0]\noutput y[3:0]\ny = AND(a, b)\n")
    r = run("check", name)
    assert r.code == 3
    assert "WidthMismatchError" in r.err


def test_one_bit_vector_declaration(run, circ):
    name = circ("input a[0:0]\noutput y\ny = NOT(a)\n")
    assert ev(run, name, "--set", "a=1") == "y=0\n"


def test_scalar_declared_with_offset(run, circ):
    data = check_ok(run, circ, "input a[5:5]\noutput y\ny = a[5]\n")
    assert data["inputs"] == [{"name": "a", "msb": 5, "lsb": 5}]
