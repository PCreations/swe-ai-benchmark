"""Part 6 acceptance tests: stats, lint and dot analysis commands."""
import json
import re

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


def sig(n, msb=0, lsb=0):
    return {"name": n, "msb": msb, "lsb": lsb}


ADDER_JSON = {
    "format_version": 1,
    "inputs": [sig("a"), sig("b"), sig("cin")],
    "outputs": [sig("cout"), sig("sum")],
    "wires": [sig("t1"), sig("t2"), sig("t3")],
    "assignments": [
        {"lhs": "t1", "rhs": "XOR(a, b)"},
        {"lhs": "sum", "rhs": "XOR(t1, cin)"},
        {"lhs": "t2", "rhs": "AND(a, b)"},
        {"lhs": "t3", "rhs": "AND(cin, t1)"},
        {"lhs": "cout", "rhs": "OR(t2, t3)"},
    ],
}

SPEC_HIST_KEYS = ["AND", "BUF", "CONCAT", "EQ", "MUX", "NAND", "NOR", "NOT",
                  "OR", "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "XOR", "XNOR"]


def ok(res, command):
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is True
    assert obj["command"] == command
    return obj


def err(res, code, etype, command):
    assert res.code == code, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is False
    assert obj["command"] == command
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype
    return obj


def hist_check(hist, expected):
    for k in SPEC_HIST_KEYS:
        assert k in hist, k
    for k, v in hist.items():
        assert v == expected.get(k, 0), (k, hist)


# ================================================================ stats

def test_stats_adder_spec_example(run, circ):
    obj = ok(run("stats", circ(ADDER, "adder.circ"), "--json"), "stats")
    assert obj["inputs_count"] == 3
    assert obj["outputs_count"] == 2
    assert obj["wires_count"] == 3
    assert obj["assignments_count"] == 5
    assert obj["edges_count"] == 10
    assert obj["depth"] == 3
    hist_check(obj["op_histogram"], {"AND": 2, "OR": 1, "XOR": 2})


def test_stats_text_mode_exit_zero(run, circ):
    res = run("stats", circ(ADDER, "adder.circ"))
    assert res.code == 0
    assert res.stdout.strip()


@pytest.mark.parametrize("fmt", ["bench", "json"])
def test_stats_other_formats(run, tmp_path, fmt):
    p = tmp_path / ("adder." + fmt)
    p.write_text(ADDER_BENCH if fmt == "bench" else json.dumps(ADDER_JSON))
    obj = ok(run("stats", p.name, "--json"), "stats")
    assert obj["inputs_count"] == 3
    assert obj["outputs_count"] == 2
    assert obj["assignments_count"] == 5
    assert obj["edges_count"] == 10
    assert obj["depth"] == 3
    hist_check(obj["op_histogram"], {"AND": 2, "OR": 1, "XOR": 2})


def test_stats_explicit_format_flag(run, tmp_path):
    p = tmp_path / "adder.txt"
    p.write_text(ADDER_BENCH)
    obj = ok(run("stats", p.name, "--format", "bench", "--json"), "stats")
    assert obj["assignments_count"] == 5


def test_stats_duplicate_edges_counted(run, circ):
    obj = ok(run("stats", circ("input a\noutput y\ny = AND(a, a)\n"), "--json"),
             "stats")
    assert obj["edges_count"] == 2
    assert obj["depth"] == 1


def test_stats_nested_expression_deps(run, circ):
    text = "input a b c\noutput y\ny = OR(AND(a, b), NOT(c), a)\n"
    obj = ok(run("stats", circ(text), "--json"), "stats")
    assert obj["edges_count"] == 4
    assert obj["depth"] == 1
    hist_check(obj["op_histogram"], {"OR": 1})


def test_stats_vectors_and_categories(run, circ):
    text = ("input a[3:0] b[3:0] s\n"
            "output y[3:0] z e r\n"
            "wire w[3:0] c[3:0] k\n"
            "w = a\n"
            "c = {a[1:0], b[3:2]}\n"
            "k = a[2]\n"
            "y = MUX(s, w, c)\n"
            "z = REDUCE_XOR(c)\n"
            "e = EQ(a, b)\n"
            "r = 1\n")
    obj = ok(run("stats", circ(text), "--json"), "stats")
    assert obj["inputs_count"] == 3
    assert obj["outputs_count"] == 4
    assert obj["wires_count"] == 3
    assert obj["assignments_count"] == 7
    # w:1, c:2, k:1, y:3, z:1, e:2, r:0
    assert obj["edges_count"] == 10
    assert obj["depth"] == 2
    hist_check(obj["op_histogram"],
               {"BUF": 3, "CONCAT": 1, "MUX": 1, "REDUCE_XOR": 1, "EQ": 1})


def test_stats_literal_only_depth_one(run, circ):
    obj = ok(run("stats", circ("input a\noutput y\ny = 1\n"), "--json"), "stats")
    assert obj["depth"] == 1
    assert obj["edges_count"] == 0
    hist_check(obj["op_histogram"], {"BUF": 1})


def test_stats_chain_depth(run, circ):
    text = ("input a b\noutput y z\nwire t1 t2 t3\n"
            "t1 = NOT(a)\nt2 = NOT(t1)\nt3 = NAND(t2, b)\ny = NOR(t3, a)\n"
            "z = XNOR(a, b)\n")
    obj = ok(run("stats", circ(text), "--json"), "stats")
    assert obj["depth"] == 4
    hist_check(obj["op_histogram"], {"NOT": 2, "NAND": 1, "NOR": 1, "XNOR": 1})


def test_stats_all_hist_keys_present_zero(run, circ):
    obj = ok(run("stats", circ("input a\noutput y\ny = NOT(a)\n"), "--json"),
             "stats")
    hist_check(obj["op_histogram"], {"NOT": 1})


def test_stats_parse_error(run, circ):
    name = circ("input a\noutput y\ny = AND(a,\n")
    etype = run("check", name, "--json").json()["error"]["type"]
    err(run("stats", name, "--json"), 2, etype, "stats")


def test_stats_validation_error(run, circ):
    err(run("stats", circ("input a\noutput y\ny = AND(a, b)\n"), "--json"),
        3, "UndefinedNameError", "stats")


# ================================================================ lint

def lint(run, name, *args):
    obj = ok(run("lint", name, *args, "--json"), "lint")
    assert isinstance(obj["warnings"], list)
    return obj["warnings"]


def test_lint_unused_input_spec(run, circ):
    text = "input a b c\noutput y\nwire t\nt = AND(a, b)\ny = NOT(t)\n"
    ws = lint(run, circ(text, "unused.circ"))
    assert ws == [{"type": "UnusedInputWarning", "name": "c",
                   "message": "input 'c' is not used by any output"}]


def test_lint_constant_output_spec(run, circ):
    ws = lint(run, circ("input a b\noutput y\ny = 1\n", "const.circ"))
    assert ws == [
        {"type": "ConstantOutputWarning", "name": "y",
         "message": "output 'y' is constant", "value": "1"},
        {"type": "UnusedInputWarning", "name": "a",
         "message": "input 'a' is not used by any output"},
        {"type": "UnusedInputWarning", "name": "b",
         "message": "input 'b' is not used by any output"},
    ]


def test_lint_skipped_spec(run, circ):
    ws = lint(run, circ("input a[19:0]\noutput y\ny = REDUCE_XOR(a)\n"),
              "--max-input-bits", "16")
    assert len(ws) == 1
    w = ws[0]
    assert w["type"] == "ConstantOutputCheckSkippedWarning"
    assert w["name"] is None
    assert re.search(r"\b20\b", w["message"])
    assert re.search(r"\b16\b", w["message"])


def test_lint_skipped_default_limit(run, circ):
    ws = lint(run, circ("input a[19:0]\noutput y\ny = REDUCE_XOR(a)\n"))
    assert [w["type"] for w in ws] == ["ConstantOutputCheckSkippedWarning"]
    assert re.search(r"\b16\b", ws[0]["message"])


def test_lint_default_limit_16_bits_evaluated(run, circ):
    text = "input a[15:0]\noutput y\ny = OR(REDUCE_OR(a), 1)\n"
    ws = lint(run, circ(text))
    assert ws == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "1"}]


def test_lint_custom_limit_skips(run, circ):
    text = "input a b c\noutput y\ny = AND(a, b, c)\n"
    ws = lint(run, circ(text), "--max-input-bits", "2")
    assert len(ws) == 1
    assert ws[0]["type"] == "ConstantOutputCheckSkippedWarning"
    assert ws[0]["name"] is None
    assert re.search(r"\b3\b", ws[0]["message"])
    assert re.search(r"\b2\b", ws[0]["message"])


def test_lint_custom_limit_equal_evaluates(run, circ):
    text = "input a b\noutput y\ny = AND(a, NOT(a), b)\n"
    ws = lint(run, circ(text), "--max-input-bits", "2")
    assert ws == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "0"}]


def test_lint_clean_circuit(run, circ):
    assert lint(run, circ(ADDER, "adder.circ")) == []


def test_lint_logical_constant_detected(run, circ):
    text = "input a\noutput y z\ny = XOR(a, a)\nz = OR(a, NOT(a))\n"
    ws = lint(run, circ(text))
    assert ws == [
        {"type": "ConstantOutputWarning", "name": "y",
         "message": "output 'y' is constant", "value": "0"},
        {"type": "ConstantOutputWarning", "name": "z",
         "message": "output 'z' is constant", "value": "1"},
    ]


def test_lint_vector_constant_value(run, circ):
    text = "input a[1:0]\noutput y[3:0]\ny = {AND(a[0], 0), 3'b101}\n"
    ws = lint(run, circ(text))
    assert ws == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "0b0101"}]


def test_lint_unused_through_wire_chain(run, circ):
    text = ("input a b c d\noutput y\nwire t u v\n"
            "t = AND(a, b)\nu = NOT(t)\nv = AND(c, d)\ny = BUF(u)\n")
    ws = lint(run, circ(text))
    assert ws == [
        {"type": "UnusedInputWarning", "name": "c",
         "message": "input 'c' is not used by any output"},
        {"type": "UnusedInputWarning", "name": "d",
         "message": "input 'd' is not used by any output"},
    ]


def test_lint_vector_input_via_slice_is_used(run, circ):
    text = "input a[3:0] b\noutput y\ny = XOR(a[2], b)\n"
    assert lint(run, circ(text)) == []


def test_lint_sorted_mixed(run, circ):
    text = ("input zz aa q\noutput y m\n"
            "y = 0\nm = q\n")
    ws = lint(run, circ(text))
    keys = [(w["type"], w["name"] or "") for w in ws]
    assert keys == sorted(keys)
    assert keys == [("ConstantOutputWarning", "y"),
                    ("UnusedInputWarning", "aa"),
                    ("UnusedInputWarning", "zz")]


def test_lint_other_format(run, tmp_path):
    p = tmp_path / "u.json"
    data = {"format_version": 1, "inputs": [sig("a"), sig("b")],
            "outputs": [sig("y")], "wires": [],
            "assignments": [{"lhs": "y", "rhs": "NOT(a)"}]}
    p.write_text(json.dumps(data))
    ws = lint(run, p.name)
    assert ws == [{"type": "UnusedInputWarning", "name": "b",
                   "message": "input 'b' is not used by any output"}]


def test_lint_text_mode_exit_zero(run, circ):
    res = run("lint", circ("input a b\noutput y\ny = 1\n"))
    assert res.code == 0


def test_lint_validation_error_same_as_check(run, circ):
    name = circ("input a\noutput y z\ny = BUF(a)\n")
    c = run("check", name, "--json")
    l = run("lint", name, "--json")
    assert c.code == l.code == 3
    co, lo = c.json(), l.json()
    assert lo["ok"] is False and lo["command"] == "lint"
    assert lo["exit_code"] == 3
    assert lo["error"] == co["error"]


def test_lint_parse_error(run, circ):
    name = circ("input a\noutput y\ny = = a\n")
    etype = run("check", name, "--json").json()["error"]["type"]
    err(run("lint", name, "--json"), 2, etype, "lint")


# ================================================================ dot

EDGE_RE = re.compile(r'^\s*"?([^"\s]+?)"?\s*->\s*"?([^"\s;\[]+?)"?\s*(\[.*\])?\s*;?\s*$')
NODE_RE = re.compile(r'^\s*"?([^"\s\[]+?)"?\s*\[(.*)\]\s*;?\s*$')
LABEL_RE = re.compile(r'label\s*=\s*"([^"]*)"')


def parse_dot(text):
    lines = [l for l in text.splitlines() if l.strip()]
    assert lines[0].strip() == "digraph circopt {"
    assert lines[-1].strip() == "}"
    body = lines[1:-1]
    assert body == sorted(body)
    nodes, edges = {}, []
    for l in body:
        m = EDGE_RE.match(l)
        if m and "->" in l:
            edges.append((m.group(1), m.group(2)))
            continue
        m = NODE_RE.match(l)
        if m:
            lm = LABEL_RE.search(m.group(2))
            nodes[m.group(1)] = lm.group(1) if lm else None
    return nodes, edges


def run_dot(run, tmp_path, name, *args, out="out.dot"):
    obj = ok(run("dot", name, "-o", out, *args, "--json"), "dot")
    assert obj["dot_path"] == out
    return parse_dot((tmp_path / out).read_text())


ADDER_EDGES = {
    ("in:a", "op:t1"), ("in:b", "op:t1"), ("op:t1", "sig:t1"),
    ("sig:t1", "op:sum"), ("in:cin", "op:sum"), ("op:sum", "sig:sum"),
    ("in:a", "op:t2"), ("in:b", "op:t2"), ("op:t2", "sig:t2"),
    ("in:cin", "op:t3"), ("sig:t1", "op:t3"), ("op:t3", "sig:t3"),
    ("sig:t2", "op:cout"), ("sig:t3", "op:cout"), ("op:cout", "sig:cout"),
}


def test_dot_adder(run, circ, tmp_path):
    nodes, edges = run_dot(run, tmp_path, circ(ADDER, "adder.circ"),
                           out="adder.dot")
    assert set(edges) == ADDER_EDGES
    assert len(edges) == len(set(edges))
    expected_nodes = {
        "in:a": "a", "in:b": "b", "in:cin": "cin",
        "sig:t1": "t1", "sig:t2": "t2", "sig:t3": "t3",
        "sig:sum": "sum", "sig:cout": "cout",
        "op:t1": "XOR", "op:sum": "XOR", "op:t2": "AND", "op:t3": "AND",
        "op:cout": "OR",
    }
    assert nodes == expected_nodes


def test_dot_text_mode(run, circ, tmp_path):
    res = run("dot", circ(ADDER, "adder.circ"), "-o", "x.dot")
    assert res.code == 0, res.stderr
    parse_dot((tmp_path / "x.dot").read_text())


def test_dot_cone_sum(run, circ, tmp_path):
    nodes, edges = run_dot(run, tmp_path, circ(ADDER, "adder.circ"),
                           "--cone", "sum", out="sum_only.dot")
    assert set(edges) == {
        ("in:a", "op:t1"), ("in:b", "op:t1"), ("op:t1", "sig:t1"),
        ("sig:t1", "op:sum"), ("in:cin", "op:sum"), ("op:sum", "sig:sum"),
    }
    assert set(nodes) == {"in:a", "in:b", "in:cin", "sig:t1", "sig:sum",
                          "op:t1", "op:sum"}


def test_dot_cone_multiple(run, circ, tmp_path):
    text = ("input a b c\noutput y z w\n"
            "y = NOT(a)\nz = AND(b, b)\nw = OR(c, a)\n")
    nodes, edges = run_dot(run, tmp_path, circ(text), "--cone", "y,z")
    assert set(edges) == {("in:a", "op:y"), ("op:y", "sig:y"),
                          ("in:b", "op:z"), ("op:z", "sig:z")}
    assert set(nodes) == {"in:a", "in:b", "op:y", "op:z", "sig:y", "sig:z"}


def test_dot_cone_unknown_output(run, circ):
    obj = err(run("dot", circ(ADDER, "adder.circ"), "-o", "out.dot",
                  "--cone", "nonexistent", "--json"),
              3, "UndefinedNameError", "dot")
    assert obj["error"]["message"] == "unknown output: nonexistent"
    for k in ("file", "line", "col"):
        assert obj["error"][k] is None


def test_dot_cone_unknown_output_text_exit(run, circ):
    res = run("dot", circ(ADDER, "adder.circ"), "-o", "out.dot",
              "--cone", "nonexistent")
    assert res.code == 3


def test_dot_cone_wire_name_rejected(run, circ):
    err(run("dot", circ(ADDER, "adder.circ"), "-o", "out.dot",
            "--cone", "t1", "--json"), 3, "UndefinedNameError", "dot")


def test_dot_dedup_edges_and_vector_labels(run, circ, tmp_path):
    text = ("input a[3:0] s\noutput y[3:0] z\nwire w[3:0]\n"
            "w = {a[1:0], a[3:2]}\n"
            "y = MUX(s, w, a)\n"
            "z = AND(s, s)\n")
    nodes, edges = run_dot(run, tmp_path, circ(text))
    assert len(edges) == len(set(edges))
    assert set(edges) == {
        ("in:a", "op:w"), ("op:w", "sig:w"),
        ("in:s", "op:y"), ("sig:w", "op:y"), ("in:a", "op:y"),
        ("op:y", "sig:y"),
        ("in:s", "op:z"), ("op:z", "sig:z"),
    }
    assert nodes["in:a"] == "a[3:0]"
    assert nodes["in:s"] == "s"
    assert nodes["sig:w"] == "w[3:0]"
    assert nodes["sig:y"] == "y[3:0]"
    assert nodes["sig:z"] == "z"
    assert nodes["op:w"] == "CONCAT"
    assert nodes["op:y"] == "MUX"
    assert nodes["op:z"] == "AND"


def test_dot_buf_labels(run, circ, tmp_path):
    text = ("input a[3:0] b\noutput p q r s\n"
            "p = b\nq = a[1]\nr = 0\ns = REDUCE_OR(a[2:1])\n")
    nodes, edges = run_dot(run, tmp_path, circ(text))
    assert nodes["op:p"] == "BUF"
    assert nodes["op:q"] == "BUF"
    assert nodes["op:r"] == "BUF"
    assert nodes["op:s"] == "REDUCE_OR"
    assert set(edges) == {
        ("in:b", "op:p"), ("op:p", "sig:p"),
        ("in:a", "op:q"), ("op:q", "sig:q"),
        ("op:r", "sig:r"),
        ("in:a", "op:s"), ("op:s", "sig:s"),
    }


@pytest.mark.parametrize("fmt", ["bench", "json"])
def test_dot_other_formats(run, tmp_path, fmt):
    p = tmp_path / ("adder." + fmt)
    p.write_text(ADDER_BENCH if fmt == "bench" else json.dumps(ADDER_JSON))
    nodes, edges = run_dot(run, tmp_path, p.name)
    assert set(edges) == ADDER_EDGES


def test_dot_validation_error(run, circ):
    err(run("dot", circ("input a\noutput y\ny = AND(a, b)\n"), "-o", "o.dot",
            "--json"), 3, "UndefinedNameError", "dot")


def test_dot_deterministic(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    ok(run("dot", name, "-o", "a.dot", "--json"), "dot")
    ok(run("dot", name, "-o", "b.dot", "--json"), "dot")
    assert (tmp_path / "a.dot").read_text() == (tmp_path / "b.dot").read_text()
