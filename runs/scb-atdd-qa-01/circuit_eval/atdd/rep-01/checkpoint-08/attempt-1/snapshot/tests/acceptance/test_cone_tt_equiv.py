"""Part 7 acceptance tests: cone, truth-table, equiv, --seed."""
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

ADDER_BENCH = """INPUT(a)
INPUT(b)
INPUT(cin)
OUTPUT(sum)
OUTPUT(cout)
t1 = XOR(a, b)
sum = XOR(t1, cin)
t2 = AND(a, b)
t3 = AND(cin, t1)
cout = OR(t2, t3)
"""

AND2 = "input a b\noutput y\ny = AND(a, b)\n"
XOR2 = "input a b\noutput y\ny = XOR(a, b)\n"
OR2 = "input a b\noutput y\ny = OR(a, b)\n"
XOR2_EXPANDED = ("input a b\noutput y\nwire p q\n"
                 "p = AND(a, NOT(b))\nq = AND(NOT(a), b)\ny = OR(p, q)\n")


def sig(n, msb=0, lsb=0):
    return {"name": n, "msb": msb, "lsb": lsb}


def ok(r, command, code=0):
    assert r.code == code, (r.out, r.err)
    data = r.json()
    assert data["ok"] is True
    assert data["command"] == command
    return data


def err(r, command, code, etype):
    assert r.code == code, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["command"] == command
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype
    return data


def eval_outputs(run, name, values):
    args = []
    for k, v in values.items():
        args += ["--set", f"{k}={v}"]
    r = run("eval", name, *args, "--json")
    assert r.code == 0, (r.out, r.err)
    return {o["name"]: o["value"] for o in r.json()["outputs"]}


# ======================= cone =======================

SUM_CONE = """input a b cin
output sum
wire t1

t1 = XOR(a, b)
sum = XOR(cin, t1)
"""

COUT_CONE = """input a b cin
output cout
wire t1 t2 t3

t1 = XOR(a, b)
t2 = AND(a, b)
t3 = AND(cin, t1)
cout = OR(t2, t3)
"""


def read(tmp_path, name):
    return (tmp_path / name).read_text()


def test_cone_spec_example_sum(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    data = ok(run("cone", name, "-o", "sum_only.circ", "--outputs", "sum",
                  "--json"), "cone")
    assert data["out_path"] == "sum_only.circ"
    assert read(tmp_path, "sum_only.circ").rstrip("\n") == SUM_CONE.rstrip("\n")


def test_cone_success_envelope_exact(run, circ):
    name = circ(ADDER, "adder.circ")
    r = run("cone", name, "-o", "s.circ", "--outputs", "sum", "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json() == {"ok": True, "command": "cone", "out_path": "s.circ"}


def test_cone_without_json_exit_zero(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    r = run("cone", name, "-o", "s.circ", "--outputs", "sum")
    assert r.code == 0, (r.out, r.err)
    assert (tmp_path / "s.circ").exists()


def test_cone_cout_dependency_order(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    ok(run("cone", name, "-o", "c.circ", "--outputs", "cout", "--json"), "cone")
    assert read(tmp_path, "c.circ").rstrip("\n") == COUT_CONE.rstrip("\n")


def test_cone_both_outputs_sorted(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    ok(run("cone", name, "-o", "both.circ", "--outputs", "sum,cout", "--json"),
       "cone")
    text = read(tmp_path, "both.circ")
    lines = text.split("\n")
    assert lines[0] == "input a b cin"
    assert lines[1] == "output cout sum"
    assert lines[2] == "wire t1 t2 t3"
    assert lines[3] == ""
    body = [l for l in lines[4:] if l]
    # both a level-ordered and a name-priority topological order are valid
    assert body in (
        ["t1 = XOR(a, b)", "t2 = AND(a, b)", "sum = XOR(cin, t1)",
         "t3 = AND(cin, t1)", "cout = OR(t2, t3)"],
        ["t1 = XOR(a, b)", "sum = XOR(cin, t1)", "t2 = AND(a, b)",
         "t3 = AND(cin, t1)", "cout = OR(t2, t3)"],
    )


def test_cone_prunes_unused_inputs_and_omits_wire_line(run, circ, tmp_path):
    name = circ("input c b a\noutput z y\ny = AND(b, a)\nz = NOT(c)\n")
    ok(run("cone", name, "-o", "y.circ", "--outputs", "y", "--json"), "cone")
    text = read(tmp_path, "y.circ")
    assert text.rstrip("\n") == "input a b\noutput y\n\ny = AND(a, b)"
    assert "wire" not in text


def test_cone_flattens_nested_associative_ops(run, circ, tmp_path):
    src = ("input a b c d\noutput y z\n"
           "y = AND(d, AND(c, AND(b, a)))\n"
           "z = XOR(XOR(d, b), XOR(c, a))\n")
    name = circ(src)
    ok(run("cone", name, "-o", "o.circ", "--outputs", "y,z", "--json"), "cone")
    text = read(tmp_path, "o.circ")
    assert "y = AND(a, b, c, d)" in text
    assert "z = XOR(a, b, c, d)" in text


def test_cone_does_not_flatten_different_ops(run, circ, tmp_path):
    name = circ("input a b c\noutput y\ny = OR(c, AND(b, a))\n")
    ok(run("cone", name, "-o", "o.circ", "--outputs", "y", "--json"), "cone")
    text = read(tmp_path, "o.circ")
    assert "y = OR(AND(a, b), c)" in text


def test_cone_vector_literal_format(run, circ, tmp_path):
    name = circ("input a[3:0]\noutput y[3:0]\ny = AND(a, 4'b0011)\n")
    ok(run("cone", name, "-o", "o.circ", "--outputs", "y", "--json"), "cone")
    text = read(tmp_path, "o.circ")
    assert "y = AND(0b0011, a)" in text
    r = run("check", "o.circ", "--json")
    assert r.code == 0, (r.out, r.err)


def test_cone_concat_format(run, circ, tmp_path):
    name = circ("input a[3:0]\noutput y[3:0]\ny = {a[1:0], a[3:2]}\n")
    ok(run("cone", name, "-o", "o.circ", "--outputs", "y", "--json"), "cone")
    text = read(tmp_path, "o.circ")
    assert "y = {a[1:0], a[3:2]}" in text
    assert eval_outputs(run, "o.circ", {"a": "0b1101"}) == {"y": "0b0111"}


def test_cone_output_passes_check_and_is_equivalent(run, circ):
    name = circ(ADDER, "adder.circ")
    ok(run("cone", name, "-o", "c.circ", "--outputs", "cout", "--json"), "cone")
    r = run("check", "c.circ", "--json")
    assert r.code == 0, (r.out, r.err)
    for a, b, c in itertools.product("01", repeat=3):
        vals = {"a": a, "b": b, "cin": c}
        orig = eval_outputs(run, name, vals)
        cone = eval_outputs(run, "c.circ", vals)
        assert cone == {"cout": orig["cout"]}


def test_cone_deterministic_bytes(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    ok(run("cone", name, "-o", "a.circ", "--outputs", "sum,cout", "--json"), "cone")
    ok(run("cone", name, "-o", "b.circ", "--outputs", "cout,sum", "--json"), "cone")
    assert (tmp_path / "a.circ").read_bytes() == (tmp_path / "b.circ").read_bytes()


def test_cone_json_output_canonical(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    ok(run("cone", name, "-o", "s.json", "--outputs", "sum", "--json"), "cone")
    text = read(tmp_path, "s.json")
    pairs = json.loads(text, object_pairs_hook=lambda p: p)
    assert [k for k, _ in pairs] == ["format_version", "inputs", "outputs",
                                     "wires", "assignments"]
    data = json.loads(text)
    assert data == {
        "format_version": 1,
        "inputs": [sig("a"), sig("b"), sig("cin")],
        "outputs": [sig("sum")],
        "wires": [sig("t1")],
        "assignments": [{"lhs": "t1", "rhs": "XOR(a, b)"},
                        {"lhs": "sum", "rhs": "XOR(cin, t1)"}],
    }
    r = run("check", "s.json", "--json")
    assert r.code == 0, (r.out, r.err)


def test_cone_json_output_deterministic(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    ok(run("cone", name, "-o", "a.json", "--outputs", "cout", "--json"), "cone")
    ok(run("cone", name, "-o", "b.json", "--outputs", "cout", "--json"), "cone")
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()
    data = json.loads(read(tmp_path, "a.json"))
    assert [a["lhs"] for a in data["assignments"]] == ["t1", "t2", "t3", "cout"]
    assert data["wires"] == [sig("t1"), sig("t2"), sig("t3")]


def test_cone_out_format_overrides_extension(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    ok(run("cone", name, "-o", "out.txt", "--outputs", "sum",
           "--out-format", "json", "--json"), "cone")
    data = json.loads(read(tmp_path, "out.txt"))
    assert data["format_version"] == 1
    ok(run("cone", name, "-o", "out2.json", "--outputs", "sum",
           "--out-format", "circ", "--json"), "cone")
    assert read(tmp_path, "out2.json").rstrip("\n") == SUM_CONE.rstrip("\n")


def test_cone_unknown_extension(run, circ):
    name = circ(ADDER, "adder.circ")
    err(run("cone", name, "-o", "out.txt", "--outputs", "sum", "--json"),
        "cone", 1, "UnknownOutputFormatError")


def test_cone_bench_out_format_unsupported(run, circ):
    name = circ(ADDER, "adder.circ")
    err(run("cone", name, "-o", "out.circ", "--outputs", "sum",
            "--out-format", "bench", "--json"),
        "cone", 1, "UnsupportedFeatureError")


def test_cone_unknown_output_name(run, circ):
    name = circ(ADDER, "adder.circ")
    err(run("cone", name, "-o", "out.circ", "--outputs", "nope", "--json"),
        "cone", 3, "UndefinedNameError")


def test_cone_from_bench_input(run, circ, tmp_path):
    name = circ(ADDER_BENCH, "adder.bench")
    ok(run("cone", name, "-o", "s.circ", "--outputs", "sum", "--json"), "cone")
    assert read(tmp_path, "s.circ").rstrip("\n") == SUM_CONE.rstrip("\n")


def test_cone_vector_declarations_check(run, circ, tmp_path):
    src = ("input b[3:0] a[3:0] s\noutput y[3:0] z\nwire w[3:0]\n"
           "w = AND(a, b)\ny = MUX(s, w, a)\nz = REDUCE_OR(b)\n")
    name = circ(src)
    ok(run("cone", name, "-o", "o.circ", "--outputs", "y", "--json"), "cone")
    r = run("check", "o.circ", "--json")
    assert r.code == 0, (r.out, r.err)
    first = read(tmp_path, "o.circ").split("\n")
    assert first[0].split()[0] == "input"
    assert [t.split("[")[0] for t in first[0].split()[1:]] == ["a", "b", "s"]
    assert first[1].split() == ["output", "y[3:0]"]
    vals = {"a": "0b1100", "b": "0b1010", "s": "1"}
    assert eval_outputs(run, "o.circ", vals)["y"] == \
        eval_outputs(run, name, vals)["y"]


# ======================= truth-table =======================

def test_tt_spec_csv(run, circ):
    name = circ(AND2, "and2.circ")
    r = run("truth-table", name, "--max-input-bits", "16")
    assert r.code == 0, (r.out, r.err)
    assert r.out.strip().splitlines() == ["a,b,y", "0,0,0", "0,1,0", "1,0,0",
                                          "1,1,1"]


def test_tt_spec_json(run, circ):
    name = circ(AND2, "and2.circ")
    data = ok(run("truth-table", name, "--max-input-bits", "16", "--json"),
              "truth-table")
    assert data == {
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


def test_tt_columns_sorted_by_name(run, circ):
    name = circ("input z a\noutput q p\np = AND(z, a)\nq = OR(z, a)\n")
    r = run("truth-table", name, "--max-input-bits", "4")
    assert r.code == 0, (r.out, r.err)
    lines = r.out.strip().splitlines()
    assert lines[0] == "a,z,p,q"
    assert lines[1:] == ["0,0,0,0", "0,1,0,1", "1,0,0,1", "1,1,1,1"]


def test_tt_vector_inputs_row_order(run, circ):
    name = circ("input b a[1:0]\noutput y[1:0]\ny = XOR(a, {b, b})\n")
    data = ok(run("truth-table", name, "--max-input-bits", "3", "--json"),
              "truth-table")
    assert data["inputs"] == [sig("a", 1, 0), sig("b")]
    assert data["outputs"] == [sig("y", 1, 0)]
    rows = data["rows"]
    assert len(rows) == 8
    for i, row in enumerate(rows):
        a_val, b_val = i >> 1, i & 1
        a_str = row["inputs"]["a"]
        assert int(a_str, 0) == a_val
        assert row["inputs"]["b"] == str(b_val)
        expected = eval_outputs(run, name, {"a": a_str, "b": str(b_val)})
        assert row["outputs"] == expected
    assert rows[2]["inputs"] == {"a": "0b01", "b": "0"}


@pytest.mark.parametrize("radix", ["hex", "dec"])
def test_tt_radix(run, circ, radix):
    name = circ("input a[3:0]\noutput y[3:0]\ny = NOT(a)\n")
    data = ok(run("truth-table", name, "--max-input-bits", "4", "--radix", radix,
                  "--json"), "truth-table")
    assert data["radix"] == radix
    assert len(data["rows"]) == 16
    for i, row in enumerate(data["rows"]):
        if radix == "dec":
            assert row["inputs"]["a"] == str(i)
            assert row["outputs"]["y"] == str(15 - i)
        else:
            assert row["inputs"]["a"] == "0x%x" % i
            assert row["outputs"]["y"] == "0x%x" % (15 - i)


def test_tt_radix_dec_csv(run, circ):
    name = circ("input a[1:0]\noutput y[1:0]\ny = NOT(a)\n")
    r = run("truth-table", name, "--max-input-bits", "2", "--radix", "dec")
    assert r.code == 0, (r.out, r.err)
    assert r.out.strip().splitlines() == ["a,y", "0,3", "1,2", "2,1", "3,0"]


def test_tt_writes_csv_file(run, circ, tmp_path):
    name = circ(AND2, "and2.circ")
    r = run("truth-table", name, "--max-input-bits", "16", "-o", "tt.csv")
    assert r.code == 0, (r.out, r.err)
    assert r.out == ""
    assert read(tmp_path, "tt.csv").strip().splitlines() == [
        "a,b,y", "0,0,0", "0,1,0", "1,0,0", "1,1,1"]


def test_tt_limit_exceeded(run, circ):
    name = circ(ADDER, "adder.circ")
    err(run("truth-table", name, "--max-input-bits", "2", "--json"),
        "truth-table", 1, "InputLimitExceeded")


def test_tt_limit_counts_vector_bits(run, circ):
    name = circ("input a[3:0]\noutput y[3:0]\ny = NOT(a)\n")
    err(run("truth-table", name, "--max-input-bits", "3", "--json"),
        "truth-table", 1, "InputLimitExceeded")
    ok(run("truth-table", name, "--max-input-bits", "4", "--json"), "truth-table")


def test_tt_limit_equal_ok(run, circ):
    name = circ(ADDER, "adder.circ")
    data = ok(run("truth-table", name, "--max-input-bits", "3", "--json"),
              "truth-table")
    assert len(data["rows"]) == 8
    assert data["outputs"] == [sig("cout"), sig("sum")]
    for i, row in enumerate(data["rows"]):
        a, b, c = (i >> 2) & 1, (i >> 1) & 1, i & 1
        assert row["inputs"] == {"a": str(a), "b": str(b), "cin": str(c)}
        assert row["outputs"] == {"cout": str(int(a + b + c >= 2)),
                                  "sum": str((a + b + c) & 1)}


def test_tt_3val_unsupported(run, circ):
    name = circ(AND2, "and2.circ")
    err(run("truth-table", name, "--max-input-bits", "16", "--mode", "3val",
            "--json"), "truth-table", 1, "UnsupportedFeatureError")


def test_tt_bench_input(run, circ):
    name = circ(ADDER_BENCH, "adder.bench")
    r = run("truth-table", name, "--max-input-bits", "3")
    assert r.code == 0, (r.out, r.err)
    lines = r.out.strip().splitlines()
    assert lines[0] == "a,b,cin,cout,sum"
    assert lines[-1] == "1,1,1,1,1"
    assert len(lines) == 9


# ======================= equiv =======================

def test_equiv_spec_not_equivalent(run, circ):
    a = circ(XOR2, "xor.circ")
    b = circ(OR2, "or.circ")
    r = run("equiv", a, b, "--max-input-bits", "16", "--json")
    data = ok(r, "equiv", code=10)
    assert data["equivalent"] is False
    assert data["method"] == "exhaustive"
    assert data["comparisons"] == 4
    assert data["counterexample"] == {
        "inputs": [dict(sig("a"), value="1"), dict(sig("b"), value="1")],
        "outputs_compared": ["y"],
        "a_outputs": [dict(sig("y"), value="0")],
        "b_outputs": [dict(sig("y"), value="1")],
    }


def test_equiv_not_equivalent_text_exit(run, circ):
    a = circ(XOR2, "xor.circ")
    b = circ(OR2, "or.circ")
    r = run("equiv", a, b, "--max-input-bits", "16")
    assert r.code == 10, (r.out, r.err)


def test_equiv_equivalent_exhaustive(run, circ):
    a = circ(XOR2, "xor.circ")
    b = circ(XOR2_EXPANDED, "xor2.circ")
    data = ok(run("equiv", a, b, "--max-input-bits", "16", "--json"), "equiv")
    assert data == {"ok": True, "command": "equiv", "equivalent": True,
                    "method": "exhaustive", "comparisons": 4}


def test_equiv_equivalent_text_exit(run, circ):
    a = circ(XOR2, "xor.circ")
    b = circ(XOR2_EXPANDED, "xor2.circ")
    r = run("equiv", a, b, "--max-input-bits", "16")
    assert r.code == 0, (r.out, r.err)


def test_equiv_adder_vs_bench_8_comparisons(run, circ):
    a = circ(ADDER, "adder.circ")
    b = circ(ADDER_BENCH, "adder.bench")
    data = ok(run("equiv", a, b, "--max-input-bits", "3", "--json"), "equiv")
    assert data["equivalent"] is True
    assert data["method"] == "exhaustive"
    assert data["comparisons"] == 8


def test_equiv_first_counterexample_in_order(run, circ):
    a = circ(AND2, "and.circ")
    b = circ("input a b\noutput y\ny = a\n", "buf.circ")
    data = ok(run("equiv", a, b, "--max-input-bits", "16", "--json"), "equiv",
              code=10)
    # rows: 00 (0 vs 0), 01 (0 vs 0), 10 (0 vs 1) -> differs at 3rd
    assert data["comparisons"] == 3
    ce = data["counterexample"]
    assert ce["inputs"] == [dict(sig("a"), value="1"), dict(sig("b"), value="0")]
    assert ce["a_outputs"] == [dict(sig("y"), value="0")]
    assert ce["b_outputs"] == [dict(sig("y"), value="1")]


def test_equiv_vector_counterexample_binary_values(run, circ):
    a = circ("input a[3:0]\noutput y[3:0]\ny = NOT(a)\n", "a.circ")
    b = circ("input a[3:0]\noutput y[3:0]\ny = XOR(a, 4'b1110)\n", "b.circ")
    data = ok(run("equiv", a, b, "--max-input-bits", "8", "--json"), "equiv",
              code=10)
    # NOT(a) == XOR(a,1111); they differ for every a in bit 0 -> first row
    assert data["comparisons"] == 1
    ce = data["counterexample"]
    assert ce["inputs"] == [dict(sig("a", 3, 0), value="0b0000")]
    assert ce["a_outputs"] == [dict(sig("y", 3, 0), value="0b1111")]
    assert ce["b_outputs"] == [dict(sig("y", 3, 0), value="0b1110")]


def test_equiv_input_name_mismatch(run, circ):
    a = circ(XOR2, "a.circ")
    b = circ("input a c\noutput y\ny = XOR(a, c)\n", "b.circ")
    err(run("equiv", a, b, "--max-input-bits", "16", "--json"),
        "equiv", 3, "PortMismatchError")


def test_equiv_input_width_mismatch(run, circ):
    a = circ("input a[1:0]\noutput y\ny = REDUCE_OR(a)\n", "a.circ")
    b = circ("input a[2:0]\noutput y\ny = REDUCE_OR(a)\n", "b.circ")
    err(run("equiv", a, b, "--max-input-bits", "16", "--json"),
        "equiv", 3, "PortMismatchError")


def test_equiv_input_range_mismatch(run, circ):
    a = circ("input a[1:0]\noutput y\ny = REDUCE_OR(a)\n", "a.circ")
    b = circ("input a[2:1]\noutput y\ny = REDUCE_OR(a)\n", "b.circ")
    err(run("equiv", a, b, "--max-input-bits", "16", "--json"),
        "equiv", 3, "PortMismatchError")


def test_equiv_output_mismatch(run, circ):
    a = circ("input a b\noutput y z\ny = AND(a, b)\nz = OR(a, b)\n", "a.circ")
    b = circ(AND2, "b.circ")
    err(run("equiv", a, b, "--max-input-bits", "16", "--json"),
        "equiv", 3, "PortMismatchError")


def test_equiv_outputs_restricts_comparison(run, circ):
    a = circ("input a b\noutput y z\ny = AND(a, b)\nz = OR(a, b)\n", "a.circ")
    b = circ(AND2, "b.circ")
    data = ok(run("equiv", a, b, "--max-input-bits", "16", "--outputs", "y",
                  "--json"), "equiv")
    assert data["equivalent"] is True
    assert data["comparisons"] == 4


def test_equiv_outputs_ignores_differing_output(run, circ):
    a = circ("input a b\noutput y z\ny = AND(a, b)\nz = OR(a, b)\n", "a.circ")
    b = circ("input a b\noutput y z\ny = AND(a, b)\nz = XOR(a, b)\n", "b.circ")
    r = run("equiv", a, b, "--max-input-bits", "16", "--json")
    data = ok(r, "equiv", code=10)
    assert data["counterexample"]["outputs_compared"] == ["y", "z"]
    data = ok(run("equiv", a, b, "--max-input-bits", "16", "--outputs", "y",
                  "--json"), "equiv")
    assert data["equivalent"] is True
    data = ok(run("equiv", a, b, "--max-input-bits", "16", "--outputs", "z",
                  "--json"), "equiv", code=10)
    assert data["counterexample"]["outputs_compared"] == ["z"]


def test_equiv_randomized_equivalent_exact_trials(run, circ):
    a = circ(ADDER, "adder.circ")
    b = circ(ADDER_BENCH, "adder.bench")
    data = ok(run("equiv", a, b, "--max-input-bits", "2", "--trials", "50",
                  "--seed", "7", "--json"), "equiv")
    assert data == {"ok": True, "command": "equiv", "equivalent": True,
                    "method": "randomized", "comparisons": 50}


def test_equiv_randomized_default_trials(run, circ):
    a = circ(XOR2, "xor.circ")
    b = circ(XOR2_EXPANDED, "xor2.circ")
    data = ok(run("equiv", a, b, "--max-input-bits", "1", "--seed", "1",
                  "--json"), "equiv")
    assert data["method"] == "randomized"
    assert data["comparisons"] == 10000


WIDE_A = "input a[15:0] b[15:0]\noutput y[15:0]\ny = AND(a, b)\n"
WIDE_B = ("input a[15:0] b[15:0]\noutput y[15:0]\n"
          "y = AND(a, b, {15'b111111111111111, NOT(REDUCE_AND({a[3:0], b[3:0]}))})\n")


def test_equiv_randomized_not_equivalent_counterexample_valid(run, circ):
    # Differ only when a[3:0]=b[3:0]=1111 and a[0]&b[0]=1: prob 1/256
    a = circ(WIDE_A, "a.circ")
    b = circ(WIDE_B, "b.circ")
    r = run("equiv", a, b, "--max-input-bits", "4", "--trials", "20000",
            "--seed", "3", "--json")
    data = ok(r, "equiv", code=10)
    assert data["method"] == "randomized"
    assert 1 <= data["comparisons"] <= 20000
    ce = data["counterexample"]
    assert [i["name"] for i in ce["inputs"]] == ["a", "b"]
    vals = {i["name"]: i["value"] for i in ce["inputs"]}
    ya = eval_outputs(run, a, vals)["y"]
    yb = eval_outputs(run, b, vals)["y"]
    assert ya != yb
    assert ce["a_outputs"] == [dict(sig("y", 15, 0), value=ya)]
    assert ce["b_outputs"] == [dict(sig("y", 15, 0), value=yb)]


def test_equiv_seed_reproducible(run, circ):
    a = circ(WIDE_A, "a.circ")
    b = circ(WIDE_B, "b.circ")
    args = ("equiv", a, b, "--max-input-bits", "4", "--trials", "20000",
            "--seed", "42", "--json")
    r1 = run(*args)
    r2 = run(*args)
    assert r1.code == r2.code == 10
    assert r1.out == r2.out


def test_equiv_counterexample_usable_with_eval(run, circ):
    a = circ(XOR2, "xor.circ")
    b = circ(OR2, "or.circ")
    data = ok(run("equiv", a, b, "--max-input-bits", "16", "--json"), "equiv",
              code=10)
    vals = {i["name"]: i["value"] for i in data["counterexample"]["inputs"]}
    assert eval_outputs(run, a, vals) == {"y": "0"}
    assert eval_outputs(run, b, vals) == {"y": "1"}


# ======================= --seed =======================

@pytest.mark.parametrize("seed", ["-1", "abc", "1.5"])
def test_invalid_seed_equiv(run, circ, seed):
    a = circ(XOR2, "xor.circ")
    b = circ(OR2, "or.circ")
    err(run("equiv", a, b, "--max-input-bits", "16", "--seed", seed, "--json"),
        "equiv", 1, "CliUsageError")


def test_seed_accepted_by_check(run, circ):
    name = circ(AND2)
    r = run("check", name, "--seed", "5", "--json")
    assert r.code == 0, (r.out, r.err)


def test_seed_accepted_by_eval(run, circ):
    name = circ(AND2)
    r = run("eval", name, "--set", "a=1", "--set", "b=1", "--seed", "0", "--json")
    assert r.code == 0, (r.out, r.err)
    assert {o["name"]: o["value"] for o in r.json()["outputs"]} == {"y": "1"}


def test_invalid_seed_check(run, circ):
    name = circ(AND2)
    err(run("check", name, "--seed", "-3", "--json"), "check", 1, "CliUsageError")
