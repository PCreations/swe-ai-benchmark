"""Additional opt tests (BENCH lowering, renaming, usage errors)."""
import re

from test_opt import MESSY, assert_correct, do_opt


def test_opt_bench_compact_names_all_internal_gates(run, circ, tmp_path):
    src = circ(MESSY, "messy.circ")
    do_opt(run, src, "o.bench", "--rename", "compact")
    lines = (tmp_path / "o.bench").read_text().splitlines()
    outs = {"q", "w", "y", "z"}
    lhs = [l.split(" = ")[0] for l in lines if " = " in l]
    internal = [n for n in lhs if n not in outs]
    assert internal == ["n%d" % i for i in range(len(internal))]
    for l in lines:
        if " = " in l:
            assert re.match(r"^\w+ = [A-Z]+\([^ ()]*\)$", l), l
    assert_correct(run, src, "o.bench")


def test_opt_bench_constant_outputs(run, circ, tmp_path):
    src = circ("input a\noutput y z\ny = AND(a, NOT(a))\nz = OR(a, NOT(a))\n",
               "k.circ")
    do_opt(run, src, "k.bench")
    assert_correct(run, src, "k.bench")


def test_opt_verify_requires_max_input_bits(run, circ):
    src = circ(MESSY, "messy.circ")
    res = run("opt", src, "-o", "o.circ", "--verify", "--json")
    assert res.code == 1
    assert res.json()["error"]["type"] == "CliUsageError"


def test_opt_output_alias_absorbs_wire(run, circ, tmp_path):
    src = circ("input a b\noutput y\nwire t\nt = AND(a, b)\ny = t\n", "al.circ")
    do_opt(run, src, "o.circ")
    assert_correct(run, src, "o.circ")
    text = (tmp_path / "o.circ").read_text()
    assert "wire" not in text
    assert "y = AND(a, b)" in text
