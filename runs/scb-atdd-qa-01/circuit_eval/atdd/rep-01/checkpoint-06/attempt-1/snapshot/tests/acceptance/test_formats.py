"""Part 5 acceptance tests: JSON and BENCH input formats, --format flag."""
import copy
import itertools
import json

import pytest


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
    def _write(name, content):
        if not isinstance(content, str):
            content = json.dumps(content)
        (tmp_path / name).write_text(content)
        return name

    return _write


def sets(**kw):
    args = []
    for k, v in kw.items():
        args += ["--set", f"{k}={v}"]
    return args


def ok_json(r, command):
    assert r.code == 0, (r.out, r.err)
    data = r.json()
    assert data["ok"] is True
    assert data["command"] == command
    return data


def err_json(r, command, code, etype=None):
    assert r.code == code, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["command"] == command
    assert data["exit_code"] == code
    if etype is not None:
        assert data["error"]["type"] == etype
    assert isinstance(data["error"]["message"], str) and data["error"]["message"]
    return data


def omap(data):
    return {o["name"]: o["value"] for o in data["outputs"]}


def adder_ref(a, b, c):
    s = a ^ b ^ c
    co = (a & b) | (c & (a ^ b))
    return {"sum": str(s), "cout": str(co)}


# =====================================================================
# format auto-detection and --format flag
# =====================================================================

def test_check_circ_reports_format_circ(run, write):
    name = write("adder.circ", ADDER_CIRC)
    data = ok_json(run("check", name, "--json"), "check")
    assert data["format"] == "circ"


def test_check_json_auto(run, write):
    name = write("adder.json", ADDER_JSON)
    data = ok_json(run("check", name, "--json"), "check")
    assert data["format"] == "json"
    assert data["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert data["outputs"] == [sig("cout"), sig("sum")]


def test_check_bench_auto(run, write):
    name = write("adder.bench", ADDER_BENCH)
    data = ok_json(run("check", name, "--json"), "check")
    assert data["format"] == "bench"
    assert data["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert data["outputs"] == [sig("cout"), sig("sum")]


@pytest.mark.parametrize("fname,content", [
    ("adder.json", ADDER_JSON), ("adder.bench", ADDER_BENCH), ("adder.circ", ADDER_CIRC),
])
def test_check_text_mode_success(run, write, fname, content):
    name = write(fname, content)
    r = run("check", name)
    assert r.code == 0, (r.out, r.err)


@pytest.mark.parametrize("fname,content,fmt", [
    ("adder.json", ADDER_JSON, "json"),
    ("adder.bench", ADDER_BENCH, "bench"),
    ("adder.circ", ADDER_CIRC, "circ"),
])
def test_explicit_format_auto(run, write, fname, content, fmt):
    name = write(fname, content)
    data = ok_json(run("check", name, "--format", "auto", "--json"), "check")
    assert data["format"] == fmt


@pytest.mark.parametrize("fname,content,fmt", [
    ("adder.json", ADDER_JSON, "json"),
    ("adder.bench", ADDER_BENCH, "bench"),
    ("adder.circ", ADDER_CIRC, "circ"),
])
def test_explicit_matching_format(run, write, fname, content, fmt):
    name = write(fname, content)
    data = ok_json(run("check", name, "--format", fmt, "--json"), "check")
    assert data["format"] == fmt


@pytest.mark.parametrize("content,fmt", [
    (ADDER_JSON, "json"), (ADDER_BENCH, "bench"), (ADDER_CIRC, "circ"),
])
def test_explicit_format_overrides_unknown_extension(run, write, content, fmt):
    name = write("adder.txt", content)
    data = ok_json(run("check", name, "--format", fmt, "--json"), "check")
    assert data["format"] == fmt
    assert data["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert data["outputs"] == [sig("cout"), sig("sum")]


def test_explicit_format_overrides_extension(run, write):
    # file named .json but containing circ text, forced to circ
    name = write("weird.json", ADDER_CIRC)
    data = ok_json(run("check", name, "--format", "circ", "--json"), "check")
    assert data["format"] == "circ"


def test_format_flag_before_file(run, write):
    name = write("adder.txt", ADDER_BENCH)
    data = ok_json(run("check", "--format", "bench", name, "--json"), "check")
    assert data["format"] == "bench"


@pytest.mark.parametrize("fname", ["adder.txt", "adder", "adder.v", "adder.circ.bak"])
def test_unknown_extension_check(run, write, fname):
    name = write(fname, ADDER_CIRC)
    err_json(run("check", name, "--json"), "check", 1, "UnknownInputFormatError")


def test_unknown_extension_explicit_auto(run, write):
    name = write("adder.txt", ADDER_CIRC)
    err_json(run("check", name, "--format", "auto", "--json"), "check", 1,
             "UnknownInputFormatError")


def test_unknown_extension_eval(run, write):
    name = write("adder.txt", ADDER_CIRC)
    err_json(run("eval", name, *sets(a=0, b=0, cin=0), "--json"), "eval", 1,
             "UnknownInputFormatError")


def test_unknown_extension_text_mode(run, write):
    name = write("adder.txt", ADDER_CIRC)
    r = run("check", name)
    assert r.code == 1
    assert "UnknownInputFormatError" in r.err


def test_invalid_format_value(run, write):
    name = write("adder.circ", ADDER_CIRC)
    r = run("check", name, "--format", "verilog", "--json")
    assert r.code == 1, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["exit_code"] == 1


def test_format_mismatch_bench_on_json_content(run, write):
    name = write("adder.txt", ADDER_JSON)
    err_json(run("check", name, "--format", "bench", "--json"), "check", 2,
             "BenchParseError")


def test_format_mismatch_json_on_bench_content(run, write):
    name = write("adder.txt", ADDER_BENCH)
    err_json(run("check", name, "--format", "json", "--json"), "check", 2,
             "JsonParseError")


# =====================================================================
# eval with JSON / BENCH
# =====================================================================

@pytest.mark.parametrize("fname,content", [
    ("adder.json", ADDER_JSON), ("adder.bench", ADDER_BENCH),
])
def test_eval_adder_truth_table(run, write, fname, content):
    name = write(fname, content)
    for a, b, c in itertools.product((0, 1), repeat=3):
        data = ok_json(run("eval", name, *sets(a=a, b=b, cin=c), "--json"), "eval")
        assert omap(data) == adder_ref(a, b, c), (a, b, c)
        assert [o["name"] for o in data["outputs"]] == ["cout", "sum"]


def test_eval_bench_text_output(run, write):
    name = write("adder.bench", ADDER_BENCH)
    r = run("eval", name, *sets(a=1, b=0, cin=1))
    assert r.code == 0, r.err
    assert r.out == "cout=1\nsum=0\n"


def test_eval_json_text_output(run, write):
    name = write("adder.json", ADDER_JSON)
    r = run("eval", name, *sets(a=1, b=1, cin=1))
    assert r.code == 0, r.err
    assert r.out == "cout=1\nsum=1\n"


def test_eval_with_explicit_format(run, write):
    name = write("adder.txt", ADDER_BENCH)
    data = ok_json(run("eval", name, "--format", "bench", *sets(a=1, b=1, cin=0), "--json"),
                   "eval")
    assert omap(data) == {"cout": "1", "sum": "0"}


def test_eval_json_format_explicit(run, write):
    name = write("adder.data", ADDER_JSON)
    data = ok_json(run("eval", name, "--format", "json", *sets(a=0, b=1, cin=0), "--json"),
                   "eval")
    assert omap(data) == {"cout": "0", "sum": "1"}


def test_eval_bench_missing_input(run, write):
    name = write("adder.bench", ADDER_BENCH)
    err_json(run("eval", name, *sets(a=1, b=0), "--json"), "eval", 1, "MissingInputError")


def test_eval_bench_3val(run, write):
    name = write("and.bench", "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = AND(a, b)\n")
    data = ok_json(run("eval", name, "--mode", "3val", *sets(a=0, b="X"), "--json"), "eval")
    assert omap(data) == {"y": "0"}
    data = ok_json(run("eval", name, "--mode", "3val", *sets(a=1, b="X"), "--json"), "eval")
    assert omap(data) == {"y": "X"}


def test_eval_json_3val(run, write):
    name = write("adder.json", ADDER_JSON)
    data = ok_json(run("eval", name, "--mode", "3val", *sets(a=1, b=1, cin="X"), "--json"),
                   "eval")
    assert omap(data) == {"cout": "1", "sum": "X"}


# =====================================================================
# JSON format details
# =====================================================================

VEC_JSON = {
    "format_version": 1,
    "inputs": [sig("sel"), sig("a", 3, 0), sig("b", 3, 0)],
    "outputs": [sig("y", 3, 0), sig("lo", 1, 0)],
    "wires": [sig("t", 3, 0)],
    "assignments": [
        {"lhs": "t", "rhs": "MUX(sel, a, b)"},
        {"lhs": "y", "rhs": "t"},
        {"lhs": "lo", "rhs": "t[1:0]"},
    ],
}


def test_json_vectors_check(run, write):
    name = write("vec.json", VEC_JSON)
    data = ok_json(run("check", name, "--json"), "check")
    assert data["format"] == "json"
    assert data["inputs"] == [sig("a", 3, 0), sig("b", 3, 0), sig("sel")]
    assert data["outputs"] == [sig("lo", 1, 0), sig("y", 3, 0)]


def test_json_vectors_eval(run, write):
    name = write("vec.json", VEC_JSON)
    # MUX(sel, a, b) selects a when sel=1 (same semantics as test_vectors.py)
    data = ok_json(run("eval", name, *sets(sel=1, a="0b0001", b="0b1110"), "--json"), "eval")
    assert omap(data) == {"lo": "0b01", "y": "0b0001"}
    data = ok_json(run("eval", name, *sets(sel=0, a="0b0001", b="0b1110"), "--json"), "eval")
    assert omap(data) == {"lo": "0b10", "y": "0b1110"}


def test_json_nonzero_lsb(run, write):
    doc = {
        "format_version": 1,
        "inputs": [sig("a", 5, 2)],
        "outputs": [sig("y", 5, 2)],
        "wires": [],
        "assignments": [{"lhs": "y", "rhs": "NOT(a)"}],
    }
    name = write("lsb.json", doc)
    data = ok_json(run("check", name, "--json"), "check")
    assert data["inputs"] == [sig("a", 5, 2)]
    assert data["outputs"] == [sig("y", 5, 2)]


def test_json_literals_allowed(run, write):
    doc = {
        "format_version": 1,
        "inputs": [sig("a")],
        "outputs": [sig("y"), sig("z")],
        "wires": [],
        "assignments": [
            {"lhs": "y", "rhs": "AND(a, 1)"},
            {"lhs": "z", "rhs": "0"},
        ],
    }
    name = write("lit.json", doc)
    data = ok_json(run("eval", name, *sets(a=1), "--json"), "eval")
    assert omap(data) == {"y": "1", "z": "0"}


def test_json_empty_wires(run, write):
    doc = {
        "format_version": 1,
        "inputs": [sig("a"), sig("b")],
        "outputs": [sig("y")],
        "wires": [],
        "assignments": [{"lhs": "y", "rhs": "NAND(a, b)"}],
    }
    name = write("e.json", doc)
    data = ok_json(run("eval", name, *sets(a=1, b=1), "--json"), "eval")
    assert omap(data) == {"y": "0"}


@pytest.mark.parametrize("text", [
    "{",
    "",
    "not json",
    '{"format_version": 1, "inputs": [],}',
    "[1, 2",
])
def test_json_parse_error(run, write, text):
    name = write("bad.json", text)
    err_json(run("check", name, "--json"), "check", 2, "JsonParseError")


def test_json_parse_error_eval(run, write):
    name = write("bad.json", "{ nope")
    err_json(run("eval", name, "--json"), "eval", 2, "JsonParseError")


def test_json_parse_error_text_mode(run, write):
    name = write("bad.json", "{")
    r = run("check", name)
    assert r.code == 2
    assert "JsonParseError" in r.err


class Replace:
    """Marker: the mutation replaces the whole document."""

    def __init__(self, value):
        self.value = value


def _mutate(fn):
    doc = copy.deepcopy(ADDER_JSON)
    res = fn(doc)  # in-place mutations may return arbitrary values (e.g. pop)
    return res.value if isinstance(res, Replace) else doc


SCHEMA_BAD = {
    "version_2": lambda d: d.update(format_version=2),
    "version_0": lambda d: d.update(format_version=0),
    "version_string": lambda d: d.update(format_version="1"),
    "version_missing": lambda d: d.pop("format_version"),
    "inputs_missing": lambda d: d.pop("inputs"),
    "outputs_missing": lambda d: d.pop("outputs"),
    "assignments_missing": lambda d: d.pop("assignments"),
    "inputs_not_list": lambda d: d.update(inputs={"name": "a", "msb": 0, "lsb": 0}),
    "assignments_not_list": lambda d: d.update(assignments="t1 = XOR(a, b)"),
    "port_not_object": lambda d: d["inputs"].__setitem__(0, "a"),
    "port_missing_name": lambda d: d["inputs"][0].pop("name"),
    "port_missing_msb": lambda d: d["inputs"][0].pop("msb"),
    "port_missing_lsb": lambda d: d["outputs"][0].pop("lsb"),
    "port_name_int": lambda d: d["inputs"][0].update(name=5),
    "port_msb_string": lambda d: d["inputs"][0].update(msb="0"),
    "port_lsb_float": lambda d: d["inputs"][0].update(lsb=0.5),
    "port_msb_lt_lsb": lambda d: d["inputs"][0].update(msb=0, lsb=1),
    "port_lsb_negative": lambda d: d["inputs"][0].update(msb=0, lsb=-1),
    "assignment_not_object": lambda d: d["assignments"].__setitem__(0, ["t1", "XOR(a, b)"]),
    "assignment_missing_rhs": lambda d: d["assignments"][0].pop("rhs"),
    "assignment_missing_lhs": lambda d: d["assignments"][0].pop("lhs"),
    "assignment_rhs_not_string": lambda d: d["assignments"][0].update(rhs=1),
    "assignment_lhs_not_string": lambda d: d["assignments"][0].update(lhs=["t1"]),
    "top_level_array": lambda d: Replace([d]),
    "top_level_string": lambda d: Replace("circuit"),
}


@pytest.mark.parametrize("key", sorted(SCHEMA_BAD))
def test_json_schema_errors(run, write, key):
    doc = _mutate(SCHEMA_BAD[key])
    name = write("bad.json", json.dumps(doc))
    err_json(run("check", name, "--json"), "check", 3, "JsonSchemaError")


def test_json_schema_error_eval(run, write):
    doc = _mutate(SCHEMA_BAD["version_2"])
    name = write("bad.json", doc)
    err_json(run("eval", name, *sets(a=0, b=0, cin=0), "--json"), "eval", 3, "JsonSchemaError")


def test_json_schema_error_text_mode(run, write):
    doc = _mutate(SCHEMA_BAD["version_2"])
    name = write("bad.json", doc)
    r = run("check", name)
    assert r.code == 3
    assert "JsonSchemaError" in r.err


def test_json_wire_not_assigned(run, write):
    doc = _mutate(lambda d: d["wires"].append(sig("t4")))
    name = write("bad.json", doc)
    err_json(run("check", name, "--json"), "check", 3)


def test_json_output_not_assigned(run, write):
    doc = _mutate(lambda d: d["assignments"].pop())  # drops cout
    name = write("bad.json", doc)
    err_json(run("check", name, "--json"), "check", 3)


def test_json_duplicate_assignment(run, write):
    doc = _mutate(lambda d: d["assignments"].append({"lhs": "sum", "rhs": "AND(a, b)"}))
    name = write("bad.json", doc)
    err_json(run("check", name, "--json"), "check", 3)


def test_json_assignment_to_undeclared(run, write):
    doc = _mutate(lambda d: d["assignments"].append({"lhs": "zz", "rhs": "AND(a, b)"}))
    name = write("bad.json", doc)
    err_json(run("check", name, "--json"), "check", 3)


def test_json_assignment_to_input(run, write):
    doc = _mutate(lambda d: d["assignments"].append({"lhs": "a", "rhs": "NOT(b)"}))
    name = write("bad.json", doc)
    err_json(run("check", name, "--json"), "check", 3)


def test_json_duplicate_port_name(run, write):
    doc = _mutate(lambda d: d["wires"].append(sig("a")))
    name = write("bad.json", doc)
    err_json(run("check", name, "--json"), "check", 3)


@pytest.mark.parametrize("rhs", ["AND(a, b", "AND(a,, b)", "a & b", "", "AND(a, X)"])
def test_json_rhs_parse_error(run, write, rhs):
    doc = _mutate(lambda d: d["assignments"][0].update(rhs=rhs))
    name = write("bad.json", doc)
    err_json(run("check", name, "--json"), "check", 2, "CircParseError")


def test_json_rhs_undefined_name(run, write):
    doc = _mutate(lambda d: d["assignments"][0].update(rhs="XOR(a, nope)"))
    name = write("bad.json", doc)
    err_json(run("check", name, "--json"), "check", 3, "UndefinedNameError")


def test_json_rhs_arity_error(run, write):
    doc = _mutate(lambda d: d["assignments"][0].update(rhs="NOT(a, b)"))
    name = write("bad.json", doc)
    err_json(run("check", name, "--json"), "check", 3, "ArityError")


def test_json_rhs_cycle(run, write):
    doc = _mutate(lambda d: d["assignments"][0].update(rhs="XOR(a, t3)"))
    name = write("bad.json", doc)
    err_json(run("check", name, "--json"), "check", 3, "CycleError")


def test_json_rhs_width_mismatch(run, write):
    doc = {
        "format_version": 1,
        "inputs": [sig("a", 3, 0), sig("b", 1, 0)],
        "outputs": [sig("y", 3, 0)],
        "wires": [],
        "assignments": [{"lhs": "y", "rhs": "AND(a, b)"}],
    }
    name = write("w.json", doc)
    err_json(run("check", name, "--json"), "check", 3, "WidthMismatchError")


def test_json_rhs_index_out_of_bounds(run, write):
    doc = {
        "format_version": 1,
        "inputs": [sig("a", 3, 0)],
        "outputs": [sig("y")],
        "wires": [],
        "assignments": [{"lhs": "y", "rhs": "a[7]"}],
    }
    name = write("w.json", doc)
    err_json(run("check", name, "--json"), "check", 3, "IndexOutOfBoundsError")


# =====================================================================
# BENCH format details
# =====================================================================

def bench_check_ok(run, write, text, name="t.bench"):
    n = write(name, text)
    data = ok_json(run("check", n, "--json"), "check")
    assert data["format"] == "bench"
    return data


def bench_err(run, write, text, code, etype=None, name="t.bench"):
    n = write(name, text)
    return err_json(run("check", n, "--json"), "check", code, etype)


@pytest.mark.parametrize("op,fn", [
    ("AND", lambda xs: int(all(xs))),
    ("OR", lambda xs: int(any(xs))),
    ("XOR", lambda xs: sum(xs) % 2),
    ("NAND", lambda xs: 1 - int(all(xs))),
    ("NOR", lambda xs: 1 - int(any(xs))),
    ("XNOR", lambda xs: 1 - sum(xs) % 2),
])
def test_bench_nary_ops(run, write, op, fn):
    text = (
        "INPUT(a)\nINPUT(b)\nINPUT(c)\nOUTPUT(y2)\nOUTPUT(y3)\n"
        f"y2 = {op}(a, b)\ny3 = {op}(a, b, c)\n"
    )
    name = write("ops.bench", text)
    for a, b, c in itertools.product((0, 1), repeat=3):
        data = ok_json(run("eval", name, *sets(a=a, b=b, c=c), "--json"), "eval")
        assert omap(data) == {"y2": str(fn([a, b])), "y3": str(fn([a, b, c]))}, (op, a, b, c)


def test_bench_unary_ops(run, write):
    name = write("u.bench", "INPUT(a)\nOUTPUT(n)\nOUTPUT(p)\nn = NOT(a)\np = BUF(a)\n")
    for a in (0, 1):
        data = ok_json(run("eval", name, *sets(a=a), "--json"), "eval")
        assert omap(data) == {"n": str(1 - a), "p": str(a)}


def test_bench_comments_and_blank_lines(run, write):
    text = "# header\n\nINPUT(a)\n   \n# another\nINPUT(b)\nOUTPUT(y)\n\ny = AND(a, b)\n# end\n"
    data = bench_check_ok(run, write, text)
    assert data["inputs"] == [sig("a"), sig("b")]
    assert data["outputs"] == [sig("y")]


def test_bench_whitespace_variants(run, write):
    text = "INPUT( a )\nINPUT(b)\nOUTPUT( y )\ny=AND(a,b)\n"
    data = bench_check_ok(run, write, text)
    assert data["inputs"] == [sig("a"), sig("b")]
    assert data["outputs"] == [sig("y")]


def test_bench_output_references_input(run, write):
    name = write("p.bench", "INPUT(a)\nINPUT(b)\nOUTPUT(a)\nOUTPUT(y)\ny = OR(a, b)\n")
    data = ok_json(run("check", name, "--json"), "check")
    assert data["inputs"] == [sig("a"), sig("b")]
    assert sig("y") in data["outputs"]
    data = ok_json(run("eval", name, *sets(a=1, b=0), "--json"), "eval")
    m = omap(data)
    assert m["y"] == "1"


def test_bench_internal_wires_not_outputs(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\nt = AND(a, b)\ny = NOT(t)\n"
    data = bench_check_ok(run, write, text)
    assert data["outputs"] == [sig("y")]
    assert data["inputs"] == [sig("a"), sig("b")]


def test_bench_assignment_order_independent(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = NOT(t)\nt = AND(a, b)\n"
    name = write("o.bench", text)
    data = ok_json(run("eval", name, *sets(a=1, b=1), "--json"), "eval")
    assert omap(data) == {"y": "0"}


def test_bench_output_declared_after_assignment(run, write):
    text = "INPUT(a)\nINPUT(b)\ny = XOR(a, b)\nOUTPUT(y)\n"
    name = write("o.bench", text)
    data = ok_json(run("eval", name, *sets(a=1, b=0), "--json"), "eval")
    assert omap(data) == {"y": "1"}


def test_bench_chained_wires(run, write):
    name = write("f.bench", "INPUT(a)\nOUTPUT(y)\nt = NOT(a)\ny = BUF(t)\n")
    data = ok_json(run("eval", name, *sets(a=0), "--json"), "eval")
    assert omap(data) == {"y": "1"}


@pytest.mark.parametrize("text", [
    "INPUT(a[0])\nOUTPUT(y)\ny = BUF(a[0])\n",
    "INPUT(a)\nOUTPUT(y[0])\ny[0] = BUF(a)\n",
    "INPUT(a)\nOUTPUT(y)\nt[0] = BUF(a)\ny = BUF(a)\n",
    "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = AND(a, b[0])\n",
    "INPUT(a[3:0])\nOUTPUT(y)\ny = BUF(a)\n",
    "INPUT(a)\nOUTPUT(y)\ny = BUF(a])\n",
])
def test_bench_brackets_rejected(run, write, text):
    bench_err(run, write, text, 2, "BenchParseError")


@pytest.mark.parametrize("lit", ["0", "1", "0b1", "1'b0", "0x1"])
def test_bench_literal_in_args_rejected(run, write, lit):
    bench_err(run, write, f"INPUT(a)\nOUTPUT(y)\ny = AND(a, {lit})\n", 2, "BenchParseError")


@pytest.mark.parametrize("lit", ["0", "1"])
def test_bench_literal_rhs_rejected(run, write, lit):
    bench_err(run, write, f"INPUT(a)\nOUTPUT(y)\ny = {lit}\n", 2, "BenchParseError")


@pytest.mark.parametrize("text", [
    "INPUT(a)\nOUTPUT(y)\ny = AND(a, a\n",
    "INPUT(a)\nOUTPUT(y)\ny AND(a, a)\n",
    "INPUT(a\nOUTPUT(y)\ny = BUF(a)\n",
    "INPUT(a)\nOUTPUT(y)\ny = AND(a,, a)\n",
    "INPUT(a)\nOUTPUT(y)\ngarbage here\ny = BUF(a)\n",
    "INPUT(a)\nOUTPUT(y)\ny = \n",
])
def test_bench_syntax_errors(run, write, text):
    bench_err(run, write, text, 2, "BenchParseError")


def test_bench_parse_error_eval(run, write):
    name = write("bad.bench", "INPUT(a)\nOUTPUT(y)\ny = AND(a, 1)\n")
    err_json(run("eval", name, *sets(a=1), "--json"), "eval", 2, "BenchParseError")


def test_bench_parse_error_text_mode(run, write):
    name = write("bad.bench", "INPUT(a[0])\nOUTPUT(y)\ny = BUF(a)\n")
    r = run("check", name)
    assert r.code == 2
    assert "BenchParseError" in r.err


def test_bench_redefinition(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = AND(a, b)\ny = OR(a, b)\n"
    bench_err(run, write, text, 3, "RedefinitionError")


def test_bench_redefinition_internal_wire(run, write):
    text = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\nt = AND(a, b)\nt = OR(a, b)\ny = BUF(t)\n"
    bench_err(run, write, text, 3, "RedefinitionError")


def test_bench_redefinition_eval(run, write):
    name = write("r.bench", "INPUT(a)\nOUTPUT(y)\ny = BUF(a)\ny = NOT(a)\n")
    err_json(run("eval", name, *sets(a=1), "--json"), "eval", 3, "RedefinitionError")


def test_bench_redefinition_text_mode(run, write):
    name = write("r.bench", "INPUT(a)\nOUTPUT(y)\ny = BUF(a)\ny = NOT(a)\n")
    r = run("check", name)
    assert r.code == 3
    assert "RedefinitionError" in r.err


def test_bench_assign_to_input_rejected(run, write):
    bench_err(run, write, "INPUT(a)\nINPUT(b)\nOUTPUT(y)\na = NOT(b)\ny = BUF(a)\n", 3)


def test_bench_output_undefined(run, write):
    bench_err(run, write, "INPUT(a)\nOUTPUT(y)\nOUTPUT(z)\ny = BUF(a)\n", 3,
              "UndefinedNameError")


def test_bench_rhs_undefined(run, write):
    bench_err(run, write, "INPUT(a)\nOUTPUT(y)\ny = AND(a, q)\n", 3, "UndefinedNameError")


def test_bench_cycle(run, write):
    text = "INPUT(a)\nOUTPUT(y)\nt = AND(a, y)\ny = NOT(t)\n"
    bench_err(run, write, text, 3, "CycleError")


@pytest.mark.parametrize("text", [
    "INPUT(a)\nOUTPUT(y)\ny = AND(a)\n",
    "INPUT(a)\nOUTPUT(y)\ny = XOR(a)\n",
    "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = NOT(a, b)\n",
    "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = BUF(a, b)\n",
])
def test_bench_arity_rejected(run, write, text):
    n = write("ar.bench", text)
    r = run("check", n, "--json")
    assert r.code in (2, 3), (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["exit_code"] == r.code


def test_bench_unknown_operator_rejected(run, write):
    n = write("u.bench", "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = FOO(a, b)\n")
    r = run("check", n, "--json")
    assert r.code in (2, 3), (r.out, r.err)
    assert r.json()["ok"] is False
