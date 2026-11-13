"""Part 7: cone, truth-table, equiv, --seed."""
import itertools
import json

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

AND2 = "input a b\noutput y\ny = AND(a, b)\n"
XOR2 = "input a b\noutput y\ny = XOR(a, b)\n"
OR2 = "input a b\noutput y\ny = OR(a, b)\n"
NAND2 = "input a b\noutput y\ny = NAND(a, b)\n"


@pytest.fixture
def write(tmp_path):
    def make(name, content):
        p = tmp_path / name
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        p.write_text(content)
        return p

    return make


def jrun(run, args, cwd):
    r = run([*args, "--json"], cwd=cwd)
    obj = json.loads(r.out)
    return r, obj


def expect_err(run, args, cwd, etype, code, command):
    r, obj = jrun(run, args, cwd)
    assert r.code == code, (r.out, r.err)
    assert obj["ok"] is False
    assert obj["command"] == command
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype, obj
    assert isinstance(obj["error"]["message"], str) and obj["error"]["message"]
    return obj


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", "%s=%s" % (k, v)]
    return args


def eval_map(run, path, assign):
    args = []
    for k, v in assign.items():
        args += ["--set", "%s=%s" % (k, v)]
    r = run(["eval", path.name, *args, "--json"], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    return {o["name"]: o["value"] for o in json.loads(r.out)["outputs"]}


# ===========================================================================
# cone
# ===========================================================================


def cone(run, path, out_name, outputs, extra=()):
    r, obj = jrun(run, ["cone", path.name, "-o", out_name, "--outputs", outputs, *extra],
                  path.parent)
    assert r.code == 0, (r.out, r.err)
    assert obj == {"ok": True, "command": "cone", "out_path": out_name}
    return (path.parent / out_name).read_text()


def test_cone_spec_example_sum(run, write):
    p = write("adder.circ", ADDER)
    text = cone(run, p, "sum_only.circ", "sum")
    assert text == ("input a b cin\noutput sum\nwire t1\n\n"
                    "t1 = XOR(a, b)\nsum = XOR(cin, t1)\n")


def test_cone_cout(run, write):
    p = write("adder.circ", ADDER)
    text = cone(run, p, "c.circ", "cout")
    assert text == ("input a b cin\noutput cout\nwire t1 t2 t3\n\n"
                    "t1 = XOR(a, b)\nt2 = AND(a, b)\nt3 = AND(cin, t1)\n"
                    "cout = OR(t2, t3)\n")


def test_cone_drops_unused_inputs_and_no_wire_line(run, write):
    p = write("t.circ", "input c b a\noutput z y\ny = AND(b, a)\nz = NOT(c)\n")
    text = cone(run, p, "o.circ", "y")
    assert text == "input a b\noutput y\n\ny = AND(a, b)\n"


def test_cone_other_output_becomes_wire(run, write):
    p = write("t.circ", "input a b\noutput y z\ny = AND(a, b)\nz = NOT(y)\n")
    text = cone(run, p, "o.circ", "z")
    assert text == "input a b\noutput z\nwire y\n\ny = AND(a, b)\nz = NOT(y)\n"


def test_cone_flattens_and_sorts_associative(run, write):
    p = write("t.circ", "input a b c d\noutput x y z\n"
                        "x = AND(d, AND(c, AND(b, a)))\n"
                        "y = OR(OR(c, a), b)\n"
                        "z = XOR(XOR(d, c), XOR(b, a))\n")
    text = cone(run, p, "o.circ", "x,y,z")
    assert text == ("input a b c d\noutput x y z\n\n"
                    "x = AND(a, b, c, d)\ny = OR(a, b, c)\nz = XOR(a, b, c, d)\n")


def test_cone_dependency_order(run, write):
    p = write("t.circ", "input a b\noutput c1\nwire b1 a1\n"
                        "c1 = XOR(a1, b1)\nb1 = OR(a, b)\na1 = AND(a, b)\n")
    text = cone(run, p, "o.circ", "c1")
    assert text == ("input a b\noutput c1\nwire a1 b1\n\n"
                    "a1 = AND(a, b)\nb1 = OR(a, b)\nc1 = XOR(a1, b1)\n")


def test_cone_literal_formatting(run, write):
    p = write("t.circ", "input a[3:0] s\noutput y[3:0] z w[7:0]\n"
                        "y = AND(a, 4'hc)\nz = OR(s, 1'b0)\nw = {a, 4'd5}\n")
    text = cone(run, p, "o.circ", "y,z,w")
    lines = text.splitlines()
    assert "y = AND(0b1100, a)" in lines
    assert "z = OR(0, s)" in lines
    assert "w = {a, 0b0101}" in lines


def test_cone_multiple_outputs_valid_and_equivalent(run, write):
    p = write("adder.circ", ADDER)
    cone(run, p, "both.circ", "sum,cout")
    out = p.parent / "both.circ"
    r = run(["check", out.name, "--json"], cwd=out.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert [o["name"] for o in obj["outputs"]] == ["cout", "sum"]
    assert [i["name"] for i in obj["inputs"]] == ["a", "b", "cin"]
    for a, b, c in itertools.product("01", repeat=3):
        asg = {"a": a, "b": b, "cin": c}
        assert eval_map(run, out, asg) == eval_map(run, p, asg)


def test_cone_output_line_sorted(run, write):
    p = write("adder.circ", ADDER)
    text = cone(run, p, "both.circ", "sum,cout")
    lines = text.splitlines()
    assert lines[0] == "input a b cin"
    assert lines[1] == "output cout sum"


def test_cone_deterministic(run, write):
    p = write("adder.circ", ADDER)
    t1 = cone(run, p, "x1.circ", "cout,sum")
    t2 = cone(run, p, "x2.circ", "sum,cout")
    assert (p.parent / "x1.circ").read_bytes() == (p.parent / "x2.circ").read_bytes()
    assert t1 == t2


def test_cone_vectors_valid_and_equivalent(run, write):
    src = ("input s\ninput b[3:0] a[3:0] unused[1:0]\noutput y[3:0] q\nwire t[3:0]\n"
           "t = XOR(a, b)\ny = MUX(s, t, a)\nq = REDUCE_OR(unused)\n")
    p = write("v.circ", src)
    text = cone(run, p, "o.circ", "y")
    out = p.parent / "o.circ"
    r = run(["check", out.name, "--json"], cwd=out.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["inputs"] == [{"name": "a", "msb": 3, "lsb": 0},
                             {"name": "b", "msb": 3, "lsb": 0},
                             {"name": "s", "msb": 0, "lsb": 0}]
    assert obj["outputs"] == [{"name": "y", "msb": 3, "lsb": 0}]
    assert "unused" not in text and "q" not in text.split()
    for s, a, b in [("0", "0b0011", "0b0101"), ("1", "0b0011", "0b0101"),
                    ("1", "0b1111", "0b1010")]:
        full = eval_map(run, p, {"s": s, "a": a, "b": b, "unused": "0b00"})
        part = eval_map(run, out, {"s": s, "a": a, "b": b})
        assert part["y"] == full["y"]


def test_cone_json_output(run, write):
    p = write("adder.circ", ADDER)
    text = cone(run, p, "o.json", "sum")
    pairs = json.loads(text, object_pairs_hook=lambda kv: kv)
    assert [k for k, _ in pairs] == ["format_version", "inputs", "outputs",
                                     "wires", "assignments"]
    doc = json.loads(text)
    assert doc == {
        "format_version": 1,
        "inputs": [{"name": "a", "msb": 0, "lsb": 0},
                   {"name": "b", "msb": 0, "lsb": 0},
                   {"name": "cin", "msb": 0, "lsb": 0}],
        "outputs": [{"name": "sum", "msb": 0, "lsb": 0}],
        "wires": [{"name": "t1", "msb": 0, "lsb": 0}],
        "assignments": [{"lhs": "t1", "rhs": "XOR(a, b)"},
                        {"lhs": "sum", "rhs": "XOR(cin, t1)"}],
    }
    out = p.parent / "o.json"
    r = run(["check", out.name], cwd=out.parent)
    assert r.code == 0, (r.out, r.err)


def test_cone_json_deterministic(run, write):
    p = write("adder.circ", ADDER)
    cone(run, p, "a.json", "cout")
    cone(run, p, "b.json", "cout")
    assert (p.parent / "a.json").read_bytes() == (p.parent / "b.json").read_bytes()


def test_cone_out_format_overrides_extension(run, write):
    p = write("adder.circ", ADDER)
    text = cone(run, p, "out.txt", "sum", ["--out-format", "circ"])
    assert text.startswith("input a b cin\noutput sum\n")
    text = cone(run, p, "out2.txt", "sum", ["--out-format", "json"])
    assert json.loads(text)["format_version"] == 1


def test_cone_from_bench_input(run, write):
    bench = ("INPUT(a)\nINPUT(b)\nINPUT(c)\nOUTPUT(y)\nOUTPUT(z)\n"
             "y = AND(b, a)\nz = OR(c, a)\n")
    p = write("t.bench", bench)
    text = cone(run, p, "o.circ", "y")
    assert text == "input a b\noutput y\n\ny = AND(a, b)\n"


def test_cone_unknown_extension(run, write):
    p = write("adder.circ", ADDER)
    expect_err(run, ["cone", p.name, "-o", "out.txt", "--outputs", "sum"], p.parent,
               "UnknownOutputFormatError", 1, "cone")
    assert not (p.parent / "out.txt").exists()


def test_cone_bench_out_format_unsupported(run, write):
    p = write("adder.circ", ADDER)
    expect_err(run, ["cone", p.name, "-o", "out.bench", "--outputs", "sum",
                     "--out-format", "bench"], p.parent,
               "UnsupportedFeatureError", 1, "cone")


def test_cone_unknown_output(run, write):
    p = write("adder.circ", ADDER)
    expect_err(run, ["cone", p.name, "-o", "o.circ", "--outputs", "nope"], p.parent,
               "UndefinedNameError", 3, "cone")


def test_cone_wire_is_not_an_output(run, write):
    p = write("adder.circ", ADDER)
    expect_err(run, ["cone", p.name, "-o", "o.circ", "--outputs", "t1"], p.parent,
               "UndefinedNameError", 3, "cone")


def test_cone_missing_o_is_usage_error(run, write):
    p = write("adder.circ", ADDER)
    r = run(["cone", p.name, "--outputs", "sum", "--json"], cwd=p.parent)
    assert r.code == 1


def test_cone_plain_mode_exit0(run, write):
    p = write("adder.circ", ADDER)
    r = run(["cone", p.name, "-o", "o.circ", "--outputs", "sum"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert (p.parent / "o.circ").read_text().startswith("input a b cin\n")


# ===========================================================================
# truth-table
# ===========================================================================


def test_tt_spec_example_csv(run, write):
    p = write("and2.circ", AND2)
    r = run(["truth-table", p.name, "--max-input-bits", "16"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out.splitlines() == ["a,b,y", "0,0,0", "0,1,0", "1,0,0", "1,1,1"]


def test_tt_spec_example_json(run, write):
    p = write("and2.circ", AND2)
    r = run(["truth-table", p.name, "--max-input-bits", "16", "--json"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj == {
        "ok": True,
        "command": "truth-table",
        "radix": "bin",
        "inputs": [{"name": "a", "msb": 0, "lsb": 0}, {"name": "b", "msb": 0, "lsb": 0}],
        "outputs": [{"name": "y", "msb": 0, "lsb": 0}],
        "rows": [
            {"inputs": {"a": "0", "b": "0"}, "outputs": {"y": "0"}},
            {"inputs": {"a": "0", "b": "1"}, "outputs": {"y": "0"}},
            {"inputs": {"a": "1", "b": "0"}, "outputs": {"y": "0"}},
            {"inputs": {"a": "1", "b": "1"}, "outputs": {"y": "1"}},
        ],
    }


def test_tt_sorted_columns_and_row_order(run, write):
    p = write("adder.circ", ADDER)
    r = run(["truth-table", p.name, "--max-input-bits", "3"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    lines = r.out.splitlines()
    assert lines[0] == "a,b,cin,cout,sum"
    exp = []
    for a, b, c in itertools.product((0, 1), repeat=3):
        s = a ^ b ^ c
        co = (a & b) | (c & (a ^ b))
        exp.append("%d,%d,%d,%d,%d" % (a, b, c, co, s))
    assert lines[1:] == exp


def test_tt_vectors_bin(run, write):
    p = write("v.circ", "input s\ninput a[1:0]\noutput y[1:0]\ny = AND(a, {s, s})\n")
    r = run(["truth-table", p.name, "--max-input-bits", "8"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out.splitlines() == [
        "a,s,y",
        "0b00,0,0b00", "0b00,1,0b00",
        "0b01,0,0b00", "0b01,1,0b01",
        "0b10,0,0b00", "0b10,1,0b10",
        "0b11,0,0b00", "0b11,1,0b11",
    ]


def test_tt_nonzero_lsb_bit_order(run, write):
    p = write("v.circ", "input v[5:4]\noutput y\ny = v[5]\n")
    r = run(["truth-table", p.name, "--max-input-bits", "2", "--json"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["inputs"] == [{"name": "v", "msb": 5, "lsb": 4}]
    assert [row["inputs"]["v"] for row in obj["rows"]] == ["0b00", "0b01", "0b10", "0b11"]
    assert [row["outputs"]["y"] for row in obj["rows"]] == ["0", "0", "1", "1"]


@pytest.mark.parametrize("radix,vals", [
    ("hex", ["0x0", "0x1", "0x2", "0x3"]),
    ("dec", ["0", "1", "2", "3"]),
])
def test_tt_radix(run, write, radix, vals):
    p = write("v.circ", "input a[1:0]\noutput y[1:0] z\ny = NOT(a)\nz = REDUCE_AND(a)\n")
    r = run(["truth-table", p.name, "--max-input-bits", "2", "--radix", radix, "--json"],
            cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["radix"] == radix
    assert [row["inputs"]["a"] for row in obj["rows"]] == vals
    assert [row["outputs"]["y"] for row in obj["rows"]] == vals[::-1]
    assert [row["outputs"]["z"] for row in obj["rows"]] == ["0", "0", "0", "1"]


def test_tt_write_csv_file(run, write):
    p = write("and2.circ", AND2)
    r = run(["truth-table", p.name, "--max-input-bits", "2", "-o", "tt.csv"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == ""
    text = (p.parent / "tt.csv").read_text()
    assert text.splitlines() == ["a,b,y", "0,0,0", "0,1,0", "1,0,0", "1,1,1"]


def test_tt_limit_equal_ok(run, write):
    p = write("v.circ", "input a[3:0] b\noutput y\ny = REDUCE_XOR({a, b})\n")
    r = run(["truth-table", p.name, "--max-input-bits", "5", "--json"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert len(json.loads(r.out)["rows"]) == 32


def test_tt_limit_exceeded(run, write):
    p = write("v.circ", "input a[3:0] b\noutput y\ny = REDUCE_XOR({a, b})\n")
    expect_err(run, ["truth-table", p.name, "--max-input-bits", "4"], p.parent,
               "InputLimitExceeded", 1, "truth-table")


def test_tt_limit_exceeded_plain(run, write):
    p = write("v.circ", "input a[3:0] b\noutput y\ny = REDUCE_XOR({a, b})\n")
    r = run(["truth-table", p.name, "--max-input-bits", "4"], cwd=p.parent)
    assert r.code == 1
    assert "InputLimitExceeded" in r.err


def test_tt_3val_unsupported(run, write):
    p = write("and2.circ", AND2)
    expect_err(run, ["truth-table", p.name, "--max-input-bits", "4", "--mode", "3val"],
               p.parent, "UnsupportedFeatureError", 1, "truth-table")


def test_tt_bench_input(run, write):
    p = write("t.bench", "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = OR(a, b)\n")
    r = run(["truth-table", p.name, "--max-input-bits", "2"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out.splitlines() == ["a,b,y", "0,0,0", "0,1,1", "1,0,1", "1,1,1"]


def test_tt_missing_max_input_bits(run, write):
    p = write("and2.circ", AND2)
    r = run(["truth-table", p.name, "--json"], cwd=p.parent)
    assert r.code == 1


# ===========================================================================
# equiv
# ===========================================================================


def equiv(run, a, b, extra=()):
    r = run(["equiv", a.name, b.name, *extra, "--json"], cwd=a.parent)
    obj = json.loads(r.out)
    return r, obj


def check_counterexample(run, a, b, obj, compared=None):
    ce = obj["counterexample"]
    assign = {i["name"]: i["value"] for i in ce["inputs"]}
    names = [i["name"] for i in ce["inputs"]]
    assert names == sorted(names)
    for i in ce["inputs"]:
        assert set(i) >= {"name", "msb", "lsb", "value"}
    if compared is not None:
        assert ce["outputs_compared"] == compared
    ea = eval_map(run, a, assign)
    eb = eval_map(run, b, assign)
    amap = {o["name"]: o["value"] for o in ce["a_outputs"]}
    bmap = {o["name"]: o["value"] for o in ce["b_outputs"]}
    differs = False
    for n in ce["outputs_compared"]:
        assert amap[n] == ea[n]
        assert bmap[n] == eb[n]
        differs = differs or amap[n] != bmap[n]
    assert differs


def test_equiv_spec_xor_or(run, write):
    a = write("xor.circ", XOR2)
    b = write("or.circ", OR2)
    r, obj = equiv(run, a, b, ["--max-input-bits", "16"])
    assert r.code == 10, (r.out, r.err)
    assert obj["ok"] is True
    assert obj["command"] == "equiv"
    assert obj["equivalent"] is False
    assert obj["method"] == "exhaustive"
    assert obj["comparisons"] == 4
    assert obj["counterexample"] == {
        "inputs": [{"name": "a", "msb": 0, "lsb": 0, "value": "1"},
                   {"name": "b", "msb": 0, "lsb": 0, "value": "1"}],
        "outputs_compared": ["y"],
        "a_outputs": [{"name": "y", "msb": 0, "lsb": 0, "value": "0"}],
        "b_outputs": [{"name": "y", "msb": 0, "lsb": 0, "value": "1"}],
    }


def test_equiv_exhaustive_equivalent(run, write):
    a = write("adder.circ", ADDER)
    b = write("adder2.circ", "input cin b a\noutput cout sum\n"
                             "sum = XOR(a, XOR(b, cin))\n"
                             "cout = OR(AND(a, b), AND(a, cin), AND(b, cin))\n")
    r, obj = equiv(run, a, b, ["--max-input-bits", "3"])
    assert r.code == 0, (r.out, r.err)
    assert obj == {"ok": True, "command": "equiv", "equivalent": True,
                   "method": "exhaustive", "comparisons": 8}


def test_equiv_plain_exit_codes(run, write):
    a = write("xor.circ", XOR2)
    b = write("or.circ", OR2)
    c = write("xor2.circ", "input a b\noutput y\ny = OR(AND(a, NOT(b)), AND(NOT(a), b))\n")
    r = run(["equiv", a.name, b.name, "--max-input-bits", "4"], cwd=a.parent)
    assert r.code == 10, (r.out, r.err)
    r = run(["equiv", a.name, c.name, "--max-input-bits", "4"], cwd=a.parent)
    assert r.code == 0, (r.out, r.err)


def test_equiv_counterexample_valid(run, write):
    a = write("and.circ", AND2)
    b = write("nand.circ", NAND2)
    r, obj = equiv(run, a, b, ["--max-input-bits", "2"])
    assert r.code == 10, (r.out, r.err)
    assert obj["equivalent"] is False
    assert obj["method"] == "exhaustive"
    assert 1 <= obj["comparisons"] <= 4
    check_counterexample(run, a, b, obj, ["y"])


def test_equiv_vectors_counterexample(run, write):
    a = write("a.circ", "input x[3:0] y[3:0]\noutput z[3:0]\nz = AND(x, y)\n")
    b = write("b.circ", "input x[3:0] y[3:0]\noutput z[3:0]\n"
                        "z = {AND(x[3:1], y[3:1]), OR(x[0], y[0])}\n")
    r, obj = equiv(run, a, b, ["--max-input-bits", "8"])
    assert r.code == 10, (r.out, r.err)
    assert obj["method"] == "exhaustive"
    ce = obj["counterexample"]
    assert [(i["name"], i["msb"], i["lsb"]) for i in ce["inputs"]] == [("x", 3, 0), ("y", 3, 0)]
    for i in ce["inputs"]:
        assert i["value"].startswith("0b") and len(i["value"]) == 6
    check_counterexample(run, a, b, obj, ["z"])


def test_equiv_randomized_equivalent(run, write):
    a = write("a.circ", "input x[7:0] y[7:0]\noutput z[7:0]\nz = XOR(x, y)\n")
    b = write("b.circ", "input x[7:0] y[7:0]\noutput z[7:0]\nz = XOR(y, x)\n")
    r, obj = equiv(run, a, b, ["--max-input-bits", "8", "--trials", "200", "--seed", "1"])
    assert r.code == 0, (r.out, r.err)
    assert obj == {"ok": True, "command": "equiv", "equivalent": True,
                   "method": "randomized", "comparisons": 200}


def test_equiv_randomized_default_trials(run, write):
    a = write("a.circ", "input x[3:0] y\noutput z\nz = AND(REDUCE_OR(x), y)\n")
    b = write("b.circ", "input x[3:0] y\noutput z\nz = AND(y, REDUCE_OR(x))\n")
    r, obj = equiv(run, a, b, ["--max-input-bits", "2", "--seed", "0"])
    assert r.code == 0, (r.out, r.err)
    assert obj["method"] == "randomized"
    assert obj["comparisons"] == 10000


def test_equiv_randomized_not_equivalent(run, write):
    a = write("a.circ", "input x[7:0]\noutput z[7:0]\nz = x\n")
    b = write("b.circ", "input x[7:0]\noutput z[7:0]\nz = XOR(x, 8'h01)\n")
    r, obj = equiv(run, a, b, ["--max-input-bits", "4", "--trials", "100", "--seed", "7"])
    assert r.code == 10, (r.out, r.err)
    assert obj["equivalent"] is False
    assert obj["method"] == "randomized"
    assert 1 <= obj["comparisons"] <= 100
    check_counterexample(run, a, b, obj, ["z"])


def test_equiv_seed_reproducible(run, write):
    a = write("a.circ", "input x[7:0]\noutput z\nz = AND(x[0], x[1], x[2])\n")
    b = write("b.circ", "input x[7:0]\noutput z\nz = 0\n")
    args = ["--max-input-bits", "2", "--trials", "500", "--seed", "12345"]
    r1, o1 = equiv(run, a, b, args)
    r2, o2 = equiv(run, a, b, args)
    assert r1.code == 10, (r1.out, r1.err)
    assert r1.code == r2.code
    assert r1.out == r2.out
    check_counterexample(run, a, b, o1, ["z"])


def test_equiv_outputs_restrict(run, write):
    a = write("a.circ", "input a b\noutput y z\ny = AND(a, b)\nz = OR(a, b)\n")
    b = write("b.circ", "input a b\noutput y\ny = AND(b, a)\n")
    r, obj = equiv(run, a, b, ["--max-input-bits", "4", "--outputs", "y"])
    assert r.code == 0, (r.out, r.err)
    assert obj["equivalent"] is True
    assert obj["comparisons"] == 4


def test_equiv_outputs_restrict_ignores_differing_output(run, write):
    a = write("a.circ", "input a b\noutput y z\ny = AND(a, b)\nz = OR(a, b)\n")
    b = write("b.circ", "input a b\noutput y z\ny = AND(b, a)\nz = XOR(a, b)\n")
    r, obj = equiv(run, a, b, ["--max-input-bits", "4", "--outputs", "y"])
    assert r.code == 0, (r.out, r.err)
    r, obj = equiv(run, a, b, ["--max-input-bits", "4"])
    assert r.code == 10, (r.out, r.err)
    assert obj["counterexample"]["outputs_compared"] == ["y", "z"]
    check_counterexample(run, a, b, obj)


def test_equiv_across_formats(run, write):
    a = write("adder.circ", ADDER)
    b = write("adder.bench", "INPUT(a)\nINPUT(b)\nINPUT(cin)\nOUTPUT(sum)\nOUTPUT(cout)\n"
                             "t1 = XOR(a, b)\nsum = XOR(t1, cin)\nt2 = AND(a, b)\n"
                             "t3 = AND(cin, t1)\ncout = OR(t2, t3)\n")
    r, obj = equiv(run, a, b, ["--max-input-bits", "16"])
    assert r.code == 0, (r.out, r.err)
    assert obj["equivalent"] is True
    assert obj["comparisons"] == 8


def test_equiv_cone_roundtrip(run, write):
    p = write("adder.circ", ADDER)
    cone(run, p, "c.circ", "cout")
    c = p.parent / "c.circ"
    r, obj = equiv(run, p, c, ["--max-input-bits", "8", "--outputs", "cout"])
    assert r.code == 0, (r.out, r.err)
    assert obj["equivalent"] is True


@pytest.mark.parametrize("bsrc", [
    "input a c\noutput y\ny = AND(a, c)\n",            # input name differs
    "input a b[1:0]\noutput y\ny = AND(a, b[0])\n",     # input width differs
    "input a b c\noutput y\ny = AND(a, b)\n",           # extra input
    "input a b\noutput w\nw = AND(a, b)\n",             # output name differs
    "input a b\noutput y[1:0]\ny = {a, b}\n",           # output width differs
    "input a b\noutput y z\ny = AND(a, b)\nz = a\n",    # extra output
])
def test_equiv_port_mismatch(run, write, bsrc):
    a = write("a.circ", AND2)
    b = write("b.circ", bsrc)
    expect_err(run, ["equiv", a.name, b.name, "--max-input-bits", "8"], a.parent,
               "PortMismatchError", 3, "equiv")


def test_equiv_port_mismatch_range(run, write):
    a = write("a.circ", "input v[3:0]\noutput y\ny = v[0]\n")
    b = write("b.circ", "input v[4:1]\noutput y\ny = v[1]\n")
    expect_err(run, ["equiv", a.name, b.name, "--max-input-bits", "8"], a.parent,
               "PortMismatchError", 3, "equiv")


def test_equiv_port_mismatch_plain(run, write):
    a = write("a.circ", AND2)
    b = write("b.circ", "input a c\noutput y\ny = AND(a, c)\n")
    r = run(["equiv", a.name, b.name, "--max-input-bits", "8"], cwd=a.parent)
    assert r.code == 3
    assert "PortMismatchError" in r.err


# ===========================================================================
# --seed
# ===========================================================================


@pytest.mark.parametrize("seed", ["-1", "abc", "1.5"])
def test_seed_invalid_equiv(run, write, seed):
    a = write("a.circ", AND2)
    b = write("b.circ", AND2)
    expect_err(run, ["equiv", a.name, b.name, "--max-input-bits", "8", "--seed", seed],
               a.parent, "CliUsageError", 1, "equiv")


def test_seed_invalid_check(run, write):
    p = write("a.circ", AND2)
    r = run(["check", p.name, "--seed", "-3", "--json"], cwd=p.parent)
    assert r.code == 1
    assert json.loads(r.out)["error"]["type"] == "CliUsageError"


def test_seed_accepted_by_other_commands(run, write):
    p = write("a.circ", AND2)
    r = run(["check", p.name, "--seed", "42", "--json"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    r = run(["eval", p.name, *sets(a=1, b=1), "--seed", "0", "--json"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert json.loads(r.out)["outputs"][0]["value"] == "1"
    r = run(["truth-table", p.name, "--max-input-bits", "2", "--seed", "5"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)


def test_seed_does_not_affect_exhaustive(run, write):
    a = write("xor.circ", XOR2)
    b = write("or.circ", OR2)
    r1, o1 = equiv(run, a, b, ["--max-input-bits", "4", "--seed", "1"])
    r2, o2 = equiv(run, a, b, ["--max-input-bits", "4", "--seed", "999"])
    assert r1.code == r2.code == 10
    assert o1 == o2
