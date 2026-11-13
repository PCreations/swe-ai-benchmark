"""Part 5: JSON and BENCH input formats, --format flag."""
import json

import pytest


def sig(name, msb=0, lsb=0):
    return {"name": name, "msb": msb, "lsb": lsb}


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

ADDER_BENCH = """# Full adder in BENCH format
INPUT(a)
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

ADDER_CIRC = """input a b cin
output sum cout
wire t1 t2 t3
t1 = XOR(a, b)
sum = XOR(t1, cin)
t2 = AND(a, b)
t3 = AND(cin, t1)
cout = OR(t2, t3)
"""


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", "%s=%s" % (k, v)]
    return args


@pytest.fixture
def write(tmp_path):
    def make(name, content):
        p = tmp_path / name
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        p.write_text(content)
        return p

    return make


def check_ok(run, path, fmt, extra=()):
    r = run(["check", path.name, *extra, "--json"], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is True
    assert obj["command"] == "check"
    assert obj["format"] == fmt
    return obj


def err(run, cmd, path, etype, code, extra=()):
    r = run([cmd, path.name, *extra, "--json"], cwd=path.parent)
    assert r.code == code, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["command"] == cmd
    assert obj["exit_code"] == code
    if isinstance(etype, str):
        assert obj["error"]["type"] == etype, obj
    else:
        assert obj["error"]["type"] in etype, obj
    assert isinstance(obj["error"]["message"], str) and obj["error"]["message"]
    return obj


def check_err(run, path, etype, code, extra=()):
    return err(run, "check", path, etype, code, extra)


def eval_outputs(run, path, extra):
    r = run(["eval", path.name, *extra, "--json"], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is True
    return {o["name"]: o["value"] for o in obj["outputs"]}


def adder_ref(a, b, c):
    s = a ^ b ^ c
    co = (a & b) | (c & (a ^ b))
    return {"sum": str(s), "cout": str(co)}


ALL_COMBOS = [(a, b, c) for a in (0, 1) for b in (0, 1) for c in (0, 1)]


# ---------------------------------------------------------------------------
# check: format field
# ---------------------------------------------------------------------------


def test_check_circ_reports_format_circ(run, write):
    p = write("adder.circ", ADDER_CIRC)
    check_ok(run, p, "circ")


def test_check_json_adder(run, write):
    p = write("adder.json", ADDER_JSON)
    obj = check_ok(run, p, "json")
    assert obj["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert obj["outputs"] == [sig("cout"), sig("sum")]


def test_check_json_adder_plain(run, write):
    p = write("adder.json", ADDER_JSON)
    r = run(["check", p.name], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)


def test_check_bench_adder(run, write):
    p = write("adder.bench", ADDER_BENCH)
    obj = check_ok(run, p, "bench")
    assert obj["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert obj["outputs"] == [sig("cout"), sig("sum")]


def test_check_bench_adder_plain(run, write):
    p = write("adder.bench", ADDER_BENCH)
    r = run(["check", p.name], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)


def test_check_json_sorted_ports(run, write):
    doc = {
        "format_version": 1,
        "inputs": [sig("z"), sig("b"), sig("a")],
        "outputs": [sig("y2"), sig("y1")],
        "wires": [],
        "assignments": [
            {"lhs": "y2", "rhs": "AND(z, b)"},
            {"lhs": "y1", "rhs": "OR(a, b)"},
        ],
    }
    obj = check_ok(run, write("c.json", doc), "json")
    assert [s["name"] for s in obj["inputs"]] == ["a", "b", "z"]
    assert [s["name"] for s in obj["outputs"]] == ["y1", "y2"]


def test_check_json_vector_ports(run, write):
    doc = {
        "format_version": 1,
        "inputs": [sig("a", 3, 0), sig("b", 3, 0)],
        "outputs": [sig("y", 3, 0)],
        "wires": [sig("t", 3, 0)],
        "assignments": [
            {"lhs": "t", "rhs": "AND(a, b)"},
            {"lhs": "y", "rhs": "{t[1:0], b[3:2]}"},
        ],
    }
    obj = check_ok(run, write("v.json", doc), "json")
    assert obj["inputs"] == [sig("a", 3, 0), sig("b", 3, 0)]
    assert obj["outputs"] == [sig("y", 3, 0)]


def test_check_bench_comments_blank_lines(run, write):
    text = "# head\n\nINPUT(a)\n  # indented\nINPUT(b)\n\nOUTPUT(y)\ny = NAND(a, b)\n\n"
    obj = check_ok(run, write("c.bench", text), "bench")
    assert obj["inputs"] == [sig("a"), sig("b")]
    assert obj["outputs"] == [sig("y")]


def test_check_bench_output_references_input(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(a)\nOUTPUT(y)\ny = AND(a, b)\n"
    p = write("c.bench", text)
    r = run(["check", p.name, "--json"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["format"] == "bench"
    assert sig("y") in obj["outputs"]


def test_check_bench_all_operators(run, write):
    text = (
        "INPUT(a)\nINPUT(b)\nINPUT(c)\n"
        "OUTPUT(o1)\nOUTPUT(o2)\nOUTPUT(o3)\nOUTPUT(o4)\n"
        "OUTPUT(o5)\nOUTPUT(o6)\nOUTPUT(o7)\nOUTPUT(o8)\n"
        "o1 = NOT(a)\n"
        "o2 = BUF(b)\n"
        "o3 = AND(a, b, c)\n"
        "o4 = OR(a, b)\n"
        "o5 = XOR(a, b, c)\n"
        "o6 = NAND(a, b)\n"
        "o7 = NOR(a, c)\n"
        "o8 = XNOR(a, b, c)\n"
    )
    obj = check_ok(run, write("ops.bench", text), "bench")
    assert [s["name"] for s in obj["outputs"]] == sorted(
        ["o%d" % i for i in range(1, 9)]
    )


# ---------------------------------------------------------------------------
# eval on new formats
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("a,b,c", ALL_COMBOS)
def test_eval_json_adder_truth_table(run, write, a, b, c):
    p = write("adder.json", ADDER_JSON)
    assert eval_outputs(run, p, sets(a=a, b=b, cin=c)) == adder_ref(a, b, c)


@pytest.mark.parametrize("a,b,c", ALL_COMBOS)
def test_eval_bench_adder_truth_table(run, write, a, b, c):
    p = write("adder.bench", ADDER_BENCH)
    assert eval_outputs(run, p, sets(a=a, b=b, cin=c)) == adder_ref(a, b, c)


def test_eval_json_adder_text(run, write):
    p = write("adder.json", ADDER_JSON)
    r = run(["eval", p.name, *sets(a=1, b=0, cin=1)], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "cout=1\nsum=0\n"


def test_eval_bench_adder_text(run, write):
    p = write("adder.bench", ADDER_BENCH)
    r = run(["eval", p.name, *sets(a=1, b=0, cin=1)], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "cout=1\nsum=0\n"


def test_eval_json_vectors(run, write):
    doc = {
        "format_version": 1,
        "inputs": [sig("a", 3, 0)],
        "outputs": [sig("y", 3, 0)],
        "wires": [],
        "assignments": [{"lhs": "y", "rhs": "{a[1:0], a[3:2]}"}],
    }
    p = write("v.json", doc)
    r = run(["eval", p.name, *sets(a="0b1101")], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "y=0b0111\n"


def test_eval_bench_operators(run, write):
    text = (
        "INPUT(a)\nINPUT(b)\nINPUT(c)\n"
        "OUTPUT(o1)\nOUTPUT(o2)\nOUTPUT(o3)\nOUTPUT(o4)\n"
        "OUTPUT(o5)\nOUTPUT(o6)\nOUTPUT(o7)\nOUTPUT(o8)\n"
        "o1 = NOT(a)\n"
        "o2 = BUF(b)\n"
        "o3 = AND(a, b, c)\n"
        "o4 = OR(a, b)\n"
        "o5 = XOR(a, b, c)\n"
        "o6 = NAND(a, b)\n"
        "o7 = NOR(a, c)\n"
        "o8 = XNOR(a, b, c)\n"
    )
    p = write("ops.bench", text)
    out = eval_outputs(run, p, sets(a=1, b=1, c=0))
    assert out == {
        "o1": "0",
        "o2": "1",
        "o3": "0",
        "o4": "1",
        "o5": "0",
        "o6": "0",
        "o7": "0",
        "o8": "1",
    }


def test_eval_bench_wire_used_before_definition(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = NOT(t)\nt = AND(a, b)\n"
    p = write("c.bench", text)
    assert eval_outputs(run, p, sets(a=1, b=1)) == {"y": "0"}


def test_eval_bench_3val(run, write):
    p = write("c.bench", "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = AND(a, b)\n")
    r = run(["eval", p.name, "--mode", "3val", *sets(a=0, b="X")], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert r.out == "y=0\n"


def test_eval_bench_missing_input(run, write):
    p = write("c.bench", "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = AND(a, b)\n")
    err(run, "eval", p, "MissingInputError", 1, extra=sets(a=1))


# ---------------------------------------------------------------------------
# --format flag
# ---------------------------------------------------------------------------


def test_format_auto_explicit(run, write):
    p = write("adder.bench", ADDER_BENCH)
    check_ok(run, p, "bench", extra=["--format", "auto"])


@pytest.mark.parametrize(
    "fmt,content",
    [("circ", ADDER_CIRC), ("json", json.dumps(ADDER_JSON)), ("bench", ADDER_BENCH)],
)
def test_format_override_unknown_extension(run, write, fmt, content):
    p = write("adder.txt", content)
    obj = check_ok(run, p, fmt, extra=["--format", fmt])
    assert [s["name"] for s in obj["outputs"]] == ["cout", "sum"]


def test_format_override_beats_extension(run, write):
    p = write("adder.circ", ADDER_BENCH)
    check_ok(run, p, "bench", extra=["--format", "bench"])


def test_format_flag_before_file(run, write):
    p = write("adder.txt", json.dumps(ADDER_JSON))
    r = run(["check", "--format", "json", p.name, "--json"], cwd=p.parent)
    assert r.code == 0, (r.out, r.err)
    assert json.loads(r.out)["format"] == "json"


def test_format_override_eval(run, write):
    p = write("adder.data", ADDER_BENCH)
    out = eval_outputs(run, p, ["--format", "bench", *sets(a=1, b=1, cin=0)])
    assert out == {"cout": "1", "sum": "0"}


def test_format_wrong_explicit_format_is_parse_error(run, write):
    p = write("adder.circ", ADDER_CIRC)
    check_err(run, p, "JsonParseError", 2, extra=["--format", "json"])


def test_unknown_extension_check(run, write):
    p = write("adder.txt", ADDER_CIRC)
    check_err(run, p, "UnknownInputFormatError", 1)


def test_unknown_extension_explicit_auto(run, write):
    p = write("adder.txt", ADDER_CIRC)
    check_err(run, p, "UnknownInputFormatError", 1, extra=["--format", "auto"])


def test_unknown_extension_eval(run, write):
    p = write("adder.v", ADDER_CIRC)
    err(run, "eval", p, "UnknownInputFormatError", 1, extra=sets(a=0, b=0, cin=0))


def test_unknown_extension_plain_exit_code(run, write):
    p = write("adder.txt", ADDER_CIRC)
    r = run(["check", p.name], cwd=p.parent)
    assert r.code == 1


def test_invalid_format_value(run, write):
    p = write("adder.circ", ADDER_CIRC)
    r = run(["check", p.name, "--format", "verilog", "--json"], cwd=p.parent)
    assert r.code == 1, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["error"]["type"] == "CliUsageError"


# ---------------------------------------------------------------------------
# JSON errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["{", "", "not json", '{"format_version": 1,}', "[1, 2"],
)
def test_json_parse_error(run, write, text):
    check_err(run, write("bad.json", text), "JsonParseError", 2)


def test_json_parse_error_plain_exit(run, write):
    p = write("bad.json", "{")
    r = run(["check", p.name], cwd=p.parent)
    assert r.code == 2


def _doc(**over):
    d = json.loads(json.dumps(ADDER_JSON))
    d.update(over)
    return d


def _without(key):
    d = json.loads(json.dumps(ADDER_JSON))
    del d[key]
    return d


@pytest.mark.parametrize(
    "doc",
    [
        _doc(format_version=2),
        _doc(format_version=0),
        _doc(format_version="1"),
        _without("format_version"),
        _without("inputs"),
        _without("outputs"),
        _without("assignments"),
        _doc(inputs="a"),
        _doc(assignments={"lhs": "t1", "rhs": "a"}),
        [1, 2, 3],
    ],
    ids=[
        "version2",
        "version0",
        "version_string",
        "no_version",
        "no_inputs",
        "no_outputs",
        "no_assignments",
        "inputs_not_list",
        "assignments_not_list",
        "top_level_array",
    ],
)
def test_json_schema_errors(run, write, doc):
    check_err(run, write("bad.json", doc), "JsonSchemaError", 3)


@pytest.mark.parametrize(
    "port",
    [
        {"name": "a", "msb": 0, "lsb": 1},
        {"name": "a", "msb": 0, "lsb": -1},
        {"name": "a", "msb": "0", "lsb": 0},
        {"name": "a", "msb": 0},
        {"msb": 0, "lsb": 0},
        {"name": 5, "msb": 0, "lsb": 0},
        "a",
    ],
    ids=["msb_lt_lsb", "negative", "msb_string", "no_lsb", "no_name", "name_int", "port_string"],
)
def test_json_bad_port(run, write, port):
    doc = {
        "format_version": 1,
        "inputs": [port, sig("b")],
        "outputs": [sig("y")],
        "wires": [],
        "assignments": [{"lhs": "y", "rhs": "BUF(b)"}],
    }
    check_err(run, write("bad.json", doc), "JsonSchemaError", 3)


@pytest.mark.parametrize(
    "assign",
    [
        {"lhs": "y"},
        {"rhs": "BUF(b)"},
        {"lhs": "y", "rhs": 5},
        {"lhs": 1, "rhs": "BUF(b)"},
        "y = BUF(b)",
    ],
    ids=["no_rhs", "no_lhs", "rhs_int", "lhs_int", "string"],
)
def test_json_bad_assignment(run, write, assign):
    doc = {
        "format_version": 1,
        "inputs": [sig("b")],
        "outputs": [sig("y")],
        "wires": [],
        "assignments": [assign],
    }
    check_err(run, write("bad.json", doc), "JsonSchemaError", 3)


def test_json_unassigned_wire(run, write):
    doc = _doc(assignments=ADDER_JSON["assignments"][:-1])  # cout missing
    check_err(
        run, write("bad.json", doc), ("JsonSchemaError", "UnassignedSignalError"), 3
    )


def test_json_duplicate_assignment(run, write):
    doc = _doc(assignments=ADDER_JSON["assignments"] + [{"lhs": "t1", "rhs": "OR(a, b)"}])
    check_err(
        run,
        write("bad.json", doc),
        ("JsonSchemaError", "MultipleAssignmentError"),
        3,
    )


def test_json_rhs_syntax_error(run, write):
    doc = _doc()
    doc["assignments"][0]["rhs"] = "XOR(a, b"
    check_err(run, write("bad.json", doc), "CircParseError", 2)


def test_json_rhs_undefined_name(run, write):
    doc = _doc()
    doc["assignments"][0]["rhs"] = "XOR(a, nope)"
    check_err(run, write("bad.json", doc), "UndefinedNameError", 3)


def test_json_rhs_arity_error(run, write):
    doc = _doc()
    doc["assignments"][0]["rhs"] = "NOT(a, b)"
    check_err(run, write("bad.json", doc), "ArityError", 3)


def test_json_rhs_width_mismatch(run, write):
    doc = {
        "format_version": 1,
        "inputs": [sig("a", 3, 0)],
        "outputs": [sig("y")],
        "wires": [],
        "assignments": [{"lhs": "y", "rhs": "BUF(a)"}],
    }
    check_err(run, write("bad.json", doc), "WidthMismatchError", 3)


def test_json_cycle(run, write):
    doc = {
        "format_version": 1,
        "inputs": [sig("a")],
        "outputs": [sig("y")],
        "wires": [sig("t")],
        "assignments": [
            {"lhs": "t", "rhs": "AND(a, y)"},
            {"lhs": "y", "rhs": "BUF(t)"},
        ],
    }
    check_err(run, write("bad.json", doc), "CycleError", 3)


# ---------------------------------------------------------------------------
# BENCH errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "INPUT(a[0])\nOUTPUT(y)\ny = BUF(a[0])\n",
        "INPUT(a)\nOUTPUT(y[0])\ny[0] = BUF(a)\n",
        "INPUT(a)\nOUTPUT(y)\ny = BUF(a[0])\n",
        "INPUT(a)\nOUTPUT(y)\ny = BUF(a])\n",
    ],
    ids=["input_bracket", "output_bracket", "rhs_bracket", "stray_close_bracket"],
)
def test_bench_brackets_rejected(run, write, text):
    check_err(run, write("bad.bench", text), "BenchParseError", 2)


@pytest.mark.parametrize(
    "rhs",
    ["AND(a, 1)", "OR(0, a)", "0", "1", "AND(a, 0b1)", "BUF(1'b1)"],
)
def test_bench_literals_rejected(run, write, rhs):
    text = "INPUT(a)\nOUTPUT(y)\ny = %s\n" % rhs
    check_err(run, write("bad.bench", text), "BenchParseError", 2)


@pytest.mark.parametrize(
    "text",
    [
        "INPUT(a)\nOUTPUT(y)\ny = AND(a, a\n",
        "INPUT(a\nOUTPUT(y)\ny = BUF(a)\n",
        "INPUT(a)\nOUTPUT(y)\ny AND(a, a)\n",
        "INPUT(a)\nOUTPUT(y)\ny =\n",
        "INPUT(a)\nOUTPUT(y)\ny = a & a\n",
    ],
    ids=["unclosed_paren", "unclosed_input", "missing_eq", "empty_rhs", "infix_op"],
)
def test_bench_syntax_errors(run, write, text):
    check_err(run, write("bad.bench", text), "BenchParseError", 2)


def test_bench_parse_error_plain_exit(run, write):
    p = write("bad.bench", "INPUT(a[0])\nOUTPUT(y)\ny = BUF(a[0])\n")
    r = run(["check", p.name], cwd=p.parent)
    assert r.code == 2


def test_bench_redefinition(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = AND(a, b)\ny = OR(a, b)\n"
    check_err(run, write("bad.bench", text), "RedefinitionError", 3)


def test_bench_redefinition_wire(run, write):
    text = "INPUT(a)\nOUTPUT(y)\nt = NOT(a)\nt = BUF(a)\ny = BUF(t)\n"
    check_err(run, write("bad.bench", text), "RedefinitionError", 3)


def test_bench_output_undefined(run, write):
    text = "INPUT(a)\nOUTPUT(y)\nOUTPUT(z)\ny = BUF(a)\n"
    check_err(run, write("bad.bench", text), "UndefinedNameError", 3)


def test_bench_rhs_undefined(run, write):
    text = "INPUT(a)\nOUTPUT(y)\ny = AND(a, ghost)\n"
    check_err(run, write("bad.bench", text), "UndefinedNameError", 3)


@pytest.mark.parametrize(
    "rhs", ["AND(a)", "OR(a)", "XOR(a)", "NAND(a)", "NOR(a)", "XNOR(a)", "NOT(a, b)", "BUF(a, b)"]
)
def test_bench_arity(run, write, rhs):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = %s\n" % rhs
    check_err(run, write("bad.bench", text), "ArityError", 3)


def test_bench_cycle(run, write):
    text = "INPUT(a)\nOUTPUT(y)\nt = AND(a, y)\ny = BUF(t)\n"
    check_err(run, write("bad.bench", text), "CycleError", 3)
