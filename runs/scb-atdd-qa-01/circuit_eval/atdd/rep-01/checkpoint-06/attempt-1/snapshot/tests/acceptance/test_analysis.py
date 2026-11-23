"""Part 6 acceptance tests: stats, lint, dot."""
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


ADDER_JSON = {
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
}

ADDER_STATS = {
    "ok": True, "command": "stats", "inputs_count": 3, "outputs_count": 2,
    "wires_count": 3, "assignments_count": 5, "edges_count": 10, "depth": 3,
    "op_histogram": {"AND": 2, "BUF": 0, "CONCAT": 0, "EQ": 0, "MUX": 0,
                     "NAND": 0, "NOR": 0, "NOT": 0, "OR": 1, "REDUCE_AND": 0,
                     "REDUCE_OR": 0, "REDUCE_XOR": 0, "XOR": 2, "XNOR": 0},
}

SPEC_HIST_KEYS = set(ADDER_STATS["op_histogram"])


def ok_json(run, *args, command):
    r = run(*args, "--json")
    assert r.code == 0, (r.out, r.err)
    data = r.json()
    assert data["ok"] is True
    assert data["command"] == command
    return data


def err_json(run, *args, etype, code, command=None):
    r = run(*args, "--json")
    assert r.code == code, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype
    if command is not None:
        assert data["command"] == command
    return data


def stats(run, circ, text, *extra):
    name = circ(text)
    return ok_json(run, "stats", name, *extra, command="stats")


def lint(run, circ, text, *extra):
    name = circ(text)
    return ok_json(run, "lint", name, *extra, command="lint")["warnings"]


# ======================= stats =======================

def test_stats_spec_full_adder(run, circ):
    name = circ(ADDER, "adder.circ")
    assert ok_json(run, "stats", name, command="stats") == ADDER_STATS


def test_stats_bench_format(run, circ):
    name = circ(ADDER_BENCH, "adder.bench")
    assert ok_json(run, "stats", name, command="stats") == ADDER_STATS


def test_stats_json_format(run, circ):
    name = circ(json.dumps(ADDER_JSON), "adder.json")
    assert ok_json(run, "stats", name, command="stats") == ADDER_STATS


def test_stats_explicit_format_flag(run, circ):
    name = circ(ADDER_BENCH, "adder.txt")
    assert ok_json(run, "stats", name, "--format", "bench", command="stats") == ADDER_STATS


def test_stats_histogram_always_has_all_categories(run, circ):
    d = stats(run, circ, "input a\noutput y\ny = a\n")
    h = d["op_histogram"]
    assert SPEC_HIST_KEYS <= set(h)
    assert h["BUF"] == 1
    assert sum(h.values()) == 1


def test_stats_duplicate_refs_count_edges(run, circ):
    d = stats(run, circ, "input a\noutput y\ny = AND(a, a)\n")
    assert d["edges_count"] == 2
    assert d["op_histogram"]["AND"] == 1


def test_stats_nested_expression_edges(run, circ):
    d = stats(run, circ, "input a b\noutput y\ny = XOR(a, NOT(AND(a, b)))\n")
    assert d["edges_count"] == 3
    assert d["assignments_count"] == 1
    assert d["depth"] == 1
    assert d["op_histogram"]["XOR"] == 1
    assert d["op_histogram"]["NOT"] == 0
    assert d["op_histogram"]["AND"] == 0


def test_stats_literal_depth_one(run, circ):
    d = stats(run, circ, "input a\noutput y\ny = 1\n")
    assert d["depth"] == 1
    assert d["edges_count"] == 0
    assert d["op_histogram"]["BUF"] == 1


def test_stats_depth_chain(run, circ):
    text = ("input a b\noutput y z\nwire t1 t2 t3\n"
            "t1 = NOT(a)\nt2 = NOT(t1)\nt3 = NOT(t2)\ny = AND(t3, b)\nz = b\n")
    d = stats(run, circ, text)
    assert d["depth"] == 4
    assert d["wires_count"] == 3
    assert d["outputs_count"] == 2
    assert d["inputs_count"] == 2
    assert d["assignments_count"] == 5
    assert d["edges_count"] == 6
    h = d["op_histogram"]
    assert h["NOT"] == 3 and h["AND"] == 1 and h["BUF"] == 1


def test_stats_vectors(run, circ):
    text = ("input a[3:0] b[3:0] sel\noutput y[3:0] z w r e\nwire c[3:0]\n"
            "c = {a[1:0], a[3:2]}\n"
            "y = MUX(sel, c, b)\n"
            "z = a[2]\n"
            "w = REDUCE_XOR(b)\n"
            "r = REDUCE_AND(a[3:1])\n"
            "e = EQ(a, b)\n")
    d = stats(run, circ, text)
    assert d["inputs_count"] == 3
    assert d["outputs_count"] == 5
    assert d["wires_count"] == 1
    assert d["assignments_count"] == 6
    assert d["edges_count"] == 2 + 3 + 1 + 1 + 1 + 2
    assert d["depth"] == 2
    h = d["op_histogram"]
    assert h["CONCAT"] == 1
    assert h["MUX"] == 1
    assert h["BUF"] == 1
    assert h["REDUCE_XOR"] == 1
    assert h["REDUCE_AND"] == 1
    assert h["REDUCE_OR"] == 0
    assert h["EQ"] == 1


@pytest.mark.parametrize("op", ["NAND", "NOR", "XNOR", "OR"])
def test_stats_operator_names(run, circ, op):
    d = stats(run, circ, f"input a b\noutput y\ny = {op}(a, b)\n")
    assert d["op_histogram"][op] == 1
    assert sum(d["op_histogram"].values()) == 1


def test_stats_buf_operator_call(run, circ):
    d = stats(run, circ, "input a\noutput y\ny = BUF(a)\n")
    assert d["op_histogram"]["BUF"] == 1


def test_stats_invalid_circuit_errors(run, circ):
    name = circ("input a\noutput y\ny = AND(a, q)\n")
    err_json(run, "stats", name, etype="UndefinedNameError", code=3)


def test_stats_missing_file(run):
    err_json(run, "stats", "nope.circ", etype="FileNotFoundError", code=1)


def test_stats_parse_error(run, circ):
    name = circ("input a\noutput y\ny = AND(a,\n")
    err_json(run, "stats", name, etype="CircParseError", code=2)


# ======================= lint =======================

UNUSED = "input a b c\noutput y\nwire t\nt = AND(a, b)\ny = NOT(t)\n"


def test_lint_spec_unused(run, circ):
    name = circ(UNUSED, "unused.circ")
    r = run("lint", name, "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json() == {"ok": True, "command": "lint", "warnings": [
        {"type": "UnusedInputWarning", "name": "c",
         "message": "input 'c' is not used by any output"}]}


def test_lint_spec_constant(run, circ):
    name = circ("input a b\noutput y\ny = 1\n", "const.circ")
    r = run("lint", name, "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json() == {"ok": True, "command": "lint", "warnings": [
        {"type": "ConstantOutputWarning", "name": "y",
         "message": "output 'y' is constant", "value": "1"},
        {"type": "UnusedInputWarning", "name": "a",
         "message": "input 'a' is not used by any output"},
        {"type": "UnusedInputWarning", "name": "b",
         "message": "input 'b' is not used by any output"}]}


def test_lint_spec_skipped(run, circ):
    name = circ("input a[19:0]\noutput y\ny = REDUCE_XOR(a)\n", "many_inputs.circ")
    r = run("lint", name, "--max-input-bits", "16", "--json")
    assert r.code == 0, (r.out, r.err)
    data = r.json()
    assert data["ok"] is True and data["command"] == "lint"
    ws = data["warnings"]
    assert len(ws) == 1
    w = ws[0]
    assert w["type"] == "ConstantOutputCheckSkippedWarning"
    assert w["name"] is None
    assert re.search(r"\b20\b", w["message"]) and re.search(r"\b16\b", w["message"])


def test_lint_default_limit_is_16(run, circ):
    ws = lint(run, circ, "input a[16:0]\noutput y\ny = REDUCE_XOR(a)\n")
    assert [w["type"] for w in ws] == ["ConstantOutputCheckSkippedWarning"]
    assert re.search(r"\b17\b", ws[0]["message"]) and re.search(r"\b16\b", ws[0]["message"])


def test_lint_at_limit_not_skipped(run, circ):
    ws = lint(run, circ, "input a[15:0]\noutput y\ny = REDUCE_XOR(a)\n")
    assert ws == []


def test_lint_at_limit_detects_constant(run, circ):
    ws = lint(run, circ,
              "input a[3:0]\noutput y\ny = XOR(REDUCE_XOR(a), REDUCE_XOR(a))\n",
              "--max-input-bits", "4")
    assert ws == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "0"}]


def test_lint_custom_limit_skips(run, circ):
    ws = lint(run, circ, "input a b c\noutput y\ny = AND(a, b, c)\n",
              "--max-input-bits", "2")
    assert len(ws) == 1
    assert ws[0]["type"] == "ConstantOutputCheckSkippedWarning"
    assert ws[0]["name"] is None
    assert re.search(r"\b3\b", ws[0]["message"]) and re.search(r"\b2\b", ws[0]["message"])


def test_lint_skipped_plus_unused(run, circ):
    ws = lint(run, circ, "input a b c\noutput y\ny = AND(a, b)\n",
              "--max-input-bits", "2")
    assert [(w["type"], w["name"]) for w in ws] == [
        ("ConstantOutputCheckSkippedWarning", None),
        ("UnusedInputWarning", "c"),
    ]


def test_lint_clean_circuit(run, circ):
    assert lint(run, circ, ADDER) == []


def test_lint_constant_tautology(run, circ):
    ws = lint(run, circ, "input a\noutput y z\ny = OR(a, NOT(a))\nz = a\n")
    assert ws == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "1"}]


def test_lint_constant_vector_value(run, circ):
    ws = lint(run, circ, "input a\noutput y[3:0] z\ny = 4'b0010\nz = a\n")
    assert ws == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "0b0010"}]


def test_lint_constant_vector_through_wires(run, circ):
    text = ("input a b\noutput y[2:0]\nwire t\n"
            "t = XOR(a, a)\ny = {t, OR(b, NOT(b)), AND(a, NOT(a))}\n")
    ws = lint(run, circ, text)
    assert ws == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "0b010"}]


def test_lint_unused_through_wire_only_counts_outputs(run, circ):
    # b feeds a wire that no output uses -> still unused
    text = "input a b\noutput y\nwire t\nt = NOT(b)\ny = a\n"
    ws = lint(run, circ, text)
    assert [(w["type"], w["name"]) for w in ws] == [("UnusedInputWarning", "b")]


def test_lint_vector_input_partially_used(run, circ):
    ws = lint(run, circ, "input a[3:0] b\noutput y\ny = a[0]\n")
    assert [(w["type"], w["name"]) for w in ws] == [("UnusedInputWarning", "b")]


def test_lint_sorting(run, circ):
    text = "input z m a\noutput q p\nq = 0\np = 1\n"
    ws = lint(run, circ, text)
    assert [(w["type"], w["name"]) for w in ws] == [
        ("ConstantOutputWarning", "p"),
        ("ConstantOutputWarning", "q"),
        ("UnusedInputWarning", "a"),
        ("UnusedInputWarning", "m"),
        ("UnusedInputWarning", "z"),
    ]
    assert ws[0]["value"] == "1" and ws[1]["value"] == "0"
    for w in ws:
        if w["type"] == "UnusedInputWarning":
            assert "value" not in w


def test_lint_bench_format(run, circ):
    text = "INPUT(a)\nINPUT(b)\nINPUT(c)\nOUTPUT(y)\ny = AND(a, b)\n"
    name = circ(text, "u.bench")
    ws = ok_json(run, "lint", name, command="lint")["warnings"]
    assert [(w["type"], w["name"]) for w in ws] == [("UnusedInputWarning", "c")]


def test_lint_json_format_flag(run, circ):
    doc = {"format_version": 1, "inputs": [_sig("a"), _sig("b")],
           "outputs": [_sig("y")], "wires": [],
           "assignments": [{"lhs": "y", "rhs": "NOT(a)"}]}
    name = circ(json.dumps(doc), "u.data")
    ws = ok_json(run, "lint", name, "--format", "json", command="lint")["warnings"]
    assert [(w["type"], w["name"]) for w in ws] == [("UnusedInputWarning", "b")]


@pytest.mark.parametrize("text,etype,code", [
    ("input a\noutput y\ny = AND(a, q)\n", "UndefinedNameError", 3),
    ("input a\noutput y\n", "UnassignedSignalError", 3),
    ("input a\noutput y\ny = AND(a\n", "CircParseError", 2),
    ("input a\noutput y\nwire t\nt = NOT(y)\ny = NOT(t)\n", "CycleError", 3),
])
def test_lint_validation_error_matches_check(run, circ, text, etype, code):
    name = circ(text)
    c = err_json(run, "check", name, etype=etype, code=code)
    data = err_json(run, "lint", name, etype=etype, code=code)
    assert data["error"]["message"] == c["error"]["message"]


def test_lint_missing_file(run):
    err_json(run, "lint", "nope.circ", etype="FileNotFoundError", code=1)


# ======================= dot =======================

EDGE_RE = re.compile(r'^\s*"([^"]+)"\s*->\s*"([^"]+)"')
NODE_RE = re.compile(r'^\s*"([^"]+)"\s*\[(.*)\]')
LABEL_RE = re.compile(r'label\s*=\s*"([^"]*)"')


def read_dot(path):
    lines = [l for l in path.read_text().splitlines() if l.strip()]
    assert lines[0].strip() == "digraph circopt {"
    assert lines[-1].strip() == "}"
    body = lines[1:-1]
    assert body == sorted(body)
    edges = []
    nodes = {}
    for l in body:
        m = EDGE_RE.match(l)
        if m:
            edges.append((m.group(1), m.group(2)))
            continue
        m = NODE_RE.match(l)
        if m:
            lm = LABEL_RE.search(m.group(2))
            nodes[m.group(1)] = lm.group(1) if lm else None
    return nodes, edges


def dot(run, tmp_path, name, out="out.dot", *extra):
    r = run("dot", name, "-o", out, *extra, "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json() == {"ok": True, "command": "dot", "dot_path": out}
    return read_dot(tmp_path / out)


ADDER_EDGES = {
    ("in:a", "op:t1"), ("in:b", "op:t1"), ("op:t1", "sig:t1"),
    ("sig:t1", "op:sum"), ("in:cin", "op:sum"), ("op:sum", "sig:sum"),
    ("in:a", "op:t2"), ("in:b", "op:t2"), ("op:t2", "sig:t2"),
    ("in:cin", "op:t3"), ("sig:t1", "op:t3"), ("op:t3", "sig:t3"),
    ("sig:t2", "op:cout"), ("sig:t3", "op:cout"), ("op:cout", "sig:cout"),
}

ADDER_NODES = {
    "in:a": "a", "in:b": "b", "in:cin": "cin",
    "sig:t1": "t1", "sig:t2": "t2", "sig:t3": "t3",
    "sig:sum": "sum", "sig:cout": "cout",
    "op:t1": "XOR", "op:sum": "XOR", "op:t2": "AND", "op:t3": "AND",
    "op:cout": "OR",
}


def test_dot_spec_adder(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    nodes, edges = dot(run, tmp_path, name, "adder.dot")
    assert set(edges) == ADDER_EDGES
    assert len(edges) == len(ADDER_EDGES)
    assert nodes == ADDER_NODES


def test_dot_non_json_mode_writes_file(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    r = run("dot", name, "-o", "plain.dot")
    assert r.code == 0, (r.out, r.err)
    nodes, edges = read_dot(tmp_path / "plain.dot")
    assert set(edges) == ADDER_EDGES


def test_dot_bench_and_json_formats(run, circ, tmp_path):
    b = circ(ADDER_BENCH, "adder.bench")
    j = circ(json.dumps(ADDER_JSON), "adder.json")
    nb, eb = dot(run, tmp_path, b, "b.dot")
    nj, ej = dot(run, tmp_path, j, "j.dot")
    assert set(eb) == ADDER_EDGES and set(ej) == ADDER_EDGES
    assert nb == ADDER_NODES and nj == ADDER_NODES


def test_dot_format_flag(run, circ, tmp_path):
    b = circ(ADDER_BENCH, "adder.txt")
    nodes, edges = dot(run, tmp_path, b, "b.dot", "--format", "bench")
    assert set(edges) == ADDER_EDGES


def test_dot_cone_sum(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    nodes, edges = dot(run, tmp_path, name, "sum_only.dot", "--cone", "sum")
    assert set(edges) == {
        ("in:a", "op:t1"), ("in:b", "op:t1"), ("op:t1", "sig:t1"),
        ("sig:t1", "op:sum"), ("in:cin", "op:sum"), ("op:sum", "sig:sum"),
    }
    assert set(nodes) == {"in:a", "in:b", "in:cin", "sig:t1", "sig:sum",
                          "op:t1", "op:sum"}
    text = (tmp_path / "sum_only.dot").read_text()
    for absent in ("t2", "t3", "cout"):
        assert absent not in text


def test_dot_cone_excludes_unused_input(run, circ, tmp_path):
    text = "input a b c\noutput y z\ny = NOT(a)\nz = AND(b, c)\n"
    name = circ(text)
    nodes, edges = dot(run, tmp_path, name, "o.dot", "--cone", "y")
    assert set(edges) == {("in:a", "op:y"), ("op:y", "sig:y")}
    assert set(nodes) == {"in:a", "op:y", "sig:y"}


def test_dot_cone_multiple(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    nodes, edges = dot(run, tmp_path, name, "o.dot", "--cone", "sum,cout")
    assert set(edges) == ADDER_EDGES


def test_dot_cone_unknown_output(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    r = run("dot", name, "-o", "out.dot", "--cone", "nonexistent", "--json")
    assert r.code == 3, (r.out, r.err)
    assert r.json() == {"ok": False, "command": "dot", "exit_code": 3,
                        "error": {"type": "UndefinedNameError",
                                  "message": "unknown output: nonexistent",
                                  "file": None, "line": None, "col": None}}


def test_dot_cone_wire_is_not_output(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    err_json(run, "dot", name, "-o", "out.dot", "--cone", "t1",
             etype="UndefinedNameError", code=3, command="dot")


def test_dot_dedup_edges(run, circ, tmp_path):
    name = circ("input a\noutput y\ny = AND(a, a)\n")
    nodes, edges = dot(run, tmp_path, name)
    assert sorted(edges) == [("in:a", "op:y"), ("op:y", "sig:y")]


def test_dot_vectors_labels_and_categories(run, circ, tmp_path):
    text = ("input a[3:0] b[3:0] sel\noutput y[3:0] z w k\nwire c[3:0]\n"
            "c = {a[1:0], a[3:2]}\n"
            "y = MUX(sel, c, b)\n"
            "z = a[2]\n"
            "w = REDUCE_OR(b)\n"
            "k = 0\n")
    name = circ(text)
    nodes, edges = dot(run, tmp_path, name)
    assert nodes["in:a"] == "a[3:0]"
    assert nodes["in:b"] == "b[3:0]"
    assert nodes["in:sel"] == "sel"
    assert nodes["sig:c"] == "c[3:0]"
    assert nodes["sig:y"] == "y[3:0]"
    assert nodes["sig:z"] == "z"
    assert nodes["op:c"] == "CONCAT"
    assert nodes["op:y"] == "MUX"
    assert nodes["op:z"] == "BUF"
    assert nodes["op:w"] == "REDUCE_OR"
    assert nodes["op:k"] == "BUF"
    assert set(edges) == {
        ("in:a", "op:c"), ("op:c", "sig:c"),
        ("in:sel", "op:y"), ("sig:c", "op:y"), ("in:b", "op:y"), ("op:y", "sig:y"),
        ("in:a", "op:z"), ("op:z", "sig:z"),
        ("in:b", "op:w"), ("op:w", "sig:w"),
        ("op:k", "sig:k"),
    }


def test_dot_vector_nonzero_lsb_label(run, circ, tmp_path):
    name = circ("input v[7:4]\noutput y[3:0]\ny = v\n")
    nodes, edges = dot(run, tmp_path, name)
    assert nodes["in:v"] == "v[7:4]"
    assert nodes["sig:y"] == "y[3:0]"


def test_dot_nested_expression_deps(run, circ, tmp_path):
    name = circ("input a b c\noutput y\ny = XOR(a, NOT(AND(b, c)))\n")
    nodes, edges = dot(run, tmp_path, name)
    assert nodes["op:y"] == "XOR"
    assert set(edges) == {("in:a", "op:y"), ("in:b", "op:y"),
                          ("in:c", "op:y"), ("op:y", "sig:y")}


def test_dot_invalid_circuit(run, circ, tmp_path):
    name = circ("input a\noutput y\ny = AND(a, q)\n")
    err_json(run, "dot", name, "-o", "o.dot", etype="UndefinedNameError", code=3,
             command="dot")
