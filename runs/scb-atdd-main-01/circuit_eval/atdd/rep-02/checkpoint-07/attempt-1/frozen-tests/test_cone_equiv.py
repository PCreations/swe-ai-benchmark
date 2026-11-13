"""Part 7 acceptance tests: cone, truth-table, equiv and --seed."""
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
NAND_NOT = "input a b\noutput y\nwire n\nn = NAND(a, b)\ny = NOT(n)\n"
XOR2 = "input a b\noutput y\ny = XOR(a, b)\n"
OR2 = "input a b\noutput y\ny = OR(a, b)\n"


def sig(n, msb=0, lsb=0):
    return {"name": n, "msb": msb, "lsb": lsb}


def assert_error(res, code, etype, command):
    assert res.code == code, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is False
    assert obj["command"] == command
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype
    return obj


def eval_outputs(run, name, inputs):
    args = []
    for i in inputs:
        args += ["--set", "%s=%s" % (i["name"], i["value"])]
    res = run("eval", name, *args, "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    return {o["name"]: o["value"] for o in res.json()["outputs"]}


# ====================================================================== cone

ADDER_SUM_CONE = ("input a b cin\noutput sum\nwire t1\n\n"
                  "t1 = XOR(a, b)\nsum = XOR(cin, t1)\n")


def test_cone_spec_example_bytes(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    res = run("cone", name, "-o", "sum_only.circ", "--outputs", "sum")
    assert res.code == 0, (res.stdout, res.stderr)
    assert (tmp_path / "sum_only.circ").read_text() == ADDER_SUM_CONE


def test_cone_success_json(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    res = run("cone", name, "-o", "out.circ", "--outputs", "sum", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "cone", "out_path": "out.circ"}
    assert (tmp_path / "out.circ").exists()


def test_cone_deterministic(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    for out in ("o1.circ", "o2.circ"):
        res = run("cone", name, "-o", out, "--outputs", "cout,sum")
        assert res.code == 0, res.stderr
    assert (tmp_path / "o1.circ").read_bytes() == (tmp_path / "o2.circ").read_bytes()
    for out in ("o1.json", "o2.json"):
        res = run("cone", name, "-o", out, "--outputs", "sum,cout")
        assert res.code == 0, res.stderr
    assert (tmp_path / "o1.json").read_bytes() == (tmp_path / "o2.json").read_bytes()


def test_cone_drops_unneeded_inputs_and_assignments(run, circ, tmp_path):
    name = circ("input a b c\noutput y z\nwire p q\n"
                "p = NOT(a)\nq = NOT(b)\ny = BUF(p)\nz = AND(q, c)\n")
    res = run("cone", name, "-o", "y.circ", "--outputs", "y")
    assert res.code == 0, res.stderr
    assert (tmp_path / "y.circ").read_text() == (
        "input a\noutput y\nwire p\n\np = NOT(a)\ny = BUF(p)\n")


def test_cone_no_wire_line_when_no_wires(run, circ, tmp_path):
    name = circ("input b a\noutput y\ny = OR(b, a)\n")
    res = run("cone", name, "-o", "o.circ", "--outputs", "y")
    assert res.code == 0, res.stderr
    assert (tmp_path / "o.circ").read_text() == "input a b\noutput y\n\ny = OR(a, b)\n"


def test_cone_flattens_associative_ops(run, circ, tmp_path):
    name = circ("input a b c d\noutput x y z\n"
                "x = AND(d, AND(c, b))\n"
                "y = OR(OR(d, a), b)\n"
                "z = XOR(c, XOR(b, XOR(d, a)))\n")
    res = run("cone", name, "-o", "o.circ", "--outputs", "x,y,z")
    assert res.code == 0, res.stderr
    assert (tmp_path / "o.circ").read_text() == (
        "input a b c d\noutput x y z\n\n"
        "x = AND(b, c, d)\ny = OR(a, b, d)\nz = XOR(a, b, c, d)\n")


def test_cone_outputs_sorted_and_dependency_order(run, circ, tmp_path):
    name = circ("input a\noutput z y\nwire w\n"
                "z = NOT(w)\ny = BUF(a)\nw = NOT(a)\n")
    res = run("cone", name, "-o", "o.circ", "--outputs", "z,y")
    assert res.code == 0, res.stderr
    assert (tmp_path / "o.circ").read_text() == (
        "input a\noutput y z\nwire w\n\nw = NOT(a)\ny = BUF(a)\nz = NOT(w)\n")


def test_cone_vector_literal_formatting(run, circ, tmp_path):
    name = circ("input v[3:0] s\noutput y[3:0] z\n"
                "y = AND(v, 4'h3)\nz = AND(s, 1)\n")
    res = run("cone", name, "-o", "o.circ", "--outputs", "y,z")
    assert res.code == 0, res.stderr
    text = (tmp_path / "o.circ").read_text()
    assert "0b0011" in text
    assert "4'h3" not in text
    lines = text.splitlines()
    assert "z = AND(1, s)" in lines
    chk = run("check", "o.circ", "--json")
    assert chk.code == 0, chk.stdout
    assert chk.json()["inputs"] == [sig("s"), sig("v", 3, 0)]
    assert chk.json()["outputs"] == [sig("y", 3, 0), sig("z")]


def test_cone_preserves_function_and_passes_check(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    res = run("cone", name, "-o", "cout.circ", "--outputs", "cout")
    assert res.code == 0, res.stderr
    chk = run("check", "cout.circ", "--json")
    assert chk.code == 0, chk.stdout
    obj = chk.json()
    assert obj["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert obj["outputs"] == [sig("cout")]
    for a in (0, 1):
        for b in (0, 1):
            for c in (0, 1):
                ins = [{"name": "a", "value": a}, {"name": "b", "value": b},
                       {"name": "cin", "value": c}]
                assert eval_outputs(run, "cout.circ", ins) == {
                    "cout": str(int(a + b + c >= 2))}


def test_cone_vector_ranges_kept(run, circ, tmp_path):
    name = circ("input a[7:4] b[3:0]\noutput y[3:0] z[1:0]\n"
                "y = XOR(a, b)\nz = b[1:0]\n")
    res = run("cone", name, "-o", "o.circ", "--outputs", "z")
    assert res.code == 0, res.stderr
    chk = run("check", "o.circ", "--json")
    assert chk.code == 0, chk.stdout
    assert chk.json()["inputs"] == [sig("b", 3, 0)]
    assert chk.json()["outputs"] == [sig("z", 1, 0)]


def test_cone_json_canonical(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    res = run("cone", name, "-o", "sum.json", "--outputs", "sum")
    assert res.code == 0, res.stderr
    obj = json.loads((tmp_path / "sum.json").read_text())
    assert list(obj.keys()) == ["format_version", "inputs", "outputs",
                                "wires", "assignments"]
    assert obj["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert obj["outputs"] == [sig("sum")]
    assert obj["wires"] == [sig("t1")]
    assert obj["assignments"] == [
        {"lhs": "t1", "rhs": "XOR(a, b)"},
        {"lhs": "sum", "rhs": "XOR(cin, t1)"},
    ]
    chk = run("check", "sum.json")
    assert chk.code == 0, chk.stderr


def test_cone_out_format_overrides_extension(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    res = run("cone", name, "-o", "x.circ", "--out-format", "json",
              "--outputs", "sum")
    assert res.code == 0, res.stderr
    obj = json.loads((tmp_path / "x.circ").read_text())
    assert obj["outputs"] == [sig("sum")]
    res = run("cone", name, "-o", "x.out", "--out-format", "circ",
              "--outputs", "sum")
    assert res.code == 0, res.stderr
    assert (tmp_path / "x.out").read_text() == ADDER_SUM_CONE


def test_cone_unknown_output_extension(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    res = run("cone", name, "-o", "x.txt", "--outputs", "sum", "--json")
    assert_error(res, 1, "UnknownOutputFormatError", "cone")


def test_cone_bench_output_unsupported(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    res = run("cone", name, "-o", "x.bench", "--out-format", "bench",
              "--outputs", "sum", "--json")
    assert_error(res, 1, "UnsupportedFeatureError", "cone")


def test_cone_unknown_output_name(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    res = run("cone", name, "-o", "x.circ", "--outputs", "sum,nope", "--json")
    assert_error(res, 3, "UndefinedNameError", "cone")


def test_cone_from_bench_input(run, circ, tmp_path):
    name = circ("INPUT(a)\nINPUT(b)\nOUTPUT(y)\nOUTPUT(z)\n"
                "y = NAND(a, b)\nz = NOT(b)\n", "c.bench")
    res = run("cone", name, "-o", "o.circ", "--outputs", "z")
    assert res.code == 0, res.stderr
    assert (tmp_path / "o.circ").read_text() == "input b\noutput z\n\nz = NOT(b)\n"


# =============================================================== truth-table

def test_tt_spec_example_csv(run, circ):
    name = circ(AND2, "and2.circ")
    res = run("truth-table", name, "--max-input-bits", "16")
    assert res.code == 0, res.stderr
    assert res.stdout.splitlines() == ["a,b,y", "0,0,0", "0,1,0", "1,0,0", "1,1,1"]


def test_tt_json(run, circ):
    name = circ(AND2, "and2.circ")
    res = run("truth-table", name, "--max-input-bits", "16", "--json")
    assert res.code == 0, res.stderr
    obj = res.json()
    assert obj == {
        "ok": True, "command": "truth-table", "radix": "bin",
        "inputs": [sig("a"), sig("b")],
        "outputs": [sig("y")],
        "rows": [
            {"inputs": {"a": "0", "b": "0"}, "outputs": {"y": "0"}},
            {"inputs": {"a": "0", "b": "1"}, "outputs": {"y": "0"}},
            {"inputs": {"a": "1", "b": "0"}, "outputs": {"y": "0"}},
            {"inputs": {"a": "1", "b": "1"}, "outputs": {"y": "1"}},
        ],
    }


def test_tt_columns_sorted(run, circ):
    name = circ("input b a\noutput z y\nz = BUF(b)\ny = NOT(a)\n")
    res = run("truth-table", name, "--max-input-bits", "4")
    assert res.code == 0, res.stderr
    assert res.stdout.splitlines() == [
        "a,b,y,z", "0,0,1,0", "0,1,1,1", "1,0,0,0", "1,1,0,1"]


def test_tt_vector_inputs_order_and_bin(run, circ):
    name = circ("input s\ninput a[1:0]\noutput y[1:0]\n"
                "y = MUX(s, a, 2'b11)\n")
    res = run("truth-table", name, "--max-input-bits", "3")
    assert res.code == 0, res.stderr
    lines = res.stdout.splitlines()
    assert lines[0] == "a,s,y"
    assert len(lines) == 9
    rows = [l.split(",") for l in lines[1:]]
    exp_a = ["0b00", "0b00", "0b01", "0b01", "0b10", "0b10", "0b11", "0b11"]
    assert [r[0] for r in rows] == exp_a
    assert [r[1] for r in rows] == ["0", "1"] * 4


def test_tt_radix_hex_and_dec(run, circ):
    name = circ("input a[4:0]\noutput y[4:0] p\ny = NOT(a)\np = REDUCE_XOR(a)\n")
    res = run("truth-table", name, "--max-input-bits", "5", "--radix", "hex",
              "--json")
    assert res.code == 0, res.stderr
    obj = res.json()
    assert obj["radix"] == "hex"
    assert len(obj["rows"]) == 32
    assert obj["rows"][1] == {"inputs": {"a": "0x01"},
                              "outputs": {"p": "1", "y": "0x1e"}}
    res = run("truth-table", name, "--max-input-bits", "5", "--radix", "dec")
    assert res.code == 0, res.stderr
    lines = res.stdout.splitlines()
    assert lines[0] == "a,p,y"
    assert lines[1] == "0,0,31"
    assert lines[32] == "31,1,0"


def test_tt_write_to_file(run, circ, tmp_path):
    name = circ(AND2, "and2.circ")
    res = run("truth-table", name, "--max-input-bits", "2", "-o", "tt.csv")
    assert res.code == 0, res.stderr
    assert res.stdout == ""
    assert (tmp_path / "tt.csv").read_text().splitlines() == [
        "a,b,y", "0,0,0", "0,1,0", "1,0,0", "1,1,1"]


def test_tt_input_limit_exceeded(run, circ):
    name = circ("input a[3:0] b\noutput y\ny = REDUCE_OR(a)\n")
    res = run("truth-table", name, "--max-input-bits", "4", "--json")
    assert_error(res, 1, "InputLimitExceeded", "truth-table")
    res = run("truth-table", name, "--max-input-bits", "5")
    assert res.code == 0, res.stderr
    assert len(res.stdout.splitlines()) == 33


def test_tt_3val_unsupported(run, circ):
    name = circ(AND2, "and2.circ")
    res = run("truth-table", name, "--max-input-bits", "4", "--mode", "3val",
              "--json")
    assert_error(res, 1, "UnsupportedFeatureError", "truth-table")


# ===================================================================== equiv

def test_equiv_exhaustive_equivalent(run, circ):
    a = circ(AND2, "a.circ")
    b = circ(NAND_NOT, "b.circ")
    res = run("equiv", a, b, "--max-input-bits", "16", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "equiv", "equivalent": True,
                          "method": "exhaustive", "comparisons": 4}


def test_equiv_adder_restructured(run, circ):
    a = circ(ADDER, "a.circ")
    b = circ("input cin b a\noutput cout sum\n"
             "sum = XOR(a, XOR(b, cin))\n"
             "cout = OR(AND(a, b), AND(a, cin), AND(b, cin))\n", "b.circ")
    res = run("equiv", a, b, "--max-input-bits", "3", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["equivalent"] is True
    assert obj["method"] == "exhaustive"
    assert obj["comparisons"] == 8


def test_equiv_not_equivalent_spec(run, circ):
    a = circ(XOR2, "xor.circ")
    b = circ(OR2, "or.circ")
    res = run("equiv", a, b, "--max-input-bits", "16", "--json")
    assert res.code == 10, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is True
    assert obj["command"] == "equiv"
    assert obj["equivalent"] is False
    assert obj["method"] == "exhaustive"
    assert obj["comparisons"] == 4
    assert obj["counterexample"] == {
        "inputs": [dict(sig("a"), value="1"), dict(sig("b"), value="1")],
        "outputs_compared": ["y"],
        "a_outputs": [dict(sig("y"), value="0")],
        "b_outputs": [dict(sig("y"), value="1")],
    }


def test_equiv_not_equivalent_exit_without_json(run, circ):
    a = circ(XOR2, "xor.circ")
    b = circ(OR2, "or.circ")
    res = run("equiv", a, b, "--max-input-bits", "16")
    assert res.code == 10


def test_equiv_counterexample_vectors_usable_with_eval(run, circ):
    a = circ("input x[3:0] y[3:0]\noutput z[3:0]\nz = AND(x, y)\n", "a.circ")
    b = circ("input x[3:0] y[3:0]\noutput z[3:0]\n"
             "z = {AND(x[3:1], y[3:1]), 0}\n", "b.circ")
    res = run("equiv", a, b, "--max-input-bits", "8", "--json")
    assert res.code == 10, (res.stdout, res.stderr)
    obj = res.json()
    cx = obj["counterexample"]
    assert [(i["name"], i["msb"], i["lsb"]) for i in cx["inputs"]] == [
        ("x", 3, 0), ("y", 3, 0)]
    assert all(i["value"].startswith("0b") and len(i["value"]) == 6
               for i in cx["inputs"])
    assert cx["outputs_compared"] == ["z"]
    av = eval_outputs(run, a, cx["inputs"])
    bv = eval_outputs(run, b, cx["inputs"])
    assert av != bv
    assert cx["a_outputs"] == [dict(sig("z", 3, 0), value=av["z"])]
    assert cx["b_outputs"] == [dict(sig("z", 3, 0), value=bv["z"])]
    # first differing assignment in enumeration order: x=0b0001, y=0b0001
    assert obj["comparisons"] == 18
    assert [i["value"] for i in cx["inputs"]] == ["0b0001", "0b0001"]


def test_equiv_randomized_equivalent(run, circ):
    a = circ("input x[11:0] y[11:0]\noutput z[11:0]\nz = XOR(x, y)\n", "a.circ")
    b = circ("input x[11:0] y[11:0]\noutput z[11:0]\n"
             "z = OR(AND(x, NOT(y)), AND(NOT(x), y))\n", "b.circ")
    res = run("equiv", a, b, "--max-input-bits", "8", "--trials", "200",
              "--seed", "7", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "equiv", "equivalent": True,
                          "method": "randomized", "comparisons": 200}


def test_equiv_randomized_default_trials(run, circ):
    a = circ("input x[15:0]\noutput z\nz = REDUCE_OR(x)\n", "a.circ")
    b = circ("input x[15:0]\noutput z\nz = NOT(REDUCE_AND(NOT(x)))\n", "b.circ")
    res = run("equiv", a, b, "--max-input-bits", "4", "--seed", "1", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["method"] == "randomized"
    assert obj["comparisons"] == 10000


def test_equiv_randomized_not_equivalent_reproducible(run, circ):
    a = circ("input x[15:0] y[15:0]\noutput z[15:0]\nz = XOR(x, y)\n", "a.circ")
    b = circ("input x[15:0] y[15:0]\noutput z[15:0]\nz = OR(x, y)\n", "b.circ")
    outs = []
    for _ in range(2):
        res = run("equiv", a, b, "--max-input-bits", "8", "--trials", "500",
                  "--seed", "42", "--json")
        assert res.code == 10, (res.stdout, res.stderr)
        outs.append(res.stdout)
    assert outs[0] == outs[1]
    obj = json.loads(outs[0])
    assert obj["equivalent"] is False
    assert obj["method"] == "randomized"
    assert 1 <= obj["comparisons"] <= 500
    cx = obj["counterexample"]
    av = eval_outputs(run, a, cx["inputs"])
    bv = eval_outputs(run, b, cx["inputs"])
    assert av != bv
    assert cx["a_outputs"][0]["value"] == av["z"]
    assert cx["b_outputs"][0]["value"] == bv["z"]


def test_equiv_input_name_mismatch(run, circ):
    a = circ(AND2, "a.circ")
    b = circ("input a c\noutput y\ny = AND(a, c)\n", "b.circ")
    res = run("equiv", a, b, "--max-input-bits", "16", "--json")
    assert_error(res, 3, "PortMismatchError", "equiv")


def test_equiv_input_range_mismatch(run, circ):
    a = circ("input a[3:0]\noutput y\ny = REDUCE_OR(a)\n", "a.circ")
    b = circ("input a[4:1]\noutput y\ny = REDUCE_OR(a)\n", "b.circ")
    res = run("equiv", a, b, "--max-input-bits", "16", "--json")
    assert_error(res, 3, "PortMismatchError", "equiv")


def test_equiv_output_mismatch_and_restriction(run, circ):
    a = circ("input a b\noutput y z\ny = AND(a, b)\nz = OR(a, b)\n", "a.circ")
    b = circ("input a b\noutput y w\ny = NOT(NAND(a, b))\nw = XOR(a, b)\n",
             "b.circ")
    res = run("equiv", a, b, "--max-input-bits", "16", "--json")
    assert_error(res, 3, "PortMismatchError", "equiv")
    res = run("equiv", a, b, "--max-input-bits", "16", "--outputs", "y",
              "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json()["equivalent"] is True
    assert res.json()["comparisons"] == 4


def test_equiv_outputs_restriction_ignores_differences(run, circ):
    a = circ("input a b\noutput y z\ny = AND(a, b)\nz = OR(a, b)\n", "a.circ")
    b = circ("input a b\noutput y z\ny = AND(b, a)\nz = XOR(a, b)\n", "b.circ")
    res = run("equiv", a, b, "--max-input-bits", "16", "--json")
    assert res.code == 10, (res.stdout, res.stderr)
    assert res.json()["counterexample"]["outputs_compared"] == ["y", "z"]
    res = run("equiv", a, b, "--max-input-bits", "16", "--outputs", "y",
              "--json")
    assert res.code == 0, (res.stdout, res.stderr)


def test_equiv_across_formats(run, circ, tmp_path):
    a = circ(ADDER, "a.circ")
    res = run("cone", a, "-o", "b.json", "--outputs", "sum,cout")
    assert res.code == 0, res.stderr
    res = run("equiv", a, "b.json", "--max-input-bits", "8", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json()["equivalent"] is True


# ====================================================================== seed

@pytest.mark.parametrize("bad", ["-1", "abc", "1.5"])
def test_seed_invalid(run, circ, bad):
    a = circ(AND2, "a.circ")
    res = run("equiv", a, a, "--max-input-bits", "4", "--seed", bad, "--json")
    assert_error(res, 1, "CliUsageError", "equiv")


def test_seed_accepted_by_other_commands(run, circ):
    a = circ(AND2, "a.circ")
    res = run("check", a, "--seed", "3", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    res = run("eval", a, "--set", "a=1", "--set", "b=1", "--seed", "0")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout == "y=1\n"
