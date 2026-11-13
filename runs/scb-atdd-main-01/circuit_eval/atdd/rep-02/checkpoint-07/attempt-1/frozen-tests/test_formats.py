"""Part 5 acceptance tests: JSON and BENCH input formats, --format flag."""
import copy
import itertools
import json

import pytest


def sig(n, msb=0, lsb=0):
    return {"name": n, "msb": msb, "lsb": lsb}


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", "%s=%s" % (k, v)]
    return args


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


@pytest.fixture
def write(tmp_path):
    def _write(content, name):
        if not isinstance(content, str):
            content = json.dumps(content, indent=2)
        (tmp_path / name).write_text(content)
        return name

    return _write


def ok(res, command="check"):
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is True
    assert obj["command"] == command
    return obj


def err(res, code, etype=None, command="check"):
    assert res.code == code, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is False
    assert obj["command"] == command
    assert obj["exit_code"] == code
    if etype is not None:
        assert obj["error"]["type"] == etype, obj
    assert isinstance(obj["error"]["message"], str)
    return obj


def outvals(obj):
    return {o["name"]: o["value"] for o in obj["outputs"]}


# ================================================================ JSON: check

def test_json_adder_check(run, write):
    name = write(ADDER_JSON, "adder.json")
    obj = ok(run("check", name, "--json"))
    assert obj["format"] == "json"
    assert obj["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert obj["outputs"] == [sig("cout"), sig("sum")]


def test_json_check_text_mode_exit_zero(run, write):
    name = write(ADDER_JSON, "adder.json")
    res = run("check", name)
    assert res.code == 0, (res.stdout, res.stderr)


def test_json_check_interface_sorted(run, write):
    c = {
        "format_version": 1,
        "inputs": [sig("zz"), sig("b"), sig("a")],
        "outputs": [sig("y"), sig("x")],
        "wires": [],
        "assignments": [
            {"lhs": "y", "rhs": "AND(zz, b)"},
            {"lhs": "x", "rhs": "OR(a, b)"},
        ],
    }
    obj = ok(run("check", write(c, "s.json"), "--json"))
    assert [s["name"] for s in obj["inputs"]] == ["a", "b", "zz"]
    assert [s["name"] for s in obj["outputs"]] == ["x", "y"]


def test_json_vector_ports(run, write):
    c = {
        "format_version": 1,
        "inputs": [sig("a", 3, 0), sig("b", 3, 0)],
        "outputs": [sig("y", 3, 0), sig("e")],
        "wires": [sig("t", 3, 0)],
        "assignments": [
            {"lhs": "t", "rhs": "XOR(a, b)"},
            {"lhs": "y", "rhs": "NOT(t)"},
            {"lhs": "e", "rhs": "EQ(a, b)"},
        ],
    }
    obj = ok(run("check", write(c, "v.json"), "--json"))
    assert obj["format"] == "json"
    assert obj["inputs"] == [sig("a", 3, 0), sig("b", 3, 0)]
    assert obj["outputs"] == [sig("e"), sig("y", 3, 0)]


def test_json_nonzero_lsb(run, write):
    c = {
        "format_version": 1,
        "inputs": [sig("a", 7, 4)],
        "outputs": [sig("y", 7, 4)],
        "wires": [],
        "assignments": [{"lhs": "y", "rhs": "NOT(a)"}],
    }
    obj = ok(run("check", write(c, "n.json"), "--json"))
    assert obj["inputs"] == [sig("a", 7, 4)]
    assert obj["outputs"] == [sig("y", 7, 4)]


def test_json_rhs_rich_expressions(run, write):
    c = {
        "format_version": 1,
        "inputs": [sig("s"), sig("a", 3, 0), sig("b", 3, 0)],
        "outputs": [sig("y", 3, 0), sig("z", 1, 0), sig("k")],
        "wires": [],
        "assignments": [
            {"lhs": "y", "rhs": "MUX(s, a, b)"},
            {"lhs": "z", "rhs": "{a[3], b[0]}"},
            {"lhs": "k", "rhs": "AND(REDUCE_OR(a), 1)"},
        ],
    }
    ok(run("check", write(c, "r.json"), "--json"))


# ================================================================ JSON: eval

@pytest.mark.parametrize("a,b,cin", list(itertools.product([0, 1], repeat=3)))
def test_json_adder_eval_truth_table(run, write, a, b, cin):
    name = write(ADDER_JSON, "adder.json")
    obj = ok(run("eval", name, *sets(a=a, b=b, cin=cin), "--json"), "eval")
    s = a + b + cin
    assert outvals(obj) == {"sum": str(s & 1), "cout": str(s >> 1)}


def test_json_adder_eval_text(run, write):
    name = write(ADDER_JSON, "adder.json")
    res = run("eval", name, *sets(a=1, b=0, cin=1))
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout == "cout=1\nsum=0\n"


def test_json_eval_vector(run, write):
    c = {
        "format_version": 1,
        "inputs": [sig("a", 3, 0)],
        "outputs": [sig("y", 3, 0)],
        "wires": [],
        "assignments": [{"lhs": "y", "rhs": "NOT(a)"}],
    }
    name = write(c, "v.json")
    res = run("eval", name, "--set", "a=0b1100")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout == "y=0b0011\n"


def test_json_eval_3val(run, write):
    name = write(ADDER_JSON, "adder.json")
    obj = ok(run("eval", name, "--mode", "3val",
                 *sets(a=0, b=0, cin="X"), "--json"), "eval")
    assert outvals(obj) == {"cout": "0", "sum": "X"}


def test_json_wire_order_independent(run, write):
    c = copy.deepcopy(ADDER_JSON)
    c["assignments"] = list(reversed(c["assignments"]))
    name = write(c, "rev.json")
    obj = ok(run("eval", name, *sets(a=1, b=1, cin=1), "--json"), "eval")
    assert outvals(obj) == {"cout": "1", "sum": "1"}


# ================================================================ JSON: errors

@pytest.mark.parametrize("text", [
    "{",
    "",
    "not json at all",
    '{"format_version": 1, "inputs": [],}',
])
def test_json_parse_error(run, write, text):
    name = write(text, "bad.json")
    err(run("check", name, "--json"), 2, "JsonParseError")


def test_json_parse_error_eval(run, write):
    name = write("{oops", "bad.json")
    err(run("eval", name, "--json"), 2, "JsonParseError", command="eval")


def test_json_parse_error_text_mode_exit_code(run, write):
    name = write("[1, 2", "bad.json")
    res = run("check", name)
    assert res.code == 2


def _mut(fn):
    c = copy.deepcopy(ADDER_JSON)
    fn(c)
    return c


SCHEMA_BAD = {
    "version_2": _mut(lambda c: c.__setitem__("format_version", 2)),
    "version_0": _mut(lambda c: c.__setitem__("format_version", 0)),
    "version_string": _mut(lambda c: c.__setitem__("format_version", "1")),
    "version_missing": _mut(lambda c: c.pop("format_version")),
    "inputs_missing": _mut(lambda c: c.pop("inputs")),
    "outputs_missing": _mut(lambda c: c.pop("outputs")),
    "assignments_missing": _mut(lambda c: c.pop("assignments")),
    "inputs_not_list": _mut(lambda c: c.__setitem__("inputs", "a")),
    "port_missing_msb": _mut(lambda c: c["inputs"][0].pop("msb")),
    "port_missing_name": _mut(lambda c: c["inputs"][0].pop("name")),
    "port_msb_lt_lsb": _mut(lambda c: c["inputs"].__setitem__(
        0, {"name": "a", "msb": 0, "lsb": 1})),
    "port_negative_lsb": _mut(lambda c: c["inputs"].__setitem__(
        0, {"name": "a", "msb": 0, "lsb": -1})),
    "port_msb_string": _mut(lambda c: c["inputs"].__setitem__(
        0, {"name": "a", "msb": "0", "lsb": 0})),
    "port_name_not_string": _mut(lambda c: c["inputs"].__setitem__(
        0, {"name": 5, "msb": 0, "lsb": 0})),
    "assignment_missing_rhs": _mut(lambda c: c["assignments"][0].pop("rhs")),
    "assignment_rhs_not_string": _mut(lambda c: c["assignments"][0].__setitem__(
        "rhs", 5)),
    "assignment_not_object": _mut(lambda c: c["assignments"].__setitem__(0, "t1")),
}


@pytest.mark.parametrize("key", sorted(SCHEMA_BAD))
def test_json_schema_error(run, write, key):
    name = write(SCHEMA_BAD[key], "bad.json")
    err(run("check", name, "--json"), 3, "JsonSchemaError")


def test_json_top_level_not_object(run, write):
    name = write("[1, 2, 3]", "arr.json")
    err(run("check", name, "--json"), 3, "JsonSchemaError")


def test_json_schema_error_eval(run, write):
    name = write(SCHEMA_BAD["version_2"], "bad.json")
    err(run("eval", name, *sets(a=0, b=0, cin=0), "--json"), 3,
        "JsonSchemaError", command="eval")


def test_json_wire_never_assigned(run, write):
    c = _mut(lambda c: c["wires"].append(sig("t4")))
    name = write(c, "u.json")
    err(run("check", name, "--json"), 3)


def test_json_output_never_assigned(run, write):
    c = _mut(lambda c: c["outputs"].append(sig("extra")))
    name = write(c, "u.json")
    err(run("check", name, "--json"), 3)


def test_json_duplicate_lhs(run, write):
    c = _mut(lambda c: c["assignments"].append({"lhs": "t1", "rhs": "OR(a, b)"}))
    name = write(c, "d.json")
    err(run("check", name, "--json"), 3)


def test_json_rhs_syntax_error_is_circ_parse_error(run, write):
    c = _mut(lambda c: c["assignments"][0].__setitem__("rhs", "XOR(a, b"))
    name = write(c, "p.json")
    err(run("check", name, "--json"), 2, "CircParseError")


def test_json_rhs_undefined_name(run, write):
    c = _mut(lambda c: c["assignments"][0].__setitem__("rhs", "XOR(a, nope)"))
    name = write(c, "p.json")
    err(run("check", name, "--json"), 3, "UndefinedNameError")


def test_json_rhs_arity_error(run, write):
    c = _mut(lambda c: c["assignments"][0].__setitem__("rhs", "NOT(a, b)"))
    name = write(c, "p.json")
    err(run("check", name, "--json"), 3, "ArityError")


def test_json_width_mismatch(run, write):
    c = {
        "format_version": 1,
        "inputs": [sig("a", 3, 0)],
        "outputs": [sig("y", 1, 0)],
        "wires": [],
        "assignments": [{"lhs": "y", "rhs": "NOT(a)"}],
    }
    name = write(c, "w.json")
    err(run("check", name, "--json"), 3, "WidthMismatchError")


def test_json_cycle(run, write):
    c = {
        "format_version": 1,
        "inputs": [sig("a")],
        "outputs": [sig("y")],
        "wires": [sig("t")],
        "assignments": [
            {"lhs": "t", "rhs": "AND(a, y)"},
            {"lhs": "y", "rhs": "BUF(t)"},
        ],
    }
    name = write(c, "c.json")
    err(run("check", name, "--json"), 3, "CycleError")


# ================================================================ BENCH: check

def test_bench_adder_check(run, write):
    name = write(ADDER_BENCH, "adder.bench")
    obj = ok(run("check", name, "--json"))
    assert obj["format"] == "bench"
    assert obj["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert obj["outputs"] == [sig("cout"), sig("sum")]


def test_bench_check_text_mode_exit_zero(run, write):
    name = write(ADDER_BENCH, "adder.bench")
    res = run("check", name)
    assert res.code == 0, (res.stdout, res.stderr)


def test_bench_all_operators(run, write):
    text = ("INPUT(a)\nINPUT(b)\nINPUT(c)\n"
            "OUTPUT(o1)\nOUTPUT(o2)\nOUTPUT(o3)\nOUTPUT(o4)\n"
            "OUTPUT(o5)\nOUTPUT(o6)\nOUTPUT(o7)\nOUTPUT(o8)\n"
            "o1 = NOT(a)\no2 = BUF(a)\no3 = AND(a, b, c)\no4 = OR(a, b)\n"
            "o5 = XOR(a, b, c)\no6 = NAND(a, b)\no7 = NOR(a, b, c)\n"
            "o8 = XNOR(a, b)\n")
    obj = ok(run("check", write(text, "ops.bench"), "--json"))
    assert [o["name"] for o in obj["outputs"]] == [
        "o1", "o2", "o3", "o4", "o5", "o6", "o7", "o8"]


def test_bench_comments_and_blank_lines(run, write):
    text = "# header\n\nINPUT(a)\n\n# mid comment\nOUTPUT(y)\n\ny = NOT(a)\n\n"
    obj = ok(run("check", write(text, "c.bench"), "--json"))
    assert obj["inputs"] == [sig("a")]
    assert obj["outputs"] == [sig("y")]


def test_bench_output_declared_before_assignment(run, write):
    # OUTPUT appears before the wire is defined; also wire defined out of order
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = NOT(t)\nt = AND(a, b)\n"
    obj = ok(run("check", write(text, "o.bench"), "--json"))
    assert obj["outputs"] == [sig("y")]


def test_bench_output_references_input(run, write):
    text = "INPUT(a)\nOUTPUT(a)\n"
    obj = ok(run("check", write(text, "i.bench"), "--json"))
    assert obj["inputs"] == [sig("a")]
    assert obj["outputs"] == [sig("a")]


def test_bench_internal_wires_not_outputs(run, write):
    name = write(ADDER_BENCH, "adder.bench")
    obj = ok(run("check", name, "--json"))
    names = [o["name"] for o in obj["outputs"]]
    assert "t1" not in names and "t2" not in names and "t3" not in names


# ================================================================ BENCH: eval

@pytest.mark.parametrize("a,b,cin", list(itertools.product([0, 1], repeat=3)))
def test_bench_adder_eval_truth_table(run, write, a, b, cin):
    name = write(ADDER_BENCH, "adder.bench")
    obj = ok(run("eval", name, *sets(a=a, b=b, cin=cin), "--json"), "eval")
    s = a + b + cin
    assert outvals(obj) == {"sum": str(s & 1), "cout": str(s >> 1)}


def test_bench_adder_eval_text(run, write):
    name = write(ADDER_BENCH, "adder.bench")
    res = run("eval", name, *sets(a=1, b=0, cin=1))
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout == "cout=1\nsum=0\n"


@pytest.mark.parametrize("a,b", list(itertools.product([0, 1], repeat=2)))
def test_bench_operators_eval(run, write, a, b):
    text = ("INPUT(a)\nINPUT(b)\n"
            "OUTPUT(n)\nOUTPUT(f)\nOUTPUT(an)\nOUTPUT(o)\nOUTPUT(x)\n"
            "OUTPUT(na)\nOUTPUT(no)\nOUTPUT(xn)\n"
            "n = NOT(a)\nf = BUF(b)\nan = AND(a, b)\no = OR(a, b)\n"
            "x = XOR(a, b)\nna = NAND(a, b)\nno = NOR(a, b)\nxn = XNOR(a, b)\n")
    name = write(text, "ops.bench")
    obj = ok(run("eval", name, *sets(a=a, b=b), "--json"), "eval")
    assert outvals(obj) == {
        "n": str(1 - a), "f": str(b), "an": str(a & b), "o": str(a | b),
        "x": str(a ^ b), "na": str(1 - (a & b)), "no": str(1 - (a | b)),
        "xn": str(1 - (a ^ b)),
    }


def test_bench_eval_output_is_input(run, write):
    name = write("INPUT(a)\nOUTPUT(a)\n", "i.bench")
    obj = ok(run("eval", name, *sets(a=1), "--json"), "eval")
    assert outvals(obj) == {"a": "1"}


def test_bench_eval_3val(run, write):
    name = write(ADDER_BENCH, "adder.bench")
    obj = ok(run("eval", name, "--mode", "3val",
                 *sets(a=1, b=1, cin="X"), "--json"), "eval")
    assert outvals(obj) == {"cout": "1", "sum": "X"}


def test_bench_eval_missing_input(run, write):
    name = write(ADDER_BENCH, "adder.bench")
    err(run("eval", name, *sets(a=1, b=1), "--json"), 1, "MissingInputError",
        command="eval")


# ================================================================ BENCH: errors

@pytest.mark.parametrize("text", [
    "INPUT(a[0])\nOUTPUT(y)\ny = NOT(a[0])\n",
    "INPUT(a)\nOUTPUT(y[0])\ny[0] = NOT(a)\n",
    "INPUT(a)\nOUTPUT(y)\ny = NOT(a[0])\n",
    "INPUT(a])\nOUTPUT(y)\ny = NOT(a)\n",
])
def test_bench_brackets_rejected(run, write, text):
    name = write(text, "b.bench")
    err(run("check", name, "--json"), 2, "BenchParseError")


@pytest.mark.parametrize("rhs", ["AND(a, 1)", "OR(0, a)", "AND(a, 0b1)",
                                 "1", "0", "XOR(a, 4'b0001)"])
def test_bench_literals_rejected(run, write, rhs):
    text = "INPUT(a)\nOUTPUT(y)\ny = %s\n" % rhs
    name = write(text, "l.bench")
    err(run("check", name, "--json"), 2, "BenchParseError")


@pytest.mark.parametrize("text", [
    "INPUT(a)\nOUTPUT(y)\ny = AND(a, a\n",
    "INPUT(a)\nOUTPUT(y)\ny AND(a, a)\n",
    "INPUT a\nOUTPUT(y)\ny = NOT(a)\n",
    "INPUT(a)\nOUTPUT(y)\nthis is garbage\ny = NOT(a)\n",
    "INPUT(a)\nOUTPUT(y)\ny = \n",
])
def test_bench_syntax_errors(run, write, text):
    name = write(text, "s.bench")
    err(run("check", name, "--json"), 2, "BenchParseError")


def test_bench_parse_error_text_mode_exit_code(run, write):
    name = write("INPUT(a)\nOUTPUT(y)\ny = AND(a, 1)\n", "l.bench")
    res = run("check", name)
    assert res.code == 2


def test_bench_parse_error_eval(run, write):
    name = write("INPUT(a)\nOUTPUT(y)\ny = AND(a, 1)\n", "l.bench")
    err(run("eval", name, *sets(a=1), "--json"), 2, "BenchParseError",
        command="eval")


def test_bench_redefinition(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = AND(a, b)\ny = OR(a, b)\n"
    name = write(text, "r.bench")
    err(run("check", name, "--json"), 3, "RedefinitionError")


def test_bench_redefinition_internal_wire(run, write):
    text = ("INPUT(a)\nINPUT(b)\nOUTPUT(y)\nt = AND(a, b)\nt = OR(a, b)\n"
            "y = NOT(t)\n")
    name = write(text, "r.bench")
    err(run("check", name, "--json"), 3, "RedefinitionError")


def test_bench_redefinition_eval(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = AND(a, b)\ny = OR(a, b)\n"
    name = write(text, "r.bench")
    err(run("eval", name, *sets(a=1, b=1), "--json"), 3, "RedefinitionError",
        command="eval")


def test_bench_output_undefined(run, write):
    text = "INPUT(a)\nOUTPUT(y)\nOUTPUT(z)\ny = NOT(a)\n"
    name = write(text, "u.bench")
    err(run("check", name, "--json"), 3, "UndefinedNameError")


def test_bench_rhs_undefined(run, write):
    text = "INPUT(a)\nOUTPUT(y)\ny = AND(a, nope)\n"
    name = write(text, "u.bench")
    err(run("check", name, "--json"), 3, "UndefinedNameError")


def test_bench_arity_error(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = NOT(a, b)\n"
    name = write(text, "a.bench")
    err(run("check", name, "--json"), 3)


def test_bench_cycle(run, write):
    text = "INPUT(a)\nOUTPUT(y)\nt = AND(a, y)\ny = BUF(t)\n"
    name = write(text, "c.bench")
    err(run("check", name, "--json"), 3, "CycleError")


# ================================================================ --format flag

def test_unknown_extension_check(run, write):
    name = write(ADDER_CIRC, "adder.txt")
    err(run("check", name, "--json"), 1, "UnknownInputFormatError")


def test_unknown_extension_eval(run, write):
    name = write(ADDER_CIRC, "adder.v")
    err(run("eval", name, *sets(a=0, b=0, cin=0), "--json"), 1,
        "UnknownInputFormatError", command="eval")


def test_no_extension(run, write):
    name = write(ADDER_CIRC, "adder")
    err(run("check", name, "--json"), 1, "UnknownInputFormatError")


def test_unknown_extension_explicit_auto(run, write):
    name = write(ADDER_CIRC, "adder.txt")
    err(run("check", name, "--format", "auto", "--json"), 1,
        "UnknownInputFormatError")


def test_unknown_extension_text_mode_exit_code(run, write):
    name = write(ADDER_CIRC, "adder.txt")
    res = run("check", name)
    assert res.code == 1


@pytest.mark.parametrize("fmt,content,expected", [
    ("circ", ADDER_CIRC, "circ"),
    ("json", ADDER_JSON, "json"),
    ("bench", ADDER_BENCH, "bench"),
])
def test_explicit_format_overrides_extension(run, write, fmt, content, expected):
    name = write(content, "adder.txt")
    obj = ok(run("check", name, "--format", fmt, "--json"))
    assert obj["format"] == expected
    assert obj["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert obj["outputs"] == [sig("cout"), sig("sum")]


@pytest.mark.parametrize("fmt,content", [
    ("circ", ADDER_CIRC),
    ("json", ADDER_JSON),
    ("bench", ADDER_BENCH),
])
def test_explicit_format_eval(run, write, fmt, content):
    name = write(content, "adder.dat")
    obj = ok(run("eval", name, "--format", fmt, *sets(a=1, b=1, cin=0),
                 "--json"), "eval")
    assert outvals(obj) == {"cout": "1", "sum": "0"}


@pytest.mark.parametrize("ext,content,expected", [
    ("circ", ADDER_CIRC, "circ"),
    ("json", ADDER_JSON, "json"),
    ("bench", ADDER_BENCH, "bench"),
])
def test_explicit_auto_detects(run, write, ext, content, expected):
    name = write(content, "adder." + ext)
    obj = ok(run("check", name, "--format", "auto", "--json"))
    assert obj["format"] == expected


def test_format_flag_before_file(run, write):
    name = write(ADDER_BENCH, "adder.txt")
    obj = ok(run("check", "--format", "bench", name, "--json"))
    assert obj["format"] == "bench"


def test_explicit_format_mismatch_content(run, write):
    # .json file forced to be parsed as bench -> bench parse error
    name = write(ADDER_JSON, "adder.json")
    err(run("check", name, "--format", "bench", "--json"), 2, "BenchParseError")


def test_explicit_json_on_circ_content(run, write):
    name = write(ADDER_CIRC, "adder.circ")
    err(run("check", name, "--format", "json", "--json"), 2, "JsonParseError")


def test_invalid_format_value(run, write):
    name = write(ADDER_CIRC, "adder.circ")
    res = run("check", name, "--format", "verilog", "--json")
    assert res.code == 1, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is False


def test_circ_check_still_reports_circ(run, write):
    name = write(ADDER_CIRC, "adder.circ")
    obj = ok(run("check", name, "--json"))
    assert obj["format"] == "circ"


def test_json_nonexistent_file(run):
    res = run("check", "missing.json", "--json")
    assert res.code == 1
    assert res.json()["error"]["type"] == "FileNotFoundError"


def test_bench_nonexistent_file(run):
    res = run("check", "missing.bench", "--json")
    assert res.code == 1
    assert res.json()["error"]["type"] == "FileNotFoundError"


# ================================================================ cross-format

@pytest.mark.parametrize("a,b,cin", list(itertools.product([0, 1], repeat=3)))
def test_all_formats_agree(run, write, a, b, cin):
    results = []
    for content, fname in [(ADDER_CIRC, "x.circ"), (ADDER_JSON, "x.json"),
                           (ADDER_BENCH, "x.bench")]:
        name = write(content, fname)
        obj = ok(run("eval", name, *sets(a=a, b=b, cin=cin), "--json"), "eval")
        results.append(obj["outputs"])
    assert results[0] == results[1] == results[2]
