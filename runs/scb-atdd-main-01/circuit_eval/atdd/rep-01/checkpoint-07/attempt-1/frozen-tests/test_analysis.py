"""Part 6: analysis commands stats, lint and dot."""
import json
import re

import pytest

ADDER_CIRC = """input a b cin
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


def _sig(name, msb=0, lsb=0):
    return {"name": name, "msb": msb, "lsb": lsb}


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

HIST_KEYS = {"AND", "BUF", "CONCAT", "EQ", "MUX", "NAND", "NOR", "NOT", "OR",
             "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "XOR", "XNOR"}

ADDER_HIST = {"AND": 2, "BUF": 0, "CONCAT": 0, "EQ": 0, "MUX": 0, "NAND": 0,
              "NOR": 0, "NOT": 0, "OR": 1, "REDUCE_AND": 0, "REDUCE_OR": 0,
              "REDUCE_XOR": 0, "XOR": 2, "XNOR": 0}


@pytest.fixture
def write(tmp_path):
    def make(name, content):
        p = tmp_path / name
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        p.write_text(content)
        return p

    return make


def ok_json(run, cmd, path, extra=()):
    r = run([cmd, path.name, *extra, "--json"], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is True
    assert obj["command"] == cmd
    return obj


def err_json(run, cmd, path, etype, code, extra=()):
    r = run([cmd, path.name, *extra, "--json"], cwd=path.parent)
    assert r.code == code, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["command"] == cmd
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype, obj
    for k in ("message", "file", "line", "col"):
        assert k in obj["error"]
    return obj


# ---------------------------------------------------------------------------
# stats
# ---------------------------------------------------------------------------


def stats(run, path, extra=()):
    return ok_json(run, "stats", path, extra)


def test_stats_adder_example(run, write):
    p = write("adder.circ", ADDER_CIRC)
    obj = stats(run, p)
    assert obj["inputs_count"] == 3
    assert obj["outputs_count"] == 2
    assert obj["wires_count"] == 3
    assert obj["assignments_count"] == 5
    assert obj["edges_count"] == 10
    assert obj["depth"] == 3
    assert obj["op_histogram"] == ADDER_HIST


@pytest.mark.parametrize("name,content", [
    ("adder.bench", ADDER_BENCH),
    ("adder.json", ADDER_JSON),
])
def test_stats_other_formats(run, write, name, content):
    p = write(name, content)
    obj = stats(run, p)
    assert obj["inputs_count"] == 3
    assert obj["outputs_count"] == 2
    assert obj["wires_count"] == 3
    assert obj["assignments_count"] == 5
    assert obj["edges_count"] == 10
    assert obj["depth"] == 3
    assert obj["op_histogram"] == ADDER_HIST


def test_stats_format_override(run, write):
    p = write("adder.txt", ADDER_BENCH)
    obj = stats(run, p, ["--format", "bench"])
    assert obj["assignments_count"] == 5
    assert obj["edges_count"] == 10


def test_stats_duplicate_refs_counted(run, write):
    p = write("t.circ", "input a\noutput y\ny = AND(a, a)\n")
    obj = stats(run, p)
    assert obj["edges_count"] == 2
    assert obj["depth"] == 1
    assert obj["op_histogram"]["AND"] == 1


def test_stats_vectors_count_as_one_and_index_deps(run, write):
    text = """input a[3:0] b[3:0]
input s
output y[3:0]
output z
wire w[1:0]
w = a[3:2]
y = MUX(s, a, b)
z = XOR(w[0], b[1], a[0])
"""
    p = write("t.circ", text)
    obj = stats(run, p)
    assert obj["inputs_count"] == 3
    assert obj["outputs_count"] == 2
    assert obj["wires_count"] == 1
    assert obj["assignments_count"] == 3
    # w: a (1); y: s,a,b (3); z: w,b,a (3)
    assert obj["edges_count"] == 7
    assert obj["depth"] == 2
    h = obj["op_histogram"]
    assert h["BUF"] == 1
    assert h["MUX"] == 1
    assert h["XOR"] == 1


def test_stats_histogram_all_categories(run, write):
    text = """input a b c
input v[3:0]
output o1 o2 o3 o4 o5 o6 o7 o8 o9 o10 o11 o12 o13 o14 o15 o16
output cc[1:0]
o1 = a
o2 = v[2]
o3 = 1
o4 = NOT(a)
o5 = AND(a, b)
o6 = OR(a, b)
o7 = XOR(a, b)
o8 = NAND(a, b)
o9 = NOR(a, b)
o10 = XNOR(a, b)
o11 = MUX(a, b, c)
o12 = REDUCE_AND(v)
o13 = REDUCE_OR(v)
o14 = REDUCE_XOR(v)
o15 = EQ(a, b)
o16 = AND(a, b, c)
cc = {a, b}
"""
    p = write("t.circ", text)
    obj = stats(run, p)
    h = obj["op_histogram"]
    assert HIST_KEYS <= set(h)
    exp = {"BUF": 3, "CONCAT": 1, "NOT": 1, "AND": 2, "OR": 1, "XOR": 1,
           "NAND": 1, "NOR": 1, "XNOR": 1, "MUX": 1, "REDUCE_AND": 1,
           "REDUCE_OR": 1, "REDUCE_XOR": 1, "EQ": 1}
    for k, v in exp.items():
        assert h[k] == v, (k, h)
    assert obj["assignments_count"] == 17
    assert obj["inputs_count"] == 4
    assert obj["outputs_count"] == 17
    assert obj["wires_count"] == 0
    # o1 1, o2 1, o3 0, o4 1, o5-o10 2*6, o11 3, o12-o14 1*3, o15 2, o16 3, cc 2
    assert obj["edges_count"] == 1 + 1 + 0 + 1 + 12 + 3 + 3 + 2 + 3 + 2
    assert obj["depth"] == 1


def test_stats_slice_and_concat_buf(run, write):
    text = """input a[3:0]
output y[3:0] z[1:0]
y = {a[1:0], a[3:2]}
z = a[3:2]
"""
    p = write("t.circ", text)
    obj = stats(run, p)
    assert obj["op_histogram"]["CONCAT"] == 1
    assert obj["op_histogram"]["BUF"] == 1
    assert obj["edges_count"] == 3


def test_stats_depth_chain(run, write):
    text = """input a b
output y
wire t1 t2 t3
t1 = NOT(a)
t2 = NOT(t1)
t3 = AND(t2, b)
y = OR(t3, a)
"""
    p = write("t.circ", text)
    obj = stats(run, p)
    assert obj["depth"] == 4
    assert obj["op_histogram"]["NOT"] == 2


def test_stats_literal_only_depth_one(run, write):
    p = write("t.circ", "input a\noutput y\ny = 1\n")
    obj = stats(run, p)
    assert obj["depth"] == 1
    assert obj["edges_count"] == 0
    assert obj["op_histogram"]["BUF"] == 1
    assert obj["assignments_count"] == 1


def test_stats_literal_wire_chain_depth(run, write):
    text = """input a
output y
wire k
k = 0
y = NOT(k)
"""
    p = write("t.circ", text)
    obj = stats(run, p)
    assert obj["depth"] == 2


def test_stats_plain_text_exit_zero(run, write):
    p = write("adder.circ", ADDER_CIRC)
    r = run(["stats", p.name], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out.strip()


def test_stats_validation_error(run, write):
    p = write("t.circ", "input a\noutput y\ny = AND(a, q)\n")
    err_json(run, "stats", p, "UndefinedNameError", 3)


def test_stats_parse_error(run, write):
    p = write("t.circ", "input a\noutput y\ny = AND(a,\n")
    r = run(["stats", p.name, "--json"], cwd=p.parent)
    assert r.code == 2, (r.out, r.err)
    assert json.loads(r.out)["ok"] is False


# ---------------------------------------------------------------------------
# lint
# ---------------------------------------------------------------------------


def lint(run, path, extra=()):
    obj = ok_json(run, "lint", path, extra)
    assert isinstance(obj["warnings"], list)
    return obj["warnings"]


def wkey(w):
    return (w["type"], w["name"] if w["name"] is not None else "")


def test_lint_unused_input_example(run, write):
    text = """input a b c
output y
wire t
t = AND(a, b)
y = NOT(t)
"""
    p = write("unused.circ", text)
    ws = lint(run, p)
    assert ws == [{"type": "UnusedInputWarning", "name": "c",
                   "message": "input 'c' is not used by any output"}]


def test_lint_constant_output_example(run, write):
    p = write("const.circ", "input a b\noutput y\ny = 1\n")
    ws = lint(run, p)
    assert ws == [
        {"type": "ConstantOutputWarning", "name": "y",
         "message": "output 'y' is constant", "value": "1"},
        {"type": "UnusedInputWarning", "name": "a",
         "message": "input 'a' is not used by any output"},
        {"type": "UnusedInputWarning", "name": "b",
         "message": "input 'b' is not used by any output"},
    ]


def test_lint_skipped_example(run, write):
    p = write("many_inputs.circ", "input a[19:0]\noutput y\ny = REDUCE_XOR(a)\n")
    ws = lint(run, p, ["--max-input-bits", "16"])
    assert len(ws) == 1
    w = ws[0]
    assert w["type"] == "ConstantOutputCheckSkippedWarning"
    assert w["name"] is None
    assert re.search(r"(?<!\d)20(?!\d)", w["message"])
    assert re.search(r"(?<!\d)16(?!\d)", w["message"])


def test_lint_default_limit_is_16(run, write):
    p = write("t.circ", "input a[19:0]\noutput y\ny = REDUCE_XOR(a)\n")
    ws = lint(run, p)
    assert [w["type"] for w in ws] == ["ConstantOutputCheckSkippedWarning"]
    assert re.search(r"(?<!\d)16(?!\d)", ws[0]["message"])


def test_lint_clean_circuit_no_warnings(run, write):
    p = write("adder.circ", ADDER_CIRC)
    assert lint(run, p) == []


def test_lint_limit_boundary_inclusive(run, write):
    text = "input a[3:0]\noutput y\ny = REDUCE_AND({a[3:1], 0})\n"
    p = write("t.circ", text)
    ws = lint(run, p, ["--max-input-bits", "4"])
    assert ws == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "0"}]


def test_lint_limit_exceeded_by_one(run, write):
    text = "input a[3:0]\noutput y\ny = REDUCE_AND({a[3:1], 0})\n"
    p = write("t.circ", text)
    ws = lint(run, p, ["--max-input-bits", "3"])
    assert len(ws) == 1
    assert ws[0]["type"] == "ConstantOutputCheckSkippedWarning"
    assert ws[0]["name"] is None
    assert re.search(r"(?<!\d)4(?!\d)", ws[0]["message"])
    assert re.search(r"(?<!\d)3(?!\d)", ws[0]["message"])


def test_lint_skipped_still_reports_unused(run, write):
    text = "input a b c\noutput y\ny = AND(a, b)\n"
    p = write("t.circ", text)
    ws = lint(run, p, ["--max-input-bits", "2"])
    assert [wkey(w) for w in ws] == [
        ("ConstantOutputCheckSkippedWarning", ""),
        ("UnusedInputWarning", "c"),
    ]
    assert ws[1]["message"] == "input 'c' is not used by any output"


def test_lint_computed_constants(run, write):
    text = """input a b
output p q r
p = XOR(a, a)
q = OR(b, NOT(b))
r = AND(a, b)
"""
    p = write("t.circ", text)
    ws = lint(run, p)
    assert ws == [
        {"type": "ConstantOutputWarning", "name": "p",
         "message": "output 'p' is constant", "value": "0"},
        {"type": "ConstantOutputWarning", "name": "q",
         "message": "output 'q' is constant", "value": "1"},
    ]


def test_lint_vector_constant_value(run, write):
    text = """input a
output y[3:0] z[1:0]
y = {AND(a, NOT(a)), 1, 0b10}
z = {a, 0}
"""
    p = write("t.circ", text)
    ws = lint(run, p)
    assert ws == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "0b0110"}]


def test_lint_vector_constant_zero_padded(run, write):
    p = write("t.circ", "input a\noutput y[4:0]\ny = {0b00, a, NOT(a), XOR(a, a)}\n")
    ws = lint(run, p)
    assert ws == []
    p2 = write("u.circ", "input a\noutput y[4:0]\ny = {0b0001, XOR(a, a)}\n")
    ws = lint(run, p2)
    assert ws == [{"type": "ConstantOutputWarning", "name": "y",
                   "message": "output 'y' is constant", "value": "0b00010"}]


def test_lint_input_used_only_by_dead_wire_is_unused(run, write):
    text = """input a b
output y
wire dead
dead = NOT(b)
y = NOT(a)
"""
    p = write("t.circ", text)
    ws = lint(run, p)
    assert ws == [{"type": "UnusedInputWarning", "name": "b",
                   "message": "input 'b' is not used by any output"}]


def test_lint_vector_input_used_via_index(run, write):
    text = """input v[3:0] w[1:0]
output y
y = NOT(v[2])
"""
    p = write("t.circ", text)
    ws = lint(run, p)
    assert ws == [{"type": "UnusedInputWarning", "name": "w",
                   "message": "input 'w' is not used by any output"}]


def test_lint_sorted_and_value_only_on_constant(run, write):
    text = """input z m a
output yb ya yc
yb = 0
ya = 1
yc = NOT(m)
"""
    p = write("t.circ", text)
    ws = lint(run, p)
    assert [wkey(w) for w in ws] == [
        ("ConstantOutputWarning", "ya"),
        ("ConstantOutputWarning", "yb"),
        ("UnusedInputWarning", "a"),
        ("UnusedInputWarning", "z"),
    ]
    assert ws[0]["value"] == "1"
    assert ws[1]["value"] == "0"
    for w in ws[2:]:
        assert "value" not in w


@pytest.mark.parametrize("name,content", [
    ("adder.bench", ADDER_BENCH),
    ("adder.json", ADDER_JSON),
])
def test_lint_other_formats_clean(run, write, name, content):
    p = write(name, content)
    assert lint(run, p) == []


def test_lint_bench_unused(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = NOT(a)\n"
    p = write("t.bench", text)
    assert lint(run, p) == [{"type": "UnusedInputWarning", "name": "b",
                             "message": "input 'b' is not used by any output"}]


def test_lint_validation_error_matches_check(run, write):
    p = write("t.circ", "input a\noutput y\ny = AND(a, q)\n")
    lo = err_json(run, "lint", p, "UndefinedNameError", 3)
    co = err_json(run, "check", p, "UndefinedNameError", 3)
    assert lo["error"] == co["error"]


def test_lint_cycle_error_matches_check(run, write):
    text = "input a\noutput y\nwire t\nt = AND(a, y)\ny = NOT(t)\n"
    p = write("t.circ", text)
    c = run(["check", p.name, "--json"], cwd=p.parent)
    lr = run(["lint", p.name, "--json"], cwd=p.parent)
    assert c.code != 0
    assert lr.code == c.code
    lo, co = json.loads(lr.out), json.loads(c.out)
    assert lo["ok"] is False and lo["command"] == "lint"
    assert lo["error"] == co["error"]


def test_lint_parse_error_matches_check(run, write):
    p = write("t.circ", "input a\noutput y\ny = AND(a,\n")
    c = run(["check", p.name, "--json"], cwd=p.parent)
    lr = run(["lint", p.name, "--json"], cwd=p.parent)
    assert c.code == 2
    assert lr.code == 2
    assert json.loads(lr.out)["error"] == json.loads(c.out)["error"]


def test_lint_plain_text_exit_zero(run, write):
    p = write("const.circ", "input a b\noutput y\ny = 1\n")
    r = run(["lint", p.name], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)


# ---------------------------------------------------------------------------
# dot
# ---------------------------------------------------------------------------

EDGE_RE = re.compile(r'^\s*"?([^"\s]+?)"?\s*->\s*"?([^"\s;\[]+?)"?\s*(\[.*\])?\s*;?\s*$')
LABEL_RE = re.compile(r'label\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,\]]+))')


def run_dot(run, path, out_name, extra=()):
    r = run(["dot", path.name, "-o", out_name, *extra, "--json"], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj == {"ok": True, "command": "dot", "dot_path": out_name}
    return (path.parent / out_name).read_text()


def parse_dot(text):
    lines = [l for l in text.splitlines() if l.strip()]
    assert lines[0].strip() == "digraph circopt {"
    assert lines[-1].strip() == "}"
    body = lines[1:-1]
    assert body == sorted(body)
    edges = set()
    nodes = {}
    for line in body:
        if "->" in line:
            m = EDGE_RE.match(line)
            assert m, line
            edges.add((m.group(1), m.group(2)))
        else:
            s = line.strip()
            m = re.match(r'"?([^"\s\[]+)"?', s)
            assert m, line
            lm = LABEL_RE.search(s)
            if lm:
                nodes[m.group(1)] = lm.group(1) if lm.group(1) is not None else lm.group(2)
    edge_lines = [l for l in body if "->" in l]
    return nodes, edges, edge_lines


ADDER_EDGES = {
    ("in:a", "op:t1"), ("in:b", "op:t1"), ("op:t1", "sig:t1"),
    ("sig:t1", "op:sum"), ("in:cin", "op:sum"), ("op:sum", "sig:sum"),
    ("in:a", "op:t2"), ("in:b", "op:t2"), ("op:t2", "sig:t2"),
    ("in:cin", "op:t3"), ("sig:t1", "op:t3"), ("op:t3", "sig:t3"),
    ("sig:t2", "op:cout"), ("sig:t3", "op:cout"), ("op:cout", "sig:cout"),
}

SUM_EDGES = {
    ("in:a", "op:t1"), ("in:b", "op:t1"), ("op:t1", "sig:t1"),
    ("sig:t1", "op:sum"), ("in:cin", "op:sum"), ("op:sum", "sig:sum"),
}


def test_dot_adder_full(run, write):
    p = write("adder.circ", ADDER_CIRC)
    nodes, edges, _ = parse_dot(run_dot(run, p, "adder.dot"))
    assert edges == ADDER_EDGES
    exp_nodes = {
        "in:a": "a", "in:b": "b", "in:cin": "cin",
        "sig:t1": "t1", "sig:t2": "t2", "sig:t3": "t3",
        "sig:sum": "sum", "sig:cout": "cout",
        "op:t1": "XOR", "op:sum": "XOR", "op:t2": "AND", "op:t3": "AND",
        "op:cout": "OR",
    }
    for k, v in exp_nodes.items():
        assert nodes.get(k) == v, (k, nodes)


def test_dot_file_starts_and_ends_correctly(run, write):
    p = write("adder.circ", ADDER_CIRC)
    text = run_dot(run, p, "adder.dot")
    lines = [l for l in text.splitlines() if l.strip()]
    assert lines[0] == "digraph circopt {"
    assert lines[-1] == "}"


@pytest.mark.parametrize("name,content", [
    ("adder.bench", ADDER_BENCH),
    ("adder.json", ADDER_JSON),
])
def test_dot_other_formats(run, write, name, content):
    p = write(name, content)
    _, edges, _ = parse_dot(run_dot(run, p, "out.dot"))
    assert edges == ADDER_EDGES


def test_dot_format_override(run, write):
    p = write("adder.data", ADDER_BENCH)
    _, edges, _ = parse_dot(run_dot(run, p, "out.dot", ["--format", "bench"]))
    assert edges == ADDER_EDGES


def test_dot_deduplicates_edges(run, write):
    p = write("t.circ", "input a\noutput y\ny = AND(a, a, NOT(a))\n")
    nodes, edges, edge_lines = parse_dot(run_dot(run, p, "t.dot"))
    assert edges == {("in:a", "op:y"), ("op:y", "sig:y")}
    assert len(edge_lines) == 2
    assert nodes["op:y"] == "AND"


def test_dot_vectors_labels_and_index_deps(run, write):
    text = """input v[3:0]
input s
output y[1:0]
output z
wire w[1:0]
w = v[3:2]
y = {w[0], s}
z = v[1]
"""
    p = write("t.circ", text)
    nodes, edges, _ = parse_dot(run_dot(run, p, "t.dot"))
    assert edges == {
        ("in:v", "op:w"), ("op:w", "sig:w"),
        ("sig:w", "op:y"), ("in:s", "op:y"), ("op:y", "sig:y"),
        ("in:v", "op:z"), ("op:z", "sig:z"),
    }
    assert nodes["in:v"] == "v[3:0]"
    assert nodes["in:s"] == "s"
    assert nodes["sig:w"] == "w[1:0]"
    assert nodes["sig:y"] == "y[1:0]"
    assert nodes["sig:z"] == "z"
    assert nodes["op:w"] == "BUF"
    assert nodes["op:y"] == "CONCAT"
    assert nodes["op:z"] == "BUF"


def test_dot_op_labels(run, write):
    text = """input a b c
input v[3:0]
output o1 o2 o3 o4 o5
o1 = 1
o2 = MUX(a, b, c)
o3 = REDUCE_XOR(v)
o4 = XNOR(a, b)
o5 = EQ(a, c)
"""
    p = write("t.circ", text)
    nodes, edges, _ = parse_dot(run_dot(run, p, "t.dot"))
    assert nodes["op:o1"] == "BUF"
    assert nodes["op:o2"] == "MUX"
    assert nodes["op:o3"] == "REDUCE_XOR"
    assert nodes["op:o4"] == "XNOR"
    assert nodes["op:o5"] == "EQ"
    assert ("op:o1", "sig:o1") in edges
    assert not any(t == "op:o1" for _, t in edges)


def test_dot_cone_sum(run, write):
    p = write("adder.circ", ADDER_CIRC)
    nodes, edges, _ = parse_dot(run_dot(run, p, "sum_only.dot", ["--cone", "sum"]))
    assert edges == SUM_EDGES
    for gone in ("sig:t2", "sig:t3", "sig:cout", "op:t2", "op:t3", "op:cout"):
        assert gone not in nodes
    for kept in ("in:a", "in:b", "in:cin", "sig:t1", "op:t1", "sig:sum", "op:sum"):
        assert kept in nodes


def test_dot_cone_excludes_unrelated_inputs(run, write):
    text = """input a b c
output y z
y = AND(a, b)
z = NOT(c)
"""
    p = write("t.circ", text)
    text_out = run_dot(run, p, "t.dot", ["--cone", "y"])
    nodes, edges, _ = parse_dot(text_out)
    assert edges == {("in:a", "op:y"), ("in:b", "op:y"), ("op:y", "sig:y")}
    assert "in:c" not in text_out
    assert "op:z" not in text_out
    assert "sig:z" not in text_out


def test_dot_cone_multiple(run, write):
    p = write("adder.circ", ADDER_CIRC)
    _, edges, _ = parse_dot(run_dot(run, p, "o.dot", ["--cone", "sum,cout"]))
    assert edges == ADDER_EDGES
    _, edges, _ = parse_dot(run_dot(run, p, "c.dot", ["--cone", "cout"]))
    assert edges == ADDER_EDGES - {("sig:t1", "op:sum"), ("in:cin", "op:sum"),
                                   ("op:sum", "sig:sum")}


def test_dot_cone_unknown_output(run, write):
    p = write("adder.circ", ADDER_CIRC)
    r = run(["dot", p.name, "-o", "out.dot", "--cone", "nonexistent", "--json"],
            cwd=p.parent)
    assert r.code == 3, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj == {"ok": False, "command": "dot", "exit_code": 3,
                   "error": {"type": "UndefinedNameError",
                             "message": "unknown output: nonexistent",
                             "file": None, "line": None, "col": None}}


def test_dot_cone_unknown_output_plain_exit(run, write):
    p = write("adder.circ", ADDER_CIRC)
    r = run(["dot", p.name, "-o", "out.dot", "--cone", "sum,bogus"], cwd=p.parent)
    assert r.code == 3


def test_dot_deterministic(run, write):
    p = write("adder.circ", ADDER_CIRC)
    a = run_dot(run, p, "a.dot")
    b = run_dot(run, p, "b.dot")
    assert a == b


def test_dot_plain_exit_zero(run, write):
    p = write("adder.circ", ADDER_CIRC)
    r = run(["dot", p.name, "-o", "plain.dot"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert (p.parent / "plain.dot").read_text().strip().startswith("digraph circopt {")


def test_dot_validation_error(run, write):
    p = write("t.circ", "input a\noutput y\ny = AND(a, q)\n")
    r = run(["dot", p.name, "-o", "t.dot", "--json"], cwd=p.parent)
    assert r.code == 3, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["command"] == "dot"
    assert obj["error"]["type"] == "UndefinedNameError"
