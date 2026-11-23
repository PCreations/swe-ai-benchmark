"""Part 5 acceptance tests: --format flag, JSON and BENCH input formats."""
import itertools
import json

import pytest


def sig(n, msb=0, lsb=0):
    return {"name": n, "msb": msb, "lsb": lsb}


ADDER_JSON_OBJ = {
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
ADDER_JSON = json.dumps(ADDER_JSON_OBJ, indent=2)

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

ADDER_CHECK = {
    "ok": True,
    "command": "check",
    "inputs": [sig("a"), sig("b"), sig("cin")],
    "outputs": [sig("cout"), sig("sum")],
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


def assert_fail_code(res, code, command):
    assert res.code == code, (res.stdout, res.stderr)
    data = json.loads(res.stdout)
    assert data["ok"] is False
    assert data["command"] == command
    assert data["exit_code"] == code


def outmap(data):
    return {o["name"]: o["value"] for o in data["outputs"]}


def check_json(run, obj, *extra):
    text = obj if isinstance(obj, str) else json.dumps(obj)
    return run("check", "c.json", "--json", *extra, files={"c.json": text})


def check_bench(run, text, *extra):
    return run("check", "c.bench", "--json", *extra, files={"c.bench": text})


def json_circ(inputs, outputs, wires, assignments, version=1):
    return {
        "format_version": version,
        "inputs": inputs,
        "outputs": outputs,
        "wires": wires,
        "assignments": [{"lhs": l, "rhs": r} for l, r in assignments],
    }


# ================================================================ check: success

def test_json_adder_check(run):
    res = run("check", "adder.json", "--json", files={"adder.json": ADDER_JSON})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {**ADDER_CHECK, "format": "json"}


def test_bench_adder_check(run):
    res = run("check", "adder.bench", "--json", files={"adder.bench": ADDER_BENCH})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {**ADDER_CHECK, "format": "bench"}


def test_circ_check_still_reports_circ_format(run):
    res = run("check", "adder.circ", "--json", files={"adder.circ": ADDER_CIRC})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {**ADDER_CHECK, "format": "circ"}


def test_circ_with_explicit_auto(run):
    res = run("check", "adder.circ", "--json", "--format", "auto",
              files={"adder.circ": ADDER_CIRC})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json()["format"] == "circ"


def test_check_plain_exit_zero_json_and_bench(run):
    r1 = run("check", "adder.json", files={"adder.json": ADDER_JSON})
    assert r1.code == 0, (r1.stdout, r1.stderr)
    r2 = run("check", "adder.bench", files={"adder.bench": ADDER_BENCH})
    assert r2.code == 0, (r2.stdout, r2.stderr)


def test_json_vector_ports_check(run):
    obj = json_circ(
        [sig("a", 3, 0), sig("b", 3, 0)],
        [sig("y", 3, 0)],
        [sig("t", 3, 0)],
        [("t", "AND(a, b)"), ("y", "NOT(t)")],
    )
    res = check_json(run, obj)
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {
        "ok": True, "command": "check", "format": "json",
        "inputs": [sig("a", 3, 0), sig("b", 3, 0)],
        "outputs": [sig("y", 3, 0)],
    }


def test_json_names_sorted_and_no_wires(run):
    obj = json_circ(
        [sig("zz"), sig("b")],
        [sig("y"), sig("x")],
        [],
        [("y", "OR(zz, b)"), ("x", "AND(zz, b)")],
    )
    res = check_json(run, obj)
    assert res.code == 0, (res.stdout, res.stderr)
    data = res.json()
    assert [s["name"] for s in data["inputs"]] == ["b", "zz"]
    assert [s["name"] for s in data["outputs"]] == ["x", "y"]


def test_json_rhs_with_literals_and_nested(run):
    obj = json_circ(
        [sig("a"), sig("b")],
        [sig("y")],
        [],
        [("y", "AND(1, OR(a, NOT(b)))")],
    )
    res = check_json(run, obj)
    assert res.code == 0, (res.stdout, res.stderr)


def test_bench_all_operators(run):
    src = (
        "INPUT(a)\nINPUT(b)\nINPUT(c)\n"
        "OUTPUT(o1)\nOUTPUT(o2)\nOUTPUT(o3)\nOUTPUT(o4)\n"
        "OUTPUT(o5)\nOUTPUT(o6)\nOUTPUT(o7)\nOUTPUT(o8)\n"
        "o1 = NOT(a)\n"
        "o2 = BUF(a)\n"
        "o3 = AND(a, b, c)\n"
        "o4 = OR(a, b)\n"
        "o5 = XOR(a, b, c)\n"
        "o6 = NAND(a, b)\n"
        "o7 = NOR(a, b, c)\n"
        "o8 = XNOR(a, b)\n"
    )
    res = check_bench(run, src)
    assert res.code == 0, (res.stdout, res.stderr)
    data = res.json()
    assert data["format"] == "bench"
    assert data["outputs"] == [sig(f"o{i}") for i in range(1, 9)]


def test_bench_comments_and_blank_lines(run):
    src = "# header\n\nINPUT(a)\n\n# middle\nINPUT(b)\nOUTPUT(y)\n\ny = AND(a, b)\n# end\n"
    res = check_bench(run, src)
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json()["inputs"] == [sig("a"), sig("b")]


def test_bench_internal_wires_not_reported(run):
    src = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\nt = NAND(a, b)\ny = NOT(t)\n"
    res = check_bench(run, src)
    assert res.code == 0, (res.stdout, res.stderr)
    data = res.json()
    assert data["outputs"] == [sig("y")]
    assert data["inputs"] == [sig("a"), sig("b")]


def test_bench_output_may_reference_input(run):
    src = "INPUT(a)\nINPUT(b)\nOUTPUT(a)\nOUTPUT(y)\ny = AND(a, b)\n"
    res = check_bench(run, src)
    assert res.code == 0, (res.stdout, res.stderr)


def test_bench_output_declared_after_assignment(run):
    src = "INPUT(a)\nINPUT(b)\ny = OR(a, b)\nOUTPUT(y)\n"
    res = check_bench(run, src)
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json()["outputs"] == [sig("y")]


# ================================================================ eval

@pytest.mark.parametrize("fname,content", [
    ("adder.json", ADDER_JSON),
    ("adder.bench", ADDER_BENCH),
])
def test_eval_adder_text(run, fname, content):
    res = run("eval", fname, "--set", "a=1", "--set", "b=0", "--set", "cin=1",
              files={fname: content})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout == "cout=1\nsum=0\n"


@pytest.mark.parametrize("fname,content", [
    ("adder.json", ADDER_JSON),
    ("adder.bench", ADDER_BENCH),
])
def test_eval_adder_truth_table(run, fname, content):
    for a, b, c in itertools.product((0, 1), repeat=3):
        res = run("eval", fname, "--json", "--set", f"a={a}", "--set", f"b={b}",
                  "--set", f"cin={c}", files={fname: content})
        assert res.code == 0, (res.stdout, res.stderr)
        data = res.json()
        assert data["ok"] is True
        assert data["command"] == "eval"
        s = a + b + c
        assert outmap(data) == {"sum": str(s & 1), "cout": str(s >> 1)}


def test_eval_json_vector(run):
    obj = json_circ(
        [sig("a", 3, 0), sig("b", 3, 0)],
        [sig("y", 3, 0)],
        [],
        [("y", "XOR(a, b)")],
    )
    res = run("eval", "v.json", "--set", "a=0b1100", "--set", "b=0b1010",
              files={"v.json": json.dumps(obj)})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout == "y=0b0110\n"


def test_eval_bench_3val(run):
    src = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\nOUTPUT(z)\ny = AND(a, b)\nz = OR(a, b)\n"
    res = run("eval", "c.bench", "--mode", "3val", "--set", "a=0", "--set", "b=X",
              files={"c.bench": src})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout == "y=0\nz=X\n"


def test_eval_bench_missing_input(run):
    res = run("eval", "adder.bench", "--json", "--set", "a=1", "--set", "b=0",
              files={"adder.bench": ADDER_BENCH})
    assert_error(res, 1, "MissingInputError", "eval")


# ================================================================ --format flag

def test_format_override_bench_unknown_extension(run):
    res = run("check", "adder.txt", "--json", "--format", "bench",
              files={"adder.txt": ADDER_BENCH})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {**ADDER_CHECK, "format": "bench"}


def test_format_override_json_unknown_extension(run):
    res = run("check", "adder.data", "--json", "--format", "json",
              files={"adder.data": ADDER_JSON})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {**ADDER_CHECK, "format": "json"}


def test_format_override_circ_unknown_extension(run):
    res = run("check", "adder.txt", "--json", "--format", "circ",
              files={"adder.txt": ADDER_CIRC})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {**ADDER_CHECK, "format": "circ"}


def test_format_override_beats_extension(run):
    # .circ file actually containing BENCH text
    res = run("check", "adder.circ", "--json", "--format", "bench",
              files={"adder.circ": ADDER_BENCH})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json()["format"] == "bench"


def test_format_override_eval(run):
    res = run("eval", "adder.txt", "--format", "json", "--set", "a=1",
              "--set", "b=1", "--set", "cin=1", files={"adder.txt": ADDER_JSON})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.stdout == "cout=1\nsum=1\n"


def test_format_json_on_circ_text_is_json_parse_error(run):
    res = run("check", "adder.circ", "--json", "--format", "json",
              files={"adder.circ": ADDER_CIRC})
    assert_error(res, 2, "JsonParseError", "check")


def test_invalid_format_value(run):
    res = run("check", "adder.circ", "--json", "--format", "verilog",
              files={"adder.circ": ADDER_CIRC})
    assert_error(res, 1, "CliUsageError", "check")


def test_unknown_extension_check(run):
    res = run("check", "adder.txt", "--json", files={"adder.txt": ADDER_CIRC})
    assert_error(res, 1, "UnknownInputFormatError", "check")


def test_unknown_extension_explicit_auto(run):
    res = run("check", "adder.txt", "--json", "--format", "auto",
              files={"adder.txt": ADDER_CIRC})
    assert_error(res, 1, "UnknownInputFormatError", "check")


def test_unknown_extension_eval(run):
    res = run("eval", "adder.v", "--json", "--set", "a=1", "--set", "b=0",
              "--set", "cin=1", files={"adder.v": ADDER_CIRC})
    assert_error(res, 1, "UnknownInputFormatError", "eval")


def test_unknown_extension_plain_exit(run):
    res = run("check", "adder.txt", files={"adder.txt": ADDER_CIRC})
    assert res.code == 1


# ================================================================ JSON errors

def test_json_syntax_error(run):
    res = check_json(run, '{"format_version": 1, "inputs": [')
    assert_error(res, 2, "JsonParseError", "check")


def test_json_syntax_error_eval(run):
    res = run("eval", "c.json", "--json", files={"c.json": "not json at all"})
    assert_error(res, 2, "JsonParseError", "eval")


def test_json_wrong_version(run):
    obj = dict(ADDER_JSON_OBJ, format_version=2)
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_version_as_string(run):
    obj = dict(ADDER_JSON_OBJ, format_version="1")
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_missing_version(run):
    obj = {k: v for k, v in ADDER_JSON_OBJ.items() if k != "format_version"}
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


@pytest.mark.parametrize("key", ["inputs", "outputs", "wires", "assignments"])
def test_json_missing_top_level_key(run, key):
    obj = {k: v for k, v in ADDER_JSON_OBJ.items() if k != key}
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_root_not_object(run):
    assert_error(check_json(run, "[1, 2, 3]"), 3, "JsonSchemaError", "check")


def test_json_inputs_not_list(run):
    obj = dict(ADDER_JSON_OBJ, inputs={"a": 1})
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_port_missing_msb(run):
    obj = dict(ADDER_JSON_OBJ)
    obj["inputs"] = [{"name": "a", "lsb": 0}, sig("b"), sig("cin")]
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_port_name_not_string(run):
    obj = dict(ADDER_JSON_OBJ)
    obj["inputs"] = [{"name": 5, "msb": 0, "lsb": 0}, sig("b"), sig("cin")]
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_port_msb_not_int(run):
    obj = dict(ADDER_JSON_OBJ)
    obj["inputs"] = [{"name": "a", "msb": "0", "lsb": 0}, sig("b"), sig("cin")]
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_port_msb_less_than_lsb(run):
    obj = json_circ([sig("a", 0, 3)], [sig("y", 0, 3)], [], [("y", "a")])
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_port_negative_lsb(run):
    obj = json_circ([sig("a", 0, -1)], [sig("y", 0, -1)], [], [("y", "a")])
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_assignment_missing_rhs(run):
    obj = dict(ADDER_JSON_OBJ)
    obj["assignments"] = ADDER_JSON_OBJ["assignments"][:-1] + [{"lhs": "cout"}]
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_assignment_rhs_not_string(run):
    obj = dict(ADDER_JSON_OBJ)
    obj["assignments"] = ADDER_JSON_OBJ["assignments"][:-1] + [{"lhs": "cout", "rhs": 1}]
    assert_error(check_json(run, obj), 3, "JsonSchemaError", "check")


def test_json_rhs_syntax_error_is_circ_parse_error(run):
    obj = json_circ([sig("a"), sig("b")], [sig("y")], [], [("y", "AND(a, b")])
    assert_error(check_json(run, obj), 2, "CircParseError", "check")


def test_json_rhs_undefined_name(run):
    obj = json_circ([sig("a")], [sig("y")], [], [("y", "AND(a, zz)")])
    assert_error(check_json(run, obj), 3, "UndefinedNameError", "check")


def test_json_rhs_arity_error(run):
    obj = json_circ([sig("a"), sig("b")], [sig("y")], [], [("y", "NOT(a, b)")])
    assert_error(check_json(run, obj), 3, "ArityError", "check")


def test_json_cycle(run):
    obj = json_circ([sig("a")], [sig("y")], [sig("t")],
                    [("t", "AND(a, y)"), ("y", "OR(t, a)")])
    assert_error(check_json(run, obj), 3, "CycleError", "check")


def test_json_width_mismatch(run):
    obj = json_circ([sig("a", 3, 0), sig("b", 1, 0)], [sig("y", 3, 0)], [],
                    [("y", "AND(a, b)")])
    assert_error(check_json(run, obj), 3, "WidthMismatchError", "check")


def test_json_output_not_assigned(run):
    obj = json_circ([sig("a")], [sig("y"), sig("z")], [], [("y", "NOT(a)")])
    assert_fail_code(check_json(run, obj), 3, "check")


def test_json_wire_not_assigned(run):
    obj = json_circ([sig("a")], [sig("y")], [sig("t")], [("y", "NOT(a)")])
    assert_fail_code(check_json(run, obj), 3, "check")


def test_json_output_assigned_twice(run):
    obj = json_circ([sig("a")], [sig("y")], [], [("y", "NOT(a)"), ("y", "BUF(a)")])
    assert_fail_code(check_json(run, obj), 3, "check")


# ================================================================ BENCH errors

def test_bench_bracket_in_name(run):
    src = "INPUT(a[0])\nOUTPUT(y)\ny = NOT(a[0])\n"
    assert_error(check_bench(run, src), 2, "BenchParseError", "check")


def test_bench_bracket_in_lhs(run):
    src = "INPUT(a)\nOUTPUT(y)\ny[0] = NOT(a)\n"
    assert_error(check_bench(run, src), 2, "BenchParseError", "check")


@pytest.mark.parametrize("lit", ["0", "1", "0b1"])
def test_bench_literal_rejected(run, lit):
    src = f"INPUT(a)\nOUTPUT(y)\ny = AND(a, {lit})\n"
    assert_error(check_bench(run, src), 2, "BenchParseError", "check")


def test_bench_bare_literal_rhs_rejected(run):
    src = "INPUT(a)\nOUTPUT(y)\nOUTPUT(z)\ny = 1\nz = NOT(a)\n"
    assert_error(check_bench(run, src), 2, "BenchParseError", "check")


def test_bench_garbage_line(run):
    src = "INPUT(a)\nOUTPUT(y)\nthis is not bench\ny = NOT(a)\n"
    assert_error(check_bench(run, src), 2, "BenchParseError", "check")


def test_bench_missing_paren(run):
    src = "INPUT(a\nOUTPUT(y)\ny = NOT(a)\n"
    assert_error(check_bench(run, src), 2, "BenchParseError", "check")


def test_bench_parse_error_eval(run):
    src = "INPUT(a)\nOUTPUT(y)\ny = AND(a, 1)\n"
    res = run("eval", "c.bench", "--json", "--set", "a=1", files={"c.bench": src})
    assert_error(res, 2, "BenchParseError", "eval")


def test_bench_redefinition(run):
    src = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\ny = AND(a, b)\ny = OR(a, b)\n"
    assert_error(check_bench(run, src), 3, "RedefinitionError", "check")


def test_bench_redefinition_internal_wire(run):
    src = "INPUT(a)\nINPUT(b)\nOUTPUT(y)\nt = AND(a, b)\nt = OR(a, b)\ny = NOT(t)\n"
    assert_error(check_bench(run, src), 3, "RedefinitionError", "check")


def test_bench_output_undefined(run):
    src = "INPUT(a)\nOUTPUT(y)\nOUTPUT(nothere)\ny = NOT(a)\n"
    assert_error(check_bench(run, src), 3, "UndefinedNameError", "check")


def test_bench_rhs_undefined(run):
    src = "INPUT(a)\nOUTPUT(y)\ny = AND(a, ghost)\n"
    assert_error(check_bench(run, src), 3, "UndefinedNameError", "check")


def test_bench_cycle(run):
    src = "INPUT(a)\nOUTPUT(y)\nt = AND(a, y)\ny = OR(t, a)\n"
    assert_fail_code(check_bench(run, src), 3, "check")
