"""Part 3: vectors, richer expressions, and --radix."""
import json

import pytest


def ev(run, content, *args):
    return run("eval", "c.circ", *args, files={"c.circ": content})


def check(run, content):
    return run("check", "c.circ", "--json", files={"c.circ": content})


def sets(**kw):
    out = []
    for k, v in kw.items():
        out += ["--set", f"{k}={v}"]
    return out


def outmap(data):
    return {o["name"]: o["value"] for o in data["outputs"]}


def assert_error(res, code, etype, command):
    assert res.code == code, (res.stdout, res.stderr)
    data = json.loads(res.stdout)
    assert data["ok"] is False
    assert data["command"] == command
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype, data
    assert isinstance(data["error"]["message"], str) and data["error"]["message"]
    for k in ("file", "line", "col"):
        assert k in data["error"]
    return data


SLICE_CONCAT = "input a[3:0]\noutput y[3:0]\ny = {a[1:0], a[3:2]}\n"
MUX4 = "input sel\ninput a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(sel, a, b)\n"


# ---------------------------------------------------------------- spec examples

def test_spec_slice_concat(run):
    res = run("eval", "slice_concat.circ", "--set", "a=0b1101",
              files={"slice_concat.circ": SLICE_CONCAT})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b0111\n"


def test_spec_mux_sel0(run):
    res = run("eval", "mux4.circ", *sets(sel=0, a="0b0001", b="0b1110"),
              files={"mux4.circ": MUX4})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b1110\n"


def test_spec_mux_sel1_hex(run):
    res = run("eval", "mux4.circ", *sets(sel=1, a="0b0001", b="0b1110"), "--radix", "hex",
              files={"mux4.circ": MUX4})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0x1\n"


def test_spec_input_width_mismatch(run):
    res = run("eval", "mux4.circ", *sets(sel=1, a="0b1", b="0b0000"), "--json",
              files={"mux4.circ": MUX4})
    data = assert_error(res, 3, "InputWidthMismatchError", "eval")
    msg = data["error"]["message"]
    assert "1" in msg and "4" in msg


def test_input_width_mismatch_plain(run):
    res = ev(run, MUX4, *sets(sel=1, a="0b1", b="0b0000"))
    assert res.code == 3
    assert res.stdout == ""
    assert "InputWidthMismatchError" in res.stderr


# ---------------------------------------------------------------- radix / output format

ID8 = "input a[7:0]\noutput y[7:0]\ny = a\n"


@pytest.mark.parametrize("radix,expected", [
    ("bin", "y=0b00001111\n"),
    ("hex", "y=0x0f\n"),
    ("dec", "y=15\n"),
])
def test_radix_8bit(run, radix, expected):
    res = ev(run, ID8, *sets(a="8'd15"), "--radix", radix)
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == expected


def test_radix_default_is_bin(run):
    res = ev(run, ID8, *sets(a="0x0f"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b00001111\n"


@pytest.mark.parametrize("radix,expected", [
    ("bin", "y=0b111111\n"),
    ("hex", "y=0x3f\n"),
    ("dec", "y=63\n"),
])
def test_radix_6bit(run, radix, expected):
    src = "input a[5:0]\noutput y[5:0]\ny = a\n"
    res = ev(run, src, *sets(a="0b111111"), "--radix", radix)
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == expected


@pytest.mark.parametrize("radix", ["bin", "hex", "dec"])
def test_scalar_output_ignores_radix(run, radix):
    src = "input a\noutput y\ny = NOT(a)\n"
    res = ev(run, src, *sets(a=0), "--radix", radix)
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=1\n"


@pytest.mark.parametrize("radix,vval", [("bin", "0b1010"), ("hex", "0xa"), ("dec", "10")])
def test_json_radix_field_and_signal_shape(run, radix, vval):
    src = "input a[3:0] s\noutput v[3:0] q\nv = a\nq = s\n"
    res = ev(run, src, *sets(a="0b1010", s=1), "--radix", radix, "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert res.json() == {
        "ok": True,
        "command": "eval",
        "mode": "2val",
        "radix": radix,
        "outputs": [
            {"name": "q", "msb": 0, "lsb": 0, "value": "1"},
            {"name": "v", "msb": 3, "lsb": 0, "value": vval},
        ],
    }


def test_json_output_nonzero_lsb(run):
    src = "input a[7:4]\noutput y[11:8]\ny = a\n"
    res = ev(run, src, *sets(a="0b0110"), "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert res.json()["outputs"] == [{"name": "y", "msb": 11, "lsb": 8, "value": "0b0110"}]


def test_invalid_radix_is_usage_error(run):
    res = ev(run, ID8, *sets(a="8'd1"), "--radix", "oct", "--json")
    assert_error(res, 1, "CliUsageError", "eval")


# ---------------------------------------------------------------- check with vectors

def test_check_vector_signals(run):
    src = (
        "input data[7:0] a\n"
        "input hi[15:8]\n"
        "output result[15:0] z\n"
        "wire temp[3:0]\n"
        "temp = data[3:0]\n"
        "result = {hi, data}\n"
        "z = REDUCE_OR(temp)\n"
    )
    res = check(run, src)
    assert res.code == 0, res.stdout
    data = res.json()
    assert data["ok"] is True
    assert data["inputs"] == [
        {"name": "a", "msb": 0, "lsb": 0},
        {"name": "data", "msb": 7, "lsb": 0},
        {"name": "hi", "msb": 15, "lsb": 8},
    ]
    assert data["outputs"] == [
        {"name": "result", "msb": 15, "lsb": 0},
        {"name": "z", "msb": 0, "lsb": 0},
    ]


# ---------------------------------------------------------------- runtime literals

@pytest.mark.parametrize("lit", ["0b00001111", "0x0f", "8'b00001111", "8'b0000_1111",
                                 "8'h0f", "8'd15", "8'd1_5"])
def test_runtime_literal_formats(run, lit):
    res = ev(run, ID8, *sets(a=lit), "--radix", "dec")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=15\n"


@pytest.mark.parametrize("lit,val", [("8'hff", 255), ("8'd200", 200), ("0xff", 255),
                                     ("8'b1000_0001", 129), ("8'hA5", 165)])
def test_runtime_literal_values(run, lit, val):
    res = ev(run, ID8, *sets(a=lit), "--radix", "dec")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == f"y={val}\n"


@pytest.mark.parametrize("lit,w", [("0xf", 4), ("0b1111", 4), ("4'hf", 4), ("16'h000f", 16),
                                   ("0x00f", 12), ("1", 1)])
def test_runtime_literal_width_mismatch(run, lit, w):
    res = ev(run, ID8, *sets(a=lit), "--json")
    data = assert_error(res, 3, "InputWidthMismatchError", "eval")
    msg = data["error"]["message"]
    assert "8" in msg and str(w) in msg


@pytest.mark.parametrize("lit", ["0b", "0x", "0xg1", "8'b2", "8'd256", "abc", "8'q12"])
def test_runtime_literal_bad_format(run, lit):
    res = ev(run, ID8, *sets(a=lit), "--json")
    assert_error(res, 2, "InputValueParseError", "eval")


# ---------------------------------------------------------------- circuit literals

@pytest.mark.parametrize("expr,val", [
    ("8'b00001111", 15),
    ("8'b0000_1111", 15),
    ("8'hff", 255),
    ("8'hF_F", 255),
    ("8'd200", 200),
    ("8'd255", 255),
    ("0x0f", 15),
    ("0b1101_0010", 0b11010010),
    ("{0b1101, 0xa}", 0xDA),
    ("{0b1101, 4'd0}", 0xD0),
    ("{1, 0, 0b111111}", 0b10111111),
])
def test_circ_literals_8bit(run, expr, val):
    src = f"output y[7:0]\ny = {expr}\n"
    res = ev(run, src, "--radix", "dec")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == f"y={val}\n"


def test_unsized_binary_width(run):
    src = "output y[3:0]\ny = 0b1101\n"
    res = ev(run, src, "--radix", "dec")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=13\n"


@pytest.mark.parametrize("expr", ["0b", "0x", "4'd16", "8'd256", "1'd2", "8'hX", "8'bx",
                                  "{a, X}", "4'b10x1"])
def test_circ_literal_parse_errors(run, expr):
    src = f"input a[3:0]\noutput y[7:0]\ny = {expr}\n"
    res = check(run, src)
    data = assert_error(res, 2, "CircParseError", "check")
    assert data["error"]["line"] == 3


# ---------------------------------------------------------------- slicing / indexing / concat

def test_index_each_bit(run):
    src = "input a[3:0]\noutput b0 b1 b2 b3\nb0 = a[0]\nb1 = a[1]\nb2 = a[2]\nb3 = a[3]\n"
    res = ev(run, src, *sets(a="0b1010"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "b0=0\nb1=1\nb2=0\nb3=1\n"


def test_index_with_nonzero_lsb(run):
    src = "input v[7:4]\noutput lo hi m[1:0]\nlo = v[4]\nhi = v[7]\nm = v[6:5]\n"
    res = ev(run, src, *sets(v="0b1001"), "--radix", "bin")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "hi=1\nlo=1\nm=0b00\n"


def test_slice_middle(run):
    src = "input a[7:0]\noutput y[3:0]\ny = a[5:2]\n"
    res = ev(run, src, *sets(a="0b00110100"), "--radix", "bin")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b1101\n"


def test_concat_bits_and_scalars(run):
    src = "input a b c[1:0]\noutput y[3:0]\ny = {a, c, b}\n"
    res = ev(run, src, *sets(a=1, b=0, c="0b01"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b1010\n"


def test_wire_vector_and_nested_concat(run):
    src = (
        "input a[3:0]\n"
        "output y[7:0]\n"
        "wire t[3:0]\n"
        "t = NOT(a)\n"
        "y = {t, {a[0], a[1], a[2], a[3]}}\n"
    )
    res = ev(run, src, *sets(a="0b0011"), "--radix", "bin")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b11001100\n"


def test_index_on_wire(run):
    src = "input a[3:0]\noutput y\nwire t[3:0]\nt = NOT(a)\ny = t[2]\n"
    res = ev(run, src, *sets(a="0b1011"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=1\n"


@pytest.mark.parametrize("expr", ["a[4]", "a[7:0]", "a[4:1]", "s[1]", "v[3]", "v[8]",
                                  "v[3:2]", "AND(a[5], s)"])
def test_index_out_of_bounds(run, expr):
    src = f"input a[3:0] s v[7:4]\noutput y\nwire w\nw = {expr}\ny = 0\n"
    res = check(run, src)
    assert_error(res, 3, "IndexOutOfBoundsError", "check")


def test_index_out_of_bounds_eval(run):
    src = "input a[3:0]\noutput y\ny = a[9]\n"
    res = ev(run, src, *sets(a="0b0000"), "--json")
    assert_error(res, 3, "IndexOutOfBoundsError", "eval")


def test_index_out_of_bounds_plain(run):
    res = run("check", "c.circ", files={"c.circ": "input a[3:0]\noutput y\ny = a[4]\n"})
    assert res.code == 3
    assert "IndexOutOfBoundsError" in res.stderr


# ---------------------------------------------------------------- bitwise on vectors

def test_bitwise_vectors(run):
    src = (
        "input a[3:0] b[3:0] c[3:0]\n"
        "output o_and[3:0] o_or[3:0] o_xor[3:0] o_nand[3:0] o_nor[3:0] o_xnor[3:0] "
        "o_not[3:0] o_buf[3:0] o_and3[3:0]\n"
        "o_and = AND(a, b)\n"
        "o_or = OR(a, b)\n"
        "o_xor = XOR(a, b)\n"
        "o_nand = NAND(a, b)\n"
        "o_nor = NOR(a, b)\n"
        "o_xnor = XNOR(a, b)\n"
        "o_not = NOT(a)\n"
        "o_buf = BUF(a)\n"
        "o_and3 = and(a, b, c)\n"
    )
    a, b, c = 0b1100, 0b1010, 0b0110
    res = ev(run, src, *sets(a="0b1100", b="0b1010", c="0b0110"), "--radix", "dec", "--json")
    assert res.code == 0, res.stdout + res.stderr
    m = 0xF
    assert outmap(res.json()) == {
        "o_and": str(a & b),
        "o_or": str(a | b),
        "o_xor": str(a ^ b),
        "o_nand": str(~(a & b) & m),
        "o_nor": str(~(a | b) & m),
        "o_xnor": str(~(a ^ b) & m),
        "o_not": str(~a & m),
        "o_buf": str(a),
        "o_and3": str(a & b & c),
    }


def test_bitwise_with_vector_literal(run):
    src = "input a[7:0]\noutput y[7:0]\ny = XOR(a, 8'hff)\n"
    res = ev(run, src, *sets(a="0x0f"), "--radix", "hex")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0xf0\n"


@pytest.mark.parametrize("expr", ["AND(a, b)", "OR(b, a)", "XOR(a, a, b)", "NAND(a, b)",
                                  "NOR(a, b)", "XNOR(b, a)"])
def test_bitwise_width_mismatch(run, expr):
    src = f"input a[2:0] b[4:0]\noutput y[2:0]\ny = {expr}\n"
    res = check(run, src)
    data = assert_error(res, 3, "WidthMismatchError", "check")
    msg = data["error"]["message"]
    assert "3" in msg and "5" in msg


def test_width_mismatch_scalar_vs_vector(run):
    src = "input a[3:0] s\noutput y[3:0]\ny = AND(a, s)\n"
    res = check(run, src)
    assert_error(res, 3, "WidthMismatchError", "check")


def test_width_mismatch_eval(run):
    src = "input a[2:0] b[4:0]\noutput y[2:0]\ny = OR(a, b)\n"
    res = ev(run, src, *sets(a="0b000", b="0b00000"), "--json")
    assert_error(res, 3, "WidthMismatchError", "eval")


def test_width_mismatch_plain(run):
    res = run("check", "c.circ",
              files={"c.circ": "input a[2:0] b[4:0]\noutput y[2:0]\ny = OR(a, b)\n"})
    assert res.code == 3
    assert "WidthMismatchError" in res.stderr


# ---------------------------------------------------------------- MUX / ITE

@pytest.mark.parametrize("op", ["MUX", "ITE", "mux", "ite"])
@pytest.mark.parametrize("sel,expected", [(0, "y=0xb\n"), (1, "y=0x4\n")])
def test_mux_ite(run, op, sel, expected):
    src = f"input s a[3:0] b[3:0]\noutput y[3:0]\ny = {op}(s, a, b)\n"
    res = ev(run, src, *sets(s=sel, a="0x4", b="0xb"), "--radix", "hex")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == expected


@pytest.mark.parametrize("s,a,b", [(s, a, b) for s in (0, 1) for a in (0, 1) for b in (0, 1)])
def test_mux_scalar_truth_table(run, s, a, b):
    src = "input s a b\noutput y\ny = MUX(s, a, b)\n"
    res = ev(run, src, *sets(s=s, a=a, b=b))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == f"y={a if s else b}\n"


def test_mux_selector_from_index(run):
    src = "input c[1:0] a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(c[1], a, b)\n"
    res = ev(run, src, *sets(c="0b10", a="0b0001", b="0b0010"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b0001\n"


def test_mux_sel_width_error(run):
    src = "input s[1:0] a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(s, a, b)\n"
    res = check(run, src)
    data = assert_error(res, 3, "WidthMismatchError", "check")
    assert "2" in data["error"]["message"]


def test_mux_data_width_error(run):
    src = "input s a[2:0] b[4:0]\noutput y[2:0]\ny = ITE(s, a, b)\n"
    res = check(run, src)
    data = assert_error(res, 3, "WidthMismatchError", "check")
    msg = data["error"]["message"]
    assert "3" in msg and "5" in msg


@pytest.mark.parametrize("expr", ["MUX(s, a)", "MUX(s, a, a, a)", "ITE(s)"])
def test_mux_arity(run, expr):
    src = f"input s a[3:0]\noutput y[3:0]\ny = {expr}\n"
    assert_error(check(run, src), 3, "ArityError", "check")


# ---------------------------------------------------------------- reductions

@pytest.mark.parametrize("val", ["0b0000", "0b0001", "0b0110", "0b1111", "0b1011"])
def test_reductions(run, val):
    n = int(val, 2)
    src = (
        "input a[3:0]\n"
        "output ra ro rx\n"
        "ra = REDUCE_AND(a)\n"
        "ro = reduce_or(a)\n"
        "rx = Reduce_Xor(a)\n"
    )
    res = ev(run, src, *sets(a=val))
    assert res.code == 0, res.stdout + res.stderr
    ra = int(n == 0xF)
    ro = int(n != 0)
    rx = bin(n).count("1") & 1
    assert res.stdout == f"ra={ra}\nro={ro}\nrx={rx}\n"


@pytest.mark.parametrize("v", [0, 1])
def test_reductions_on_scalar(run, v):
    src = "input a\noutput ra ro rx\nra = REDUCE_AND(a)\nro = REDUCE_OR(a)\nrx = REDUCE_XOR(a)\n"
    res = ev(run, src, *sets(a=v))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == f"ra={v}\nro={v}\nrx={v}\n"


@pytest.mark.parametrize("expr", ["REDUCE_AND(a, a)", "REDUCE_OR()", "REDUCE_XOR(a, b)"])
def test_reduction_arity(run, expr):
    src = f"input a[3:0] b[3:0]\noutput y\ny = {expr}\n"
    assert_error(check(run, src), 3, "ArityError", "check")


# ---------------------------------------------------------------- EQ

@pytest.mark.parametrize("a,b,expected", [("0x5a", "0x5a", 1), ("0x5a", "0x5b", 0),
                                          ("0x00", "0x80", 0), ("0xff", "0xff", 1)])
def test_eq(run, a, b, expected):
    src = "input a[7:0] b[7:0]\noutput y\ny = eq(a, b)\n"
    res = ev(run, src, *sets(a=a, b=b))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == f"y={expected}\n"


def test_eq_with_literal_and_slice(run):
    src = "input a[7:0]\noutput y z\ny = EQ(a[7:4], 4'ha)\nz = EQ(a[3:0], 0b0011)\n"
    res = ev(run, src, *sets(a="0xa3"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=1\nz=1\n"


def test_eq_width_mismatch(run):
    src = "input a[2:0] b[4:0]\noutput y\ny = EQ(a, b)\n"
    data = assert_error(check(run, src), 3, "WidthMismatchError", "check")
    msg = data["error"]["message"]
    assert "3" in msg and "5" in msg


@pytest.mark.parametrize("expr", ["EQ(a)", "EQ(a, a, a)"])
def test_eq_arity(run, expr):
    src = f"input a[3:0]\noutput y\ny = {expr}\n"
    assert_error(check(run, src), 3, "ArityError", "check")


# ---------------------------------------------------------------- composite

def test_composite_circuit(run):
    # 4-bit comparator-and-select: y = (a == b) ? {a[1:0], b[3:2]} : XOR(a, b)
    src = (
        "input a[3:0] b[3:0]\n"
        "output y[3:0] eq any\n"
        "wire e\n"
        "e = EQ(a, b)\n"
        "eq = e\n"
        "y = MUX(e, {a[1:0], b[3:2]}, XOR(a, b))\n"
        "any = REDUCE_OR(y)\n"
    )
    res = ev(run, src, *sets(a="0b1001", b="0b1001"), "--radix", "bin")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "any=1\neq=1\ny=0b0110\n"
    res = ev(run, src, *sets(a="0b1001", b="0b1100"), "--radix", "dec")
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "any=1\neq=0\ny=5\n"
