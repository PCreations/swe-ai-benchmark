"""Part 6 acceptance tests: stats, lint, dot analysis commands."""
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


def _sig(n, msb=0, lsb=0):
    return {"name": n, "msb": msb, "lsb": lsb}


ADDER_JSON = json.dumps({
    "format_version": 1,
    "inputs": [_sig("a"), _sig("b"), _sig("cin")],
    "outputs": [_sig("cout"), _sig("sum")],
    "wires": [_sig("t1"), _sig("t2"), _sig("t3")],
    "assignments": [
        {"lhs": "t1", "rhs": "XOR(a, b)"},
        {"lhs": "sum", "rhs": "XOR(t1, cin)"},
        {"lhs": "t2", "rhs": "AND(a, b)"},
        {"lhs": "t3", "rhs": "AND(cin, t1)"},
        {"lhs": "cout", "rhs": "OR(t2, t3)"},
    ],
})

ADDER_HIST = {"AND": 2, "BUF": 0, "CONCAT": 0, "EQ": 0, "MUX": 0, "NAND": 0,
              "NOR": 0, "NOT": 0, "OR": 1, "REDUCE_AND": 0, "REDUCE_OR": 0,
              "REDUCE_XOR": 0, "XOR": 2, "XNOR": 0}

ADDER_STATS = {
    "ok": True, "command": "stats", "inputs_count": 3, "outputs_count": 2,
    "wires_count": 3, "assignments_count": 5, "edges_count": 10, "depth": 3,
}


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


def stats(run, src, name="c.circ", *extra):
    res = run("stats", name, "--json", *extra, files={name: src})
    assert res.code == 0, (res.stdout, res.stderr)
    data = res.json()
    assert data["ok"] is True and data["command"] == "stats"
    return data


def lint(run, src, *extra, name="c.circ"):
    res = run("lint", name, "--json", *extra, files={name: src})
    assert res.code == 0, (res.stdout, res.stderr)
    data = res.json()
    assert data["ok"] is True and data["command"] == "lint"
    return data["warnings"]


# ================================================================ stats

def test_stats_adder_example(run):
    data = stats(run, ADDER, "adder.circ")
    for k, v in ADDER_STATS.items():
        assert data[k] == v, k
    hist = data["op_histogram"]
    for k, v in ADDER_HIST.items():
        assert hist[k] == v, k
    # every other category present must be zero
    for k, v in hist.items():
        if k not in ADDER_HIST:
            assert v == 0, k


def test_stats_adder_example_exact_keys(run):
    data = stats(run, ADDER, "adder.circ")
    assert set(data) == set(ADDER_STATS) | {"op_histogram"}


def test_stats_plain_mode_exit_zero(run):
    res = run("stats", "adder.circ", files={"adder.circ": ADDER})
    assert res.code == 0, res.stderr


def test_stats_json_format_input(run):
    data = stats(run, ADDER_JSON, "adder.json")
    for k, v in ADDER_STATS.items():
        assert data[k] == v, k
    for k, v in ADDER_HIST.items():
        assert data["op_histogram"][k] == v


def test_stats_json_format_override(run):
    data = stats(run, ADDER_JSON, "adder.data", "--format", "json")
    assert data["edges_count"] == 10
    assert data["depth"] == 3


def test_stats_bench_input(run):
    data = stats(run, ADDER_BENCH, "adder.bench")
    assert data["inputs_count"] == 3
    assert data["outputs_count"] == 2
    assert data["assignments_count"] == 5
    assert data["edges_count"] == 10
    assert data["depth"] == 3
    for k, v in ADDER_HIST.items():
        assert data["op_histogram"][k] == v


def test_stats_duplicate_refs_counted(run):
    src = "input a\noutput y\ny = AND(a, a)\n"
    data = stats(run, src)
    assert data["edges_count"] == 2
    assert data["depth"] == 1
    assert data["op_histogram"]["AND"] == 1


def test_stats_vector_inputs_count_as_one(run):
    src = "input v[7:0] s\noutput y\ny = REDUCE_OR(v)\n"
    data = stats(run, src)
    assert data["inputs_count"] == 2
    assert data["outputs_count"] == 1
    assert data["wires_count"] == 0


def test_stats_buf_and_concat_categories(run):
    src = ("input a v[3:0]\noutput p q r s t[1:0] u\n"
           "p = a\nq = v[2]\nr = v[1:1]\ns = 1\nt = {a, v[0]}\nu = BUF(a)\n")
    data = stats(run, src)
    hist = data["op_histogram"]
    assert hist["BUF"] == 5
    assert hist["CONCAT"] == 1
    assert data["assignments_count"] == 6
    # p:1 q:1 r:1 s:0 t:2 u:1
    assert data["edges_count"] == 6
    assert data["depth"] == 1


def test_stats_histogram_all_zero_categories_present(run):
    src = "input a\noutput y\ny = a\n"
    hist = stats(run, src)["op_histogram"]
    for k in ADDER_HIST:
        assert k in hist
    assert hist["BUF"] == 1
    assert sum(hist.values()) == 1


def test_stats_other_operators(run):
    src = ("input s a b v[3:0] w[3:0]\noutput m e r1 r2 r3 n1 n2 n3 x\n"
           "m = MUX(s, a, b)\ne = EQ(v, w)\nr1 = REDUCE_AND(v)\n"
           "r2 = REDUCE_OR(v)\nr3 = REDUCE_XOR(w)\nn1 = NAND(a, b)\n"
           "n2 = NOR(a, b)\nn3 = NOT(a)\nx = XNOR(a, b)\n")
    hist = stats(run, src)["op_histogram"]
    for k in ("MUX", "EQ", "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR",
              "NAND", "NOR", "NOT", "XNOR"):
        assert hist[k] == 1, k
    assert hist["AND"] == 0 and hist["OR"] == 0 and hist["XOR"] == 0


def test_stats_nested_expression_edges(run):
    src = "input a b v[3:0]\noutput y\ny = AND(NOT(a), OR(b, v[2]), v[1])\n"
    data = stats(run, src)
    assert data["edges_count"] == 4
    assert data["op_histogram"]["AND"] == 1
    assert data["op_histogram"]["NOT"] == 0
    assert data["depth"] == 1


def test_stats_depth_chain(run):
    src = ("input a b\noutput y z\nwire w1 w2 w3\n"
           "w1 = NOT(a)\nw2 = NOT(w1)\nw3 = AND(w2, b)\ny = OR(w3, a)\nz = b\n")
    data = stats(run, src)
    assert data["depth"] == 4
    assert data["wires_count"] == 3
    assert data["outputs_count"] == 2


def test_stats_literal_only_depth_one(run):
    src = "input a\noutput y\ny = 1\n"
    data = stats(run, src)
    assert data["depth"] == 1
    assert data["edges_count"] == 0
    assert data["op_histogram"]["BUF"] == 1


def test_stats_invalid_circuit_error(run):
    src = "input a\noutput y\ny = AND(a, b)\n"
    res = run("stats", "c.circ", "--json", files={"c.circ": src})
    assert_error(res, 3, "UndefinedNameError", "stats")


def test_stats_missing_file(run):
    res = run("stats", "nope.circ", "--json")
    assert_error(res, 1, "FileNotFoundError", "stats")


# ================================================================ lint

def test_lint_unused_input_example(run):
    src = "input a b c\noutput y\nwire t\nt = AND(a, b)\ny = NOT(t)\n"
    assert lint(run, src) == [{"type": "UnusedInputWarning", "name": "c",
                               "message": "input 'c' is not used by any output"}]


def test_lint_constant_output_example(run):
    src = "input a b\noutput y\ny = 1\n"
    assert lint(run, src) == [
        {"type": "ConstantOutputWarning", "name": "y",
         "message": "output 'y' is constant", "value": "1"},
        {"type": "UnusedInputWarning", "name": "a",
         "message": "input 'a' is not used by any output"},
        {"type": "UnusedInputWarning", "name": "b",
         "message": "input 'b' is not used by any output"},
    ]


def test_lint_skipped_example(run):
    src = "input a[19:0]\noutput y\ny = REDUCE_XOR(a)\n"
    w = lint(run, src, "--max-input-bits", "16")
    assert len(w) == 1
    assert w[0]["type"] == "ConstantOutputCheckSkippedWarning"
    assert w[0]["name"] is None
    assert "20" in w[0]["message"] and "16" in w[0]["message"]


def test_lint_skipped_default_limit_16(run):
    src = "input a[16:0]\noutput y\ny = REDUCE_XOR(a)\n"
    w = lint(run, src)
    assert [x["type"] for x in w] == ["ConstantOutputCheckSkippedWarning"]
    assert "17" in w[0]["message"] and "16" in w[0]["message"]


def test_lint_clean_circuit_no_warnings(run):
    assert lint(run, ADDER, name="adder.circ") == []


def test_lint_plain_mode_exit_zero(run):
    res = run("lint", "adder.circ", files={"adder.circ": ADDER})
    assert res.code == 0, res.stderr


def test_lint_input_used_only_by_dead_wire_is_unused(run):
    src = "input a b\noutput y\nwire dead\ndead = NOT(b)\ny = NOT(a)\n"
    w = lint(run, src)
    assert w == [{"type": "UnusedInputWarning", "name": "b",
                  "message": "input 'b' is not used by any output"}]


def test_lint_transitive_use_not_flagged(run):
    src = "input a b\noutput y\nwire w1 w2\nw1 = NOT(b)\nw2 = w1\ny = AND(a, w2)\n"
    assert lint(run, src) == []


def test_lint_vector_partially_used_not_unused(run):
    src = "input v[3:0]\noutput y\ny = v[2]\n"
    assert lint(run, src) == []


def test_lint_constant_via_logic(run):
    src = "input a b\noutput y z\ny = XOR(a, a)\nz = OR(a, NOT(a), b)\n"
    w = lint(run, src)
    assert w == [
        {"type": "ConstantOutputWarning", "name": "y",
         "message": "output 'y' is constant", "value": "0"},
        {"type": "ConstantOutputWarning", "name": "z",
         "message": "output 'z' is constant", "value": "1"},
    ]


def test_lint_constant_vector_value_format(run):
    src = "input a\noutput y[3:0] z[1:0]\ny = {AND(a, NOT(a)), 3'b010}\nz = {a, 1'b1}\n"
    w = lint(run, src)
    assert w == [{"type": "ConstantOutputWarning", "name": "y",
                  "message": "output 'y' is constant", "value": "0b0010"}]


def test_lint_constant_vector_all_zero_width(run):
    src = "input a\noutput y[4:0]\ny = 5'b0\n"
    w = lint(run, src)
    cw = [x for x in w if x["type"] == "ConstantOutputWarning"]
    assert cw == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "0b00000"}]


def test_lint_limit_equal_bits_runs_exhaustive(run):
    src = "input a b[1:0]\noutput y\ny = 0\n"
    w = lint(run, src, "--max-input-bits", "3")
    types = [x["type"] for x in w]
    assert "ConstantOutputCheckSkippedWarning" not in types
    assert w[0] == {"type": "ConstantOutputWarning", "name": "y",
                    "message": "output 'y' is constant", "value": "0"}


def test_lint_skipped_with_unused_inputs_sorted(run):
    src = "input a b[1:0] c\noutput y\ny = AND(a, b[0])\n"
    w = lint(run, src, "--max-input-bits", "2")
    assert [(x["type"], x["name"]) for x in w] == [
        ("ConstantOutputCheckSkippedWarning", None),
        ("UnusedInputWarning", "c"),
    ]
    assert "4" in w[0]["message"] and "2" in w[0]["message"]
    assert "value" not in w[1]


def test_lint_warnings_sorted_by_name(run):
    src = "input z m a q\noutput y\ny = NOT(q)\n"
    w = lint(run, src)
    assert [(x["type"], x["name"]) for x in w] == [
        ("UnusedInputWarning", "a"), ("UnusedInputWarning", "m"),
        ("UnusedInputWarning", "z")]


def test_lint_bench_format(run):
    src = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = NOT(a)\n"
    w = lint(run, src, name="c.bench")
    assert w == [{"type": "UnusedInputWarning", "name": "b",
                  "message": "input 'b' is not used by any output"}]


def test_lint_json_format_override(run):
    w = lint(run, ADDER_JSON, "--format", "json", name="adder.txt")
    assert w == []


def test_lint_invalid_circuit_same_as_check(run):
    src = "input a\noutput y\ny = AND(a, b)\n"
    res = run("lint", "c.circ", "--json", files={"c.circ": src})
    assert_error(res, 3, "UndefinedNameError", "lint")


def test_lint_parse_error(run):
    src = "input a\noutput y\ny = AND(a\n"
    res = run("lint", "c.circ", "--json", files={"c.circ": src})
    assert_error(res, 2, "CircParseError", "lint")


# ================================================================ dot

EDGE_RE = re.compile(r'^\s*"?([^"\s]+)"?\s*->\s*"?([^"\s;\[]+)"?')
NODE_RE = re.compile(r'^\s*"?([^"\s\[]+)"?\s*\[(.*)\]')
LABEL_RE = re.compile(r'label\s*=\s*"([^"]*)"')


def parse_dot(text):
    lines = [l for l in text.splitlines() if l.strip()]
    assert lines[0].strip() == "digraph circopt {"
    assert lines[-1].strip() == "}"
    body = lines[1:-1]
    assert body == sorted(body)
    edges, nodes = [], {}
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


def dot(run, src, *extra, name="c.circ", out="out.dot", tmp_path=None):
    res = run("dot", name, "-o", out, "--json", *extra, files={name: src})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "dot", "dot_path": out}
    return parse_dot((tmp_path / out).read_text())


def test_dot_adder(run, tmp_path):
    nodes, edges = dot(run, ADDER, name="adder.circ", out="adder.dot",
                       tmp_path=tmp_path)
    assert nodes == {
        "in:a": "a", "in:b": "b", "in:cin": "cin",
        "sig:t1": "t1", "sig:t2": "t2", "sig:t3": "t3",
        "sig:sum": "sum", "sig:cout": "cout",
        "op:t1": "XOR", "op:sum": "XOR", "op:t2": "AND", "op:t3": "AND",
        "op:cout": "OR",
    }
    assert sorted(edges) == sorted([
        ("in:a", "op:t1"), ("in:b", "op:t1"), ("op:t1", "sig:t1"),
        ("sig:t1", "op:sum"), ("in:cin", "op:sum"), ("op:sum", "sig:sum"),
        ("in:a", "op:t2"), ("in:b", "op:t2"), ("op:t2", "sig:t2"),
        ("in:cin", "op:t3"), ("sig:t1", "op:t3"), ("op:t3", "sig:t3"),
        ("sig:t2", "op:cout"), ("sig:t3", "op:cout"), ("op:cout", "sig:cout"),
    ])


def test_dot_plain_mode_writes_file(run, tmp_path):
    res = run("dot", "adder.circ", "-o", "x.dot", files={"adder.circ": ADDER})
    assert res.code == 0, res.stderr
    parse_dot((tmp_path / "x.dot").read_text())


def test_dot_dedup_edges_and_vector_labels(run, tmp_path):
    src = ("input a v[3:0]\noutput y z[1:0] k\n"
           "y = AND(a, a, v[1], v[2])\nz = {v[0], 1'b1}\nk = 0\n")
    nodes, edges = dot(run, src, tmp_path=tmp_path)
    assert nodes["in:v"] == "v[3:0]"
    assert nodes["in:a"] == "a"
    assert nodes["sig:z"] == "z[1:0]"
    assert nodes["op:y"] == "AND"
    assert nodes["op:z"] == "CONCAT"
    assert nodes["op:k"] == "BUF"
    assert sorted(edges) == sorted([
        ("in:a", "op:y"), ("in:v", "op:y"), ("op:y", "sig:y"),
        ("in:v", "op:z"), ("op:z", "sig:z"), ("op:k", "sig:k"),
    ])
    assert len(edges) == len(set(edges))


def test_dot_wire_vector_label_and_buf(run, tmp_path):
    src = "input v[3:0]\noutput y\nwire w[1:0]\nw = v[2:1]\ny = REDUCE_OR(w)\n"
    nodes, edges = dot(run, src, tmp_path=tmp_path)
    assert nodes["sig:w"] == "w[1:0]"
    assert nodes["op:w"] == "BUF"
    assert nodes["op:y"] == "REDUCE_OR"
    assert ("sig:w", "op:y") in edges
    assert ("in:v", "op:w") in edges


def test_dot_cone(run, tmp_path):
    nodes, edges = dot(run, ADDER, "--cone", "sum", name="adder.circ",
                       out="sum_only.dot", tmp_path=tmp_path)
    assert set(nodes) == {"in:a", "in:b", "in:cin", "sig:t1", "sig:sum",
                          "op:t1", "op:sum"}
    assert sorted(edges) == sorted([
        ("in:a", "op:t1"), ("in:b", "op:t1"), ("op:t1", "sig:t1"),
        ("sig:t1", "op:sum"), ("in:cin", "op:sum"), ("op:sum", "sig:sum"),
    ])


def test_dot_cone_multiple(run, tmp_path):
    src = "input a b c\noutput x y z\nx = NOT(a)\ny = NOT(b)\nz = NOT(c)\n"
    nodes, edges = dot(run, src, "--cone", "x,z", tmp_path=tmp_path)
    assert set(nodes) == {"in:a", "in:c", "op:x", "op:z", "sig:x", "sig:z"}
    assert sorted(edges) == sorted([("in:a", "op:x"), ("op:x", "sig:x"),
                                    ("in:c", "op:z"), ("op:z", "sig:z")])


def test_dot_cone_unknown_output(run):
    res = run("dot", "adder.circ", "-o", "out.dot", "--cone", "nonexistent",
              "--json", files={"adder.circ": ADDER})
    assert res.code == 3, (res.stdout, res.stderr)
    assert res.json() == {
        "ok": False, "command": "dot", "exit_code": 3,
        "error": {"type": "UndefinedNameError",
                  "message": "unknown output: nonexistent",
                  "file": None, "line": None, "col": None}}


def test_dot_cone_wire_name_is_not_an_output(run):
    res = run("dot", "adder.circ", "-o", "out.dot", "--cone", "t1",
              "--json", files={"adder.circ": ADDER})
    assert_error(res, 3, "UndefinedNameError", "dot")


def test_dot_bench_input(run, tmp_path):
    nodes, edges = dot(run, ADDER_BENCH, name="adder.bench", tmp_path=tmp_path)
    assert nodes["op:cout"] == "OR"
    assert nodes["in:cin"] == "cin"
    assert ("sig:t1", "op:t3") in edges


def test_dot_json_format_override(run, tmp_path):
    nodes, edges = dot(run, ADDER_JSON, "--format", "json", name="adder.txt",
                       tmp_path=tmp_path)
    assert nodes["op:sum"] == "XOR"
    assert ("op:sum", "sig:sum") in edges


def test_dot_invalid_circuit(run):
    src = "input a\noutput y\ny = AND(a, b)\n"
    res = run("dot", "c.circ", "-o", "o.dot", "--json", files={"c.circ": src})
    assert_error(res, 3, "UndefinedNameError", "dot")
