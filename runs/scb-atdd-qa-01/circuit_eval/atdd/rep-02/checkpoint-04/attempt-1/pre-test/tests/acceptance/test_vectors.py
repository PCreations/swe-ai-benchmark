"""Part 3 acceptance tests: vectors, richer expressions, literals, --radix."""
import json

import pytest


SLICE_CONCAT = "input a[3:0]\noutput y[3:0]\ny = {a[1:0], a[3:2]}\n"

MUX4 = "input sel\ninput a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(sel, a, b)\n"


def ev(run, content, *args):
    return run("eval", "c.circ", *args, files={"c.circ": content})


def chk(run, content, *args):
    return run("check", "c.circ", "--json", *args, files={"c.circ": content})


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
    assert data["error"]["type"] == etype
    assert isinstance(data["error"]["message"], str) and data["error"]["message"]
    for k in ("file", "line", "col"):
        assert k in data["error"]
    return data


def one_out(run, src, *args):
    """Evaluate and return the single output's text value."""
    res = ev(run, src, *args)
    assert res.code == 0, (res.stdout, res.stderr)
    line = res.stdout.strip()
    assert "=" in line and "\n" not in line, res.stdout
    return line.split("=", 1)[1]


# ================================================================ spec examples

def test_spec_slice_concat(run):
    res = run("eval", "slice_concat.circ", "--set", "a=0b1101",
              files={"slice_concat.circ": SLICE_CONCAT})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b0111\n"


def test_spec_mux_sel0(run):
    res = run("eval", "mux4.circ", "--set", "sel=0", "--set", "a=0b0001",
              "--set", "b=0b1110", files={"mux4.circ": MUX4})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b1110\n"


def test_spec_mux_sel1_hex(run):
    res = run("eval", "mux4.circ", "--set", "sel=1", "--set", "a=0b0001",
              "--set", "b=0b1110", "--radix", "hex", files={"mux4.circ": MUX4})
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0x1\n"


def test_spec_input_width_mismatch(run):
    res = run("eval", "mux4.circ", "--set", "sel=1", "--set", "a=0b1",
              "--set", "b=0b0000", "--json", files={"mux4.circ": MUX4})
    data = assert_error(res, 3, "InputWidthMismatchError", "eval")
    msg = data["error"]["message"]
    assert "1" in msg and "4" in msg


def test_spec_input_width_mismatch_plain(run):
    res = run("eval", "mux4.circ", "--set", "sel=1", "--set", "a=0b1",
              "--set", "b=0b0000", files={"mux4.circ": MUX4})
    assert res.code == 3
    assert res.stdout == ""
    assert "InputWidthMismatchError" in res.stderr


# ================================================================ check with vectors

def test_check_vector_json_signals(run):
    src = ("input a data[7:0] hi[7:4]\n"
           "output result[15:0] s\n"
           "wire temp[3:0]\n"
           "temp = data[3:0]\n"
           "result = {data, hi, temp}\n"
           "s = a\n")
    res = chk(run, src)
    assert res.code == 0, res.stdout + res.stderr
    data = res.json()
    assert data["ok"] is True
    assert data["inputs"] == [
        {"name": "a", "msb": 0, "lsb": 0},
        {"name": "data", "msb": 7, "lsb": 0},
        {"name": "hi", "msb": 7, "lsb": 4},
    ]
    assert data["outputs"] == [
        {"name": "result", "msb": 15, "lsb": 0},
        {"name": "s", "msb": 0, "lsb": 0},
    ]


def test_check_all_new_operators_ok(run):
    src = ("input s a[3:0] b[3:0]\n"
           "output m[3:0] i[3:0] ra ro rx e n[3:0] x[3:0]\n"
           "m = MUX(s, a, b)\n"
           "i = ite(s, a, b)\n"
           "ra = REDUCE_AND(a)\n"
           "ro = reduce_or(a)\n"
           "rx = Reduce_Xor(a)\n"
           "e = EQ(a, b)\n"
           "n = NOT(a)\n"
           "x = XNOR(a, b, a)\n")
    res = chk(run, src)
    assert res.code == 0, res.stdout + res.stderr


# ================================================================ eval: bitwise on vectors

@pytest.mark.parametrize("op,fn", [
    ("AND", lambda a, b: a & b),
    ("OR", lambda a, b: a | b),
    ("XOR", lambda a, b: a ^ b),
    ("NAND", lambda a, b: ~(a & b) & 0xF),
    ("NOR", lambda a, b: ~(a | b) & 0xF),
    ("XNOR", lambda a, b: ~(a ^ b) & 0xF),
])
def test_bitwise_vector_ops(run, op, fn):
    src = f"input a[3:0] b[3:0]\noutput y[3:0]\ny = {op}(a, b)\n"
    for av, bv in [(0b1100, 0b1010), (0b0000, 0b1111), (0b0110, 0b0011)]:
        val = one_out(run, src, *sets(a=f"0b{av:04b}", b=f"0b{bv:04b}"))
        assert val == f"0b{fn(av, bv):04b}", (op, av, bv)


def test_not_buf_vectors(run):
    src = "input a[5:0]\noutput n[5:0] b[5:0]\nn = NOT(a)\nb = BUF(a)\n"
    res = ev(run, src, *sets(a="0b101100"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "b=0b101100\nn=0b010011\n"


def test_variadic_vector_and(run):
    src = "input a[3:0] b[3:0] c[3:0]\noutput y[3:0]\ny = AND(a, b, c)\n"
    assert one_out(run, src, *sets(a="0b1111", b="0b0111", c="0b1101")) == "0b0101"


# ================================================================ eval: index/slice/concat

def test_bit_index(run):
    src = "input a[3:0]\noutput b0 b1 b3\nb0 = a[0]\nb1 = a[1]\nb3 = a[3]\n"
    res = ev(run, src, *sets(a="0b1001"))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "b0=1\nb1=0\nb3=1\n"


def test_index_with_nonzero_lsb(run):
    src = "input v[7:4]\noutput lo hi s[1:0]\nlo = v[4]\nhi = v[7]\ns = v[6:5]\n"
    res = ev(run, src, *sets(v="0b1010"))
    assert res.code == 0, res.stdout + res.stderr
    # v[7]=1 v[6]=0 v[5]=1 v[4]=0
    assert res.stdout == "hi=1\nlo=0\ns=0b01\n"


def test_index_on_scalar_is_bit_zero(run):
    src = "input a\noutput y\ny = a[0]\n"
    assert one_out(run, src, *sets(a=1)) == "1"


def test_concat_scalars_and_literals(run):
    src = "input a b\noutput y[3:0]\ny = {a, 0, b, 1}\n"
    assert one_out(run, src, *sets(a=1, b=0)) == "0b1001"


def test_concat_first_is_msb_and_nested(run):
    src = "input a[1:0] b[2:0]\noutput y[6:0]\ny = {b, {a, a[1]}, NOT(a[0])}\n"
    # b=101, a=10 -> {101, 10, 1, NOT 0 = 1} = 1011011
    assert one_out(run, src, *sets(a="0b10", b="0b101")) == "0b1011011"


def test_slice_full_and_single(run):
    src = "input a[3:0]\noutput f[3:0] s[0:0]\nf = a[3:0]\ns = a[2:2]\n"
    res = ev(run, src, *sets(a="0b0100"), "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert outmap(res.json()) == {"f": "0b0100", "s": "1"}


def test_wire_vector_chain(run):
    src = ("input a[7:0]\noutput y[7:0]\nwire lo[3:0] hi[3:0]\n"
           "lo = a[3:0]\nhi = a[7:4]\ny = {lo, hi}\n")
    assert one_out(run, src, *sets(a="0xa5"), "--radix", "hex") == "0x5a"


# ================================================================ MUX / ITE

@pytest.mark.parametrize("op", ["MUX", "ITE", "mux", "Ite"])
def test_mux_ite_selects(run, op):
    src = f"input s a[3:0] b[3:0]\noutput y[3:0]\ny = {op}(s, a, b)\n"
    assert one_out(run, src, *sets(s=1, a="0b0011", b="0b1100")) == "0b0011"
    assert one_out(run, src, *sets(s=0, a="0b0011", b="0b1100")) == "0b1100"


def test_mux_scalar(run):
    src = "input s a b\noutput y\ny = MUX(s, a, b)\n"
    assert one_out(run, src, *sets(s=1, a=1, b=0)) == "1"
    assert one_out(run, src, *sets(s=0, a=1, b=0)) == "0"


def test_mux_with_index_selector(run):
    src = "input c[1:0] a[1:0] b[1:0]\noutput y[1:0]\ny = MUX(c[1], a, b)\n"
    assert one_out(run, src, *sets(c="0b10", a="0b01", b="0b10")) == "0b01"
    assert one_out(run, src, *sets(c="0b01", a="0b01", b="0b10")) == "0b10"


# ================================================================ reductions / EQ

@pytest.mark.parametrize("v,ra,ro,rx", [
    ("0b0000", 0, 0, 0),
    ("0b1111", 1, 1, 0),
    ("0b0100", 0, 1, 1),
    ("0b0111", 0, 1, 1),
    ("0b1011", 0, 1, 1),
    ("0b1001", 0, 1, 0),
])
def test_reductions(run, v, ra, ro, rx):
    src = ("input a[3:0]\noutput ra ro rx\n"
           "ra = REDUCE_AND(a)\nro = REDUCE_OR(a)\nrx = REDUCE_XOR(a)\n")
    res = ev(run, src, *sets(a=v))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == f"ra={ra}\nro={ro}\nrx={rx}\n"


def test_reduction_on_scalar(run):
    src = "input a\noutput y z\ny = REDUCE_XOR(a)\nz = REDUCE_AND(a)\n"
    res = ev(run, src, *sets(a=1))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=1\nz=1\n"


def test_eq(run):
    src = "input a[3:0] b[3:0]\noutput e\ne = EQ(a, b)\n"
    assert one_out(run, src, *sets(a="0b1010", b="0b1010")) == "1"
    assert one_out(run, src, *sets(a="0b1010", b="0b1011")) == "0"
    assert one_out(run, src, *sets(a="0b0000", b="0b1000")) == "0"


def test_eq_with_literal(run):
    src = "input a[7:0]\noutput e\ne = eq(a, 8'd42)\n"
    assert one_out(run, src, *sets(a="8'd42")) == "1"
    assert one_out(run, src, *sets(a="8'd43")) == "0"


# ================================================================ literals in .circ

@pytest.mark.parametrize("lit,width,value", [
    ("0b1101", 4, 13),
    ("0x0f", 8, 15),
    ("0xF", 4, 15),
    ("0b0", 1, 0),
    ("8'b00001111", 8, 15),
    ("8'b0000_1111", 8, 15),
    ("8'hff", 8, 255),
    ("8'hFF", 8, 255),
    ("8'd200", 8, 200),
    ("8'd0", 8, 0),
    ("8'd255", 8, 255),
    ("12'h0_a_b", 12, 0xAB),
    ("0b1_0_1", 3, 5),
    ("16'd1_000", 16, 1000),
])
def test_circ_literals(run, lit, width, value):
    src = f"output y[{width - 1}:0]\ny = {lit}\n"
    res = ev(run, src, "--radix", "dec")
    if width == 1:
        assert res.code == 0, res.stdout + res.stderr
        assert res.stdout == f"y={value}\n"
        return
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == f"y={value}\n"
    # also check binary rendering of the full width
    res = ev(run, src)
    assert res.stdout == f"y=0b{value:0{width}b}\n"


def test_literal_width_used_in_bitwise(run):
    src = "input a[3:0]\noutput y[3:0]\ny = AND(a, 0b0110)\n"
    assert one_out(run, src, *sets(a="0b1111")) == "0b0110"


@pytest.mark.parametrize("lit", [
    "0b", "0x", "8'd256", "4'd16", "1'd2", "0b102", "0xg1", "8'hzz", "8'b012",
    "0bX", "4'bX", "8'hX",
])
def test_bad_circ_literals(run, lit):
    res = chk(run, f"output y[7:0]\ny = {lit}\n")
    data = assert_error(res, 2, "CircParseError", "check")
    assert data["error"]["line"] == 2


# ================================================================ declaration errors

@pytest.mark.parametrize("decl", ["v[0:3]", "v[3:]", "v[:0]", "v[a:0]", "v[3:0", "v[-1:0]"])
def test_bad_vector_declarations(run, decl):
    res = chk(run, f"input {decl}\noutput y\ny = 1\n")
    data = assert_error(res, 2, "CircParseError", "check")
    assert data["error"]["line"] == 1


# ================================================================ width errors

@pytest.mark.parametrize("expr,w1,w2", [
    ("AND(a, b)", 4, 3),
    ("OR(b, a)", 3, 4),
    ("XOR(a, a, b)", 4, 3),
    ("NAND(a, c)", 4, 1),
    ("NOR(a, 0b11)", 4, 2),
    ("XNOR(a, 8'hff)", 4, 8),
])
def test_bitwise_width_mismatch(run, expr, w1, w2):
    src = f"input a[3:0] b[2:0] c\noutput y[3:0]\ny = {expr}\n"
    data = assert_error(chk(run, src), 3, "WidthMismatchError", "check")
    msg = data["error"]["message"]
    assert str(w1) in msg and str(w2) in msg


def test_mux_selector_must_be_width_1(run):
    src = "input s[1:0] a[3:0] b[3:0]\noutput y[3:0]\ny = MUX(s, a, b)\n"
    data = assert_error(chk(run, src), 3, "WidthMismatchError", "check")
    assert "2" in data["error"]["message"]


def test_mux_branch_widths_must_match(run):
    src = "input s a[3:0] b[2:0]\noutput y[3:0]\ny = ITE(s, a, b)\n"
    data = assert_error(chk(run, src), 3, "WidthMismatchError", "check")
    msg = data["error"]["message"]
    assert "4" in msg and "3" in msg


def test_eq_width_mismatch(run):
    src = "input a[3:0] b[4:0]\noutput e\ne = EQ(a, b)\n"
    data = assert_error(chk(run, src), 3, "WidthMismatchError", "check")
    msg = data["error"]["message"]
    assert "4" in msg and "5" in msg


def test_assignment_width_mismatch(run):
    src = "input a[3:0]\noutput y[4:0]\ny = a\n"
    data = assert_error(chk(run, src), 3, "WidthMismatchError", "check")
    msg = data["error"]["message"]
    assert "4" in msg and "5" in msg


def test_scalar_output_assigned_vector(run):
    src = "input a[1:0]\noutput y\ny = NOT(a)\n"
    assert_error(chk(run, src), 3, "WidthMismatchError", "check")


def test_width_mismatch_in_eval(run):
    src = "input a[3:0] b[2:0]\noutput y[3:0]\ny = AND(a, b)\n"
    res = ev(run, src, *sets(a="0b0000", b="0b000"), "--json")
    assert_error(res, 3, "WidthMismatchError", "eval")


def test_width_mismatch_plain_exit(run):
    res = run("check", "c.circ",
              files={"c.circ": "input a[3:0] b[2:0]\noutput y[3:0]\ny = AND(a, b)\n"})
    assert res.code == 3


@pytest.mark.parametrize("expr", ["MUX(s, a)", "ITE(s, a, a, a)", "REDUCE_OR(a, a)",
                                  "REDUCE_AND()", "EQ(a)", "EQ(a, a, a)"])
def test_new_operator_arity(run, expr):
    src = f"input s a[3:0]\noutput y\ny = {expr}\n"
    res = chk(run, src)
    assert res.code in (2, 3), res.stdout
    data = res.json()
    assert data["ok"] is False
    assert data["error"]["type"] in ("ArityError", "CircParseError")


# ================================================================ index bounds

@pytest.mark.parametrize("expr", ["a[4]", "a[7:0]", "a[4:4]", "v[3]", "v[8]", "v[5:3]", "c[1]"])
def test_index_out_of_bounds(run, expr):
    src = f"input a[3:0] v[7:4] c\noutput y\nwire w\nw = {expr}\ny = 1\n"
    res = chk(run, src)
    assert_error(res, 3, "IndexOutOfBoundsError", "check")


def test_index_out_of_bounds_eval(run):
    src = "input a[3:0]\noutput y\ny = a[9]\n"
    res = ev(run, src, *sets(a="0b0000"), "--json")
    data = assert_error(res, 3, "IndexOutOfBoundsError", "eval")
    assert "9" in data["error"]["message"]


def test_reversed_slice_is_error(run):
    src = "input a[3:0]\noutput y[1:0]\ny = a[0:1]\n"
    res = chk(run, src)
    assert res.code in (2, 3)
    assert res.json()["error"]["type"] in ("CircParseError", "IndexOutOfBoundsError")


# ================================================================ --radix output

RADIX_SRC = "input a[7:0] s\noutput y[7:0] z\ny = a\nz = s\n"


@pytest.mark.parametrize("radix,expected", [
    ("bin", "y=0b00001111\nz=1\n"),
    ("hex", "y=0x0f\nz=1\n"),
    ("dec", "y=15\nz=1\n"),
])
def test_radix_text(run, radix, expected):
    res = ev(run, RADIX_SRC, *sets(a="8'd15", s=1), "--radix", radix)
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == expected


def test_radix_default_is_bin(run):
    res = ev(run, RADIX_SRC, *sets(a="0x0f", s=0))
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=0b00001111\nz=0\n"


@pytest.mark.parametrize("radix,value", [
    ("bin", "0b00001111"), ("hex", "0x0f"), ("dec", "15"),
])
def test_radix_json(run, radix, value):
    res = ev(run, RADIX_SRC, *sets(a="0b00001111", s=0), "--radix", radix, "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert res.json() == {
        "ok": True,
        "command": "eval",
        "mode": "2val",
        "radix": radix,
        "outputs": [
            {"name": "y", "msb": 7, "lsb": 0, "value": value},
            {"name": "z", "msb": 0, "lsb": 0, "value": "0"},
        ],
    }


def test_radix_six_bit(run):
    src = "input a[5:0]\noutput y[5:0]\ny = a\n"
    assert one_out(run, src, *sets(a="0b111111"), "--radix", "hex") == "0x3f"
    assert one_out(run, src, *sets(a="0b111111"), "--radix", "bin") == "0b111111"
    assert one_out(run, src, *sets(a="0b111111"), "--radix", "dec") == "63"
    assert one_out(run, src, *sets(a="0b000001"), "--radix", "hex") == "0x01"


def test_radix_nonzero_lsb_json(run):
    src = "input v[7:4]\noutput y[7:4]\ny = NOT(v)\n"
    res = ev(run, src, *sets(v="0b0011"), "--radix", "hex", "--json")
    assert res.code == 0, res.stdout + res.stderr
    assert res.json()["outputs"] == [{"name": "y", "msb": 7, "lsb": 4, "value": "0xc"}]


def test_radix_hex_wide(run):
    src = "input a[15:0]\noutput y[15:0]\ny = a\n"
    assert one_out(run, src, *sets(a="16'd4660"), "--radix", "hex") == "0x1234"
    assert one_out(run, src, *sets(a="16'h00ab"), "--radix", "dec") == "171"


@pytest.mark.parametrize("radix", ["bin", "hex", "dec"])
def test_radix_scalar_outputs_unchanged(run, radix):
    src = "input a b\noutput y\ny = AND(a, b)\n"
    res = ev(run, src, *sets(a=1, b=1), "--radix", radix)
    assert res.code == 0, res.stdout + res.stderr
    assert res.stdout == "y=1\n"


def test_radix_json_before_command(run):
    res = run("--json", "eval", "c.circ", "--radix", "dec", "--set", "a=0xff",
              "--set", "s=1", files={"c.circ": RADIX_SRC})
    assert res.code == 0, res.stdout + res.stderr
    data = res.json()
    assert data["radix"] == "dec"
    assert outmap(data) == {"y": "255", "z": "1"}


@pytest.mark.parametrize("bad", ["oct", "BINARY", "16", ""])
def test_radix_invalid_value(run, bad):
    res = ev(run, RADIX_SRC, *sets(a="0x00", s=0), "--radix", bad, "--json")
    assert_error(res, 1, "CliUsageError", "eval")


def test_radix_missing_value(run):
    res = ev(run, RADIX_SRC, *sets(a="0x00", s=0), "--json", "--radix")
    assert_error(res, 1, "CliUsageError", "eval")


# ================================================================ runtime input literals

@pytest.mark.parametrize("lit", [
    "0b00001111", "0x0f", "0x0F", "8'b00001111", "8'b0000_1111", "8'h0f", "8'd15",
])
def test_runtime_literal_formats(run, lit):
    src = "input a[7:0]\noutput y[7:0]\ny = a\n"
    assert one_out(run, src, "--set", f"a={lit}", "--radix", "dec") == "15"


@pytest.mark.parametrize("lit,decl,w_lit,w_decl", [
    ("0b1", "a[3:0]", 1, 4),
    ("0b11111", "a[3:0]", 5, 4),
    ("0xf", "a[7:0]", 4, 8),
    ("0x00f", "a[7:0]", 12, 8),
    ("4'd15", "a[7:0]", 4, 8),
    ("16'hff", "a[7:0]", 16, 8),
    ("0b10", "a", 2, 1),
    ("0x1", "a", 4, 1),
])
def test_runtime_width_mismatch(run, lit, decl, w_lit, w_decl):
    src = f"input {decl}\noutput y\ny = REDUCE_OR(a)\n"
    res = ev(run, src, "--set", f"a={lit}", "--json")
    data = assert_error(res, 3, "InputWidthMismatchError", "eval")
    msg = data["error"]["message"]
    assert str(w_lit) in msg and str(w_decl) in msg


def test_runtime_bare_scalar_for_vector_is_mismatch(run):
    src = "input a[3:0]\noutput y\ny = REDUCE_OR(a)\n"
    res = ev(run, src, "--set", "a=1", "--json")
    assert_error(res, 3, "InputWidthMismatchError", "eval")


@pytest.mark.parametrize("lit", ["0b", "0x", "8'd256", "0b2", "0xzz", "8'q12", "abc", "X"])
def test_runtime_bad_literal(run, lit):
    src = "input a[7:0]\noutput y\ny = REDUCE_OR(a)\n"
    res = ev(run, src, "--set", f"a={lit}", "--json")
    assert_error(res, 2, "InputValueParseError", "eval")
