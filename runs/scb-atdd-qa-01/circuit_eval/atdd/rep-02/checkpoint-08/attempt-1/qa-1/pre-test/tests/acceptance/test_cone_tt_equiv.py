"""Part 7 acceptance tests: cone, truth-table, equiv, --seed."""
import itertools
import json

import pytest


def sig(n, msb=0, lsb=0):
    return {"name": n, "msb": msb, "lsb": lsb}


def assert_error(res, code, etype):
    assert res.code == code, (res.stdout, res.stderr)
    data = json.loads(res.stdout)
    assert data["ok"] is False
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype
    assert isinstance(data["error"]["message"], str) and data["error"]["message"]
    return data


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
OR2 = "input a b\noutput y\ny = OR(a, b)\n"
XOR2 = "input a b\noutput y\ny = XOR(a, b)\n"
XOR2_ALT = "input a b\noutput y\nwire n1 n2\nn1 = AND(a, NOT(b))\nn2 = AND(NOT(a), b)\ny = OR(n1, n2)\n"


def ordered_keys(text):
    return json.loads(text, object_pairs_hook=lambda pairs: [k for k, _ in pairs])


# ================================================================ cone

def test_cone_spec_example(run, tmp_path):
    res = run("cone", "adder.circ", "-o", "sum_only.circ", "--outputs", "sum",
              files={"adder.circ": ADDER})
    assert res.code == 0, (res.stdout, res.stderr)
    text = (tmp_path / "sum_only.circ").read_text()
    expected = ("input a b cin\noutput sum\nwire t1\n\n"
                "t1 = XOR(a, b)\nsum = XOR(cin, t1)\n")
    assert text.rstrip("\n") == expected.rstrip("\n")


def test_cone_json_success_output(run, tmp_path):
    res = run("cone", "adder.circ", "-o", "sum_only.circ", "--outputs", "sum",
              "--json", files={"adder.circ": ADDER})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "cone", "out_path": "sum_only.circ"}


def test_cone_prunes_unused_inputs_and_no_wire_line(run, tmp_path):
    src = "input c b a\noutput z y\ny = AND(b, a)\nz = NOT(c)\n"
    res = run("cone", "c.circ", "-o", "out.circ", "--outputs", "y",
              files={"c.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    text = (tmp_path / "out.circ").read_text()
    assert text.rstrip("\n") == "input a b\noutput y\n\ny = AND(a, b)"


def test_cone_flattens_associative_and_sorts(run, tmp_path):
    src = "input a b c d\noutput y\ny = AND(AND(d, c), AND(b, a))\n"
    res = run("cone", "c.circ", "-o", "out.circ", "--outputs", "y",
              files={"c.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    text = (tmp_path / "out.circ").read_text()
    assert text.rstrip("\n") == "input a b c d\noutput y\n\ny = AND(a, b, c, d)"


def test_cone_flatten_xor_or(run, tmp_path):
    src = ("input a b c\noutput x o\n"
           "x = XOR(c, XOR(b, a))\no = OR(OR(c, b), a)\n")
    res = run("cone", "c.circ", "-o", "out.circ", "--outputs", "x,o",
              files={"c.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    text = (tmp_path / "out.circ").read_text()
    assert text.rstrip("\n") == ("input a b c\noutput o x\n\n"
                                 "o = OR(a, b, c)\nx = XOR(a, b, c)")


def test_cone_vector_literal_and_concat(run, tmp_path):
    src = ("input a[3:0] b\noutput y[3:0] z[1:0]\n"
           "y = XOR(a, 0b0011)\nz = {b, a[0]}\n")
    res = run("cone", "c.circ", "-o", "out.circ", "--outputs", "y,z",
              files={"c.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    text = (tmp_path / "out.circ").read_text()
    assert "input a[3:0] b\n" in text
    assert "output y[3:0] z[1:0]\n" in text
    assert "y = XOR(0b0011, a)" in text
    assert "z = {b, a[0]}" in text


def test_cone_deterministic(run, tmp_path):
    src = ("input z1 a2 m\noutput q p\nwire w2 w1\n"
           "w2 = OR(m, a2)\nw1 = AND(z1, w2)\np = XOR(w1, w2)\nq = NOT(w1)\n")
    r1 = run("cone", "c.circ", "-o", "o1.circ", "--outputs", "p,q",
             files={"c.circ": src})
    r2 = run("cone", "c.circ", "-o", "o2.circ", "--outputs", "q,p")
    assert r1.code == 0 and r2.code == 0, (r1.stderr, r2.stderr)
    b1 = (tmp_path / "o1.circ").read_bytes()
    assert b1 == (tmp_path / "o2.circ").read_bytes()
    lines = b1.decode().splitlines()
    assert lines[0] == "input a2 m z1"
    assert lines[1] == "output p q"
    assert lines[2] == "wire w1 w2"
    assert lines[3] == ""
    body = lines[4:]
    assert body == ["w2 = OR(a2, m)", "w1 = AND(w2, z1)",
                    "p = XOR(w1, w2)", "q = NOT(w1)"]


def test_cone_output_passes_check_and_preserves_function(run, tmp_path):
    res = run("cone", "adder.circ", "-o", "co.circ", "--outputs", "cout",
              files={"adder.circ": ADDER})
    assert res.code == 0, (res.stdout, res.stderr)
    chk = run("check", "co.circ", "--json")
    assert chk.code == 0, chk.stdout
    data = chk.json()
    assert data["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert data["outputs"] == [sig("cout")]
    for a, b, c in itertools.product("01", repeat=3):
        e = run("eval", "co.circ", "--set", f"a={a}", "--set", f"b={b}",
                "--set", f"cin={c}")
        assert e.code == 0, e.stderr
        expected = "1" if int(a) + int(b) + int(c) >= 2 else "0"
        assert e.stdout == f"cout={expected}\n"


def test_cone_json_output(run, tmp_path):
    res = run("cone", "adder.circ", "-o", "s.json", "--outputs", "sum",
              files={"adder.circ": ADDER})
    assert res.code == 0, (res.stdout, res.stderr)
    text = (tmp_path / "s.json").read_text()
    assert ordered_keys(text) == ["format_version", "inputs", "outputs",
                                  "wires", "assignments"]
    doc = json.loads(text)
    assert doc["format_version"] == 1
    assert doc["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert doc["outputs"] == [sig("sum")]
    assert doc["wires"] == [sig("t1")]
    assert doc["assignments"] == [{"lhs": "t1", "rhs": "XOR(a, b)"},
                                  {"lhs": "sum", "rhs": "XOR(cin, t1)"}]
    chk = run("check", "s.json")
    assert chk.code == 0, chk.stderr


def test_cone_json_deterministic(run, tmp_path):
    r1 = run("cone", "adder.circ", "-o", "a.json", "--outputs", "sum,cout",
             files={"adder.circ": ADDER})
    r2 = run("cone", "adder.circ", "-o", "b.json", "--outputs", "sum,cout")
    assert r1.code == 0 and r2.code == 0
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()


def test_cone_out_format_overrides_extension(run, tmp_path):
    res = run("cone", "adder.circ", "-o", "out.txt", "--outputs", "sum",
              "--out-format", "json", files={"adder.circ": ADDER})
    assert res.code == 0, (res.stdout, res.stderr)
    doc = json.loads((tmp_path / "out.txt").read_text())
    assert doc["outputs"] == [sig("sum")]


def test_cone_from_json_input(run, tmp_path):
    run("cone", "adder.circ", "-o", "full.json", "--outputs", "sum,cout",
        files={"adder.circ": ADDER})
    res = run("cone", "full.json", "-o", "s.circ", "--outputs", "sum")
    assert res.code == 0, (res.stdout, res.stderr)
    text = (tmp_path / "s.circ").read_text()
    assert text.rstrip("\n") == ("input a b cin\noutput sum\nwire t1\n\n"
                                 "t1 = XOR(a, b)\nsum = XOR(cin, t1)")


def test_cone_unknown_extension(run):
    res = run("cone", "adder.circ", "-o", "out.txt", "--outputs", "sum",
              "--json", files={"adder.circ": ADDER})
    assert_error(res, 1, "UnknownOutputFormatError")


def test_cone_bench_output_unsupported(run):
    res = run("cone", "adder.circ", "-o", "out.bench", "--outputs", "sum",
              "--out-format", "bench", "--json", files={"adder.circ": ADDER})
    assert_error(res, 1, "UnsupportedFeatureError")


def test_cone_unknown_output(run):
    res = run("cone", "adder.circ", "-o", "out.circ", "--outputs", "nope",
              "--json", files={"adder.circ": ADDER})
    assert_error(res, 3, "UndefinedNameError")


def test_cone_unknown_output_plain(run):
    res = run("cone", "adder.circ", "-o", "out.circ", "--outputs", "nope",
              files={"adder.circ": ADDER})
    assert res.code == 3
    assert "UndefinedNameError" in res.stderr


# ================================================================ truth-table

def test_tt_spec_example(run):
    res = run("truth-table", "and2.circ", "--max-input-bits", "16",
              files={"and2.circ": AND2})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout.splitlines() == ["a,b,y", "0,0,0", "0,1,0", "1,0,0", "1,1,1"]


def test_tt_json(run):
    res = run("truth-table", "and2.circ", "--max-input-bits", "16", "--json",
              files={"and2.circ": AND2})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {
        "ok": True,
        "command": "truth-table",
        "radix": "bin",
        "inputs": [sig("a"), sig("b")],
        "outputs": [sig("y")],
        "rows": [
            {"inputs": {"a": "0", "b": "0"}, "outputs": {"y": "0"}},
            {"inputs": {"a": "0", "b": "1"}, "outputs": {"y": "0"}},
            {"inputs": {"a": "1", "b": "0"}, "outputs": {"y": "0"}},
            {"inputs": {"a": "1", "b": "1"}, "outputs": {"y": "1"}},
        ],
    }


def test_tt_columns_sorted_by_name(run):
    src = "input b a\noutput z y\ny = AND(a, b)\nz = OR(a, b)\n"
    res = run("truth-table", "c.circ", "--max-input-bits", "4",
              files={"c.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout.splitlines() == ["a,b,y,z", "0,0,0,0", "0,1,0,1",
                                       "1,0,0,1", "1,1,1,1"]


def test_tt_vector_dec(run):
    src = "input s a[1:0]\noutput y[1:0]\ny = MUX(s, a, NOT(a))\n"
    res = run("truth-table", "c.circ", "--max-input-bits", "3", "--radix", "dec",
              files={"c.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    lines = res.stdout.splitlines()
    assert lines[0] == "a,s,y"
    assert len(lines) == 9
    # a is the most significant part of the enumeration counter
    rows = [l.split(",") for l in lines[1:]]
    assert [(r[0], r[1]) for r in rows] == [
        (str(a), str(s)) for a in range(4) for s in range(2)]
    for a_s, s_s, y_s in rows:
        a, s = int(a_s), int(s_s)
        assert int(y_s) in (a, (~a) & 3)


def test_tt_vector_bin_and_hex(run):
    src = "input a[1:0]\noutput y[1:0]\ny = a\n"
    res = run("truth-table", "c.circ", "--max-input-bits", "2",
              files={"c.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout.splitlines() == ["a,y", "0b00,0b00", "0b01,0b01",
                                       "0b10,0b10", "0b11,0b11"]
    res = run("truth-table", "c.circ", "--max-input-bits", "2", "--radix", "hex",
              "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    data = res.json()
    assert data["radix"] == "hex"
    assert data["inputs"] == [sig("a", 1, 0)]
    assert [r["inputs"]["a"] for r in data["rows"]] == ["0x0", "0x1", "0x2", "0x3"]
    assert [r["outputs"]["y"] for r in data["rows"]] == ["0x0", "0x1", "0x2", "0x3"]


def test_tt_output_file(run, tmp_path):
    res = run("truth-table", "and2.circ", "--max-input-bits", "16", "-o", "tt.csv",
              files={"and2.circ": AND2})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout == ""
    assert (tmp_path / "tt.csv").read_text().splitlines() == [
        "a,b,y", "0,0,0", "0,1,0", "1,0,0", "1,1,1"]


def test_tt_input_limit_exceeded(run):
    src = "input a[3:0] b\noutput y\ny = b\n"
    res = run("truth-table", "c.circ", "--max-input-bits", "4", "--json",
              files={"c.circ": src})
    assert_error(res, 1, "InputLimitExceeded")


def test_tt_input_limit_exact_ok(run):
    src = "input a[3:0] b\noutput y\ny = b\n"
    res = run("truth-table", "c.circ", "--max-input-bits", "5",
              files={"c.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    assert len(res.stdout.splitlines()) == 33


def test_tt_3val_unsupported(run):
    res = run("truth-table", "and2.circ", "--max-input-bits", "16", "--mode", "3val",
              "--json", files={"and2.circ": AND2})
    assert_error(res, 1, "UnsupportedFeatureError")


# ================================================================ equiv

def test_equiv_spec_not_equivalent(run):
    res = run("equiv", "xor.circ", "or.circ", "--max-input-bits", "16", "--json",
              files={"xor.circ": XOR2, "or.circ": OR2})
    assert res.code == 10, (res.stdout, res.stderr)
    data = res.json()
    assert data["ok"] is True
    assert data["command"] == "equiv"
    assert data["equivalent"] is False
    assert data["method"] == "exhaustive"
    assert data["comparisons"] == 4
    assert data["counterexample"] == {
        "inputs": [dict(sig("a"), value="1"), dict(sig("b"), value="1")],
        "outputs_compared": ["y"],
        "a_outputs": [dict(sig("y"), value="0")],
        "b_outputs": [dict(sig("y"), value="1")],
    }


def test_equiv_not_equivalent_plain_exit(run):
    res = run("equiv", "xor.circ", "or.circ", "--max-input-bits", "16",
              files={"xor.circ": XOR2, "or.circ": OR2})
    assert res.code == 10


def test_equiv_equivalent_exhaustive(run):
    res = run("equiv", "x1.circ", "x2.circ", "--max-input-bits", "16", "--json",
              files={"x1.circ": XOR2, "x2.circ": XOR2_ALT})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "equiv", "equivalent": True,
                          "method": "exhaustive", "comparisons": 4}


def test_equiv_equivalent_plain_exit(run):
    res = run("equiv", "x1.circ", "x2.circ", "--max-input-bits", "16",
              files={"x1.circ": XOR2, "x2.circ": XOR2_ALT})
    assert res.code == 0, (res.stdout, res.stderr)


def test_equiv_adder_exhaustive_count(run):
    alt = ("input cin b a\noutput cout sum\n"
           "sum = XOR(a, XOR(b, cin))\n"
           "cout = OR(AND(a, b), AND(a, cin), AND(b, cin))\n")
    res = run("equiv", "a.circ", "b.circ", "--max-input-bits", "3", "--json",
              files={"a.circ": ADDER, "b.circ": alt})
    assert res.code == 0, (res.stdout, res.stderr)
    data = res.json()
    assert data["equivalent"] is True
    assert data["method"] == "exhaustive"
    assert data["comparisons"] == 8


VEC_A = "input a[11:0] b[11:0]\noutput y[11:0]\ny = XOR(a, b)\n"
VEC_B = ("input a[11:0] b[11:0]\noutput y[11:0]\n"
         "y = OR(AND(a, NOT(b)), AND(NOT(a), b))\n")
VEC_C = "input a[11:0] b[11:0]\noutput y[11:0]\ny = OR(a, b)\n"


def test_equiv_randomized_equivalent(run):
    res = run("equiv", "a.circ", "b.circ", "--max-input-bits", "8",
              "--trials", "200", "--seed", "7", "--json",
              files={"a.circ": VEC_A, "b.circ": VEC_B})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "equiv", "equivalent": True,
                          "method": "randomized", "comparisons": 200}


def test_equiv_randomized_default_trials(run):
    res = run("equiv", "a.circ", "b.circ", "--max-input-bits", "8", "--json",
              files={"a.circ": VEC_A, "b.circ": VEC_B})
    assert res.code == 0, (res.stdout, res.stderr)
    data = res.json()
    assert data["method"] == "randomized"
    assert data["comparisons"] == 10000


def _bits(v):
    if v.startswith("0b"):
        return int(v[2:], 2)
    return int(v, 2)


def test_equiv_randomized_counterexample_reproducible(run):
    files = {"a.circ": VEC_A, "c.circ": VEC_C}
    r1 = run("equiv", "a.circ", "c.circ", "--max-input-bits", "8",
             "--trials", "500", "--seed", "42", "--json", files=files)
    r2 = run("equiv", "a.circ", "c.circ", "--max-input-bits", "8",
             "--trials", "500", "--seed", "42", "--json")
    assert r1.code == 10, (r1.stdout, r1.stderr)
    assert r1.stdout == r2.stdout
    data = r1.json()
    assert data["equivalent"] is False
    assert data["method"] == "randomized"
    assert 1 <= data["comparisons"] <= 500
    cex = data["counterexample"]
    assert [i["name"] for i in cex["inputs"]] == ["a", "b"]
    assert all(i["msb"] == 11 and i["lsb"] == 0 for i in cex["inputs"])
    vals = {i["name"]: _bits(i["value"]) for i in cex["inputs"]}
    assert vals["a"] & vals["b"] != 0
    assert cex["outputs_compared"] == ["y"]
    ya = _bits(cex["a_outputs"][0]["value"])
    yb = _bits(cex["b_outputs"][0]["value"])
    assert ya == vals["a"] ^ vals["b"]
    assert yb == vals["a"] | vals["b"]
    # counterexample values usable directly with eval --set
    e = run("eval", "a.circ", "--json",
            *[x for i in cex["inputs"] for x in ("--set", f"{i['name']}={i['value']}")])
    assert e.code == 0, (e.stdout, e.stderr)
    assert e.json()["outputs"][0]["value"] == cex["a_outputs"][0]["value"]


def test_equiv_input_mismatch_names(run):
    other = "input a c\noutput y\ny = XOR(a, c)\n"
    res = run("equiv", "x.circ", "o.circ", "--max-input-bits", "16", "--json",
              files={"x.circ": XOR2, "o.circ": other})
    assert_error(res, 3, "PortMismatchError")


def test_equiv_input_mismatch_width(run):
    a = "input a[3:0]\noutput y\ny = a[0]\n"
    b = "input a[4:1]\noutput y\ny = a[1]\n"
    res = run("equiv", "a.circ", "b.circ", "--max-input-bits", "16", "--json",
              files={"a.circ": a, "b.circ": b})
    assert_error(res, 3, "PortMismatchError")


def test_equiv_output_mismatch(run):
    other = "input a b\noutput y z\ny = XOR(a, b)\nz = a\n"
    res = run("equiv", "x.circ", "o.circ", "--max-input-bits", "16", "--json",
              files={"x.circ": XOR2, "o.circ": other})
    assert_error(res, 3, "PortMismatchError")


def test_equiv_outputs_restrict(run):
    a = "input a b\noutput y z\ny = XOR(a, b)\nz = a\n"
    b = "input a b\noutput y w\ny = OR(AND(a, NOT(b)), AND(NOT(a), b))\nw = b\n"
    res = run("equiv", "a.circ", "b.circ", "--max-input-bits", "16",
              "--outputs", "y", "--json", files={"a.circ": a, "b.circ": b})
    assert res.code == 0, (res.stdout, res.stderr)
    data = res.json()
    assert data["equivalent"] is True
    assert data["comparisons"] == 4


def test_equiv_outputs_restrict_counterexample(run):
    a = "input a b\noutput y z\ny = AND(a, b)\nz = a\n"
    b = "input a b\noutput y z\ny = AND(a, b)\nz = b\n"
    res = run("equiv", "a.circ", "b.circ", "--max-input-bits", "16",
              "--outputs", "z", "--json", files={"a.circ": a, "b.circ": b})
    assert res.code == 10, (res.stdout, res.stderr)
    cex = res.json()["counterexample"]
    assert cex["outputs_compared"] == ["z"]
    vals = {i["name"]: i["value"] for i in cex["inputs"]}
    assert vals["a"] != vals["b"]
    assert [o["name"] for o in cex["a_outputs"]] == ["z"]
    assert cex["a_outputs"][0]["value"] == vals["a"]
    assert cex["b_outputs"][0]["value"] == vals["b"]


def test_equiv_outputs_unknown_in_one(run):
    a = "input a b\noutput y z\ny = XOR(a, b)\nz = a\n"
    b = "input a b\noutput y w\ny = XOR(a, b)\nw = b\n"
    res = run("equiv", "a.circ", "b.circ", "--max-input-bits", "16",
              "--outputs", "z", "--json", files={"a.circ": a, "b.circ": b})
    assert res.code == 3, (res.stdout, res.stderr)
    assert res.json()["ok"] is False


# ================================================================ --seed

def test_seed_accepted_by_check(run):
    res = run("check", "x.circ", "--seed", "3", files={"x.circ": XOR2})
    assert res.code == 0, (res.stdout, res.stderr)


def test_seed_accepted_by_eval(run):
    res = run("eval", "x.circ", "--seed", "0", "--set", "a=1", "--set", "b=0",
              files={"x.circ": XOR2})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout == "y=1\n"


@pytest.mark.parametrize("bad", ["-1", "abc", "1.5"])
def test_seed_invalid(run, bad):
    res = run("equiv", "x.circ", "x.circ", "--max-input-bits", "16",
              "--seed", bad, "--json", files={"x.circ": XOR2})
    assert_error(res, 1, "CliUsageError")
