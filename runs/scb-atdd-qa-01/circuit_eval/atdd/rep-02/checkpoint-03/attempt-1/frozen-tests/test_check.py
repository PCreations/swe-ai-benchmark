import json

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


def sig(n):
    return {"name": n, "msb": 0, "lsb": 0}


def check(run, content, *extra):
    return run("check", "c.circ", "--json", *extra, files={"c.circ": content})


def assert_error(res, code, etype):
    assert res.code == code, (res.stdout, res.stderr)
    data = json.loads(res.stdout)
    assert data["ok"] is False
    assert data["command"] == "check"
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype
    assert isinstance(data["error"]["message"], str)
    for k in ("file", "line", "col"):
        assert k in data["error"]
    return data


# ---------- success ----------

def test_adder_ok(run):
    res = run("check", "adder.circ", "--json", files={"adder.circ": ADDER})
    assert res.code == 0, res.stderr
    assert res.json() == {
        "ok": True,
        "command": "check",
        "format": "circ",
        "inputs": [sig("a"), sig("b"), sig("cin")],
        "outputs": [sig("cout"), sig("sum")],
    }


def test_adder_ok_stdout_single_json(run):
    res = run("check", "adder.circ", "--json", files={"adder.circ": ADDER})
    assert res.code == 0
    # stdout must be exactly one JSON object
    json.loads(res.stdout)


def test_json_flag_before_command(run):
    res = run("--json", "check", "adder.circ", files={"adder.circ": ADDER})
    assert res.code == 0
    assert res.json()["command"] == "check"


def test_adder_ok_plain_exit_zero(run):
    res = run("check", "adder.circ", files={"adder.circ": ADDER})
    assert res.code == 0


def test_sorted_names(run):
    src = "input zz b A a\noutput y x\nx = AND(zz, b)\ny = OR(A, a)\n"
    res = check(run, src)
    assert res.code == 0, res.stdout
    data = res.json()
    assert [s["name"] for s in data["inputs"]] == sorted(["zz", "b", "A", "a"])
    assert [s["name"] for s in data["outputs"]] == ["x", "y"]


def test_multiple_declaration_lines_and_no_wires(run):
    src = "input a\ninput b\noutput y\noutput z\ny = AND(a, b)\nz = NOT(a)\n"
    res = check(run, src)
    assert res.code == 0, res.stdout
    data = res.json()
    assert data["inputs"] == [sig("a"), sig("b")]
    assert data["outputs"] == [sig("y"), sig("z")]


def test_comments_and_blank_lines(run):
    src = "# header\n\ninput a b\n   # indented comment\noutput y\n\n\ny = XOR(a, b)\n# end\n"
    res = check(run, src)
    assert res.code == 0, res.stdout


def test_case_insensitive_keywords_and_ops(run):
    src = "INPUT a b\nOutput y z w\nWiRe t\nt = and(a, b)\ny = Or(t, a)\nz = nOt(b)\nw = xnor(a, b, t)\n"
    res = check(run, src)
    assert res.code == 0, res.stdout


def test_case_sensitive_names(run):
    src = "input Foo foo\noutput y\ny = AND(Foo, foo)\n"
    res = check(run, src)
    assert res.code == 0, res.stdout
    assert [s["name"] for s in res.json()["inputs"]] == ["Foo", "foo"]


def test_all_operators_and_literals(run):
    src = (
        "input a b c\n"
        "output o1 o2 o3 o4 o5 o6 o7 o8 o9 o10\n"
        "o1 = NOT(a)\n"
        "o2 = BUF(a)\n"
        "o3 = AND(a, b, c)\n"
        "o4 = OR(a, b)\n"
        "o5 = XOR(a, b, c)\n"
        "o6 = NAND(a, b)\n"
        "o7 = NOR(a, b, c)\n"
        "o8 = XNOR(a, b)\n"
        "o9 = 1\n"
        "o10 = AND(0, OR(a, NOT(b)), 1)\n"
    )
    res = check(run, src)
    assert res.code == 0, res.stdout


def test_identifier_assignment(run):
    src = "input a\noutput y\nwire w\nw = a\ny = w\n"
    assert check(run, src).code == 0


def test_identifier_containing_x(run):
    src = "input myXvar X1 x_\noutput y\ny = AND(myXvar, X1, x_)\n"
    res = check(run, src)
    assert res.code == 0, res.stdout


def test_underscore_identifiers(run):
    src = "input _a a_1\noutput _y\n_y = OR(_a, a_1)\n"
    assert check(run, src).code == 0


def test_assignment_order_independent(run):
    src = "input a b\noutput y\nwire t\ny = NOT(t)\nt = AND(a, b)\n"
    assert check(run, src).code == 0


# ---------- parse errors ----------

def test_spec_parse_error_example(run):
    res = run("check", "bad.circ", "--json",
              files={"bad.circ": "input a b\noutput y\ny = AND(a, b\n"})
    data = assert_error(res, 2, "CircParseError")
    assert data["error"]["file"] == "bad.circ"
    assert data["error"]["line"] == 3
    assert data["error"]["col"] == 12


@pytest.mark.parametrize("src,line", [
    ("input a\noutput y\ny = AND(a,, a)\n", 3),
    ("input a\noutput y\ny AND(a, a)\n", 3),
    ("input a\noutput y\ny = \n", 3),
    ("input a\noutput y\ny = AND(a, a))\n", 3),
    ("input a\noutput y\ny = a b\n", 3),
    ("input 1a\noutput y\ny = 1\n", 1),
    ("input a\noutput y\ny = 2\n", 3),
    ("input a\noutput y\ny = a & a\n", 3),
])
def test_parse_errors(run, src, line):
    res = check(run, src)
    data = assert_error(res, 2, "CircParseError")
    assert data["error"]["file"] == "c.circ"
    assert data["error"]["line"] == line
    assert isinstance(data["error"]["col"], int) and data["error"]["col"] >= 1


def test_brackets_in_declaration_now_allowed(run):
    # Part 3 changed this: vector declarations are valid.
    res = check(run, "input a[3:0]\noutput y\ny = 1\n")
    assert res.code == 0, res.stdout
    assert res.json()["inputs"] == [{"name": "a", "msb": 3, "lsb": 0}]


def test_brackets_in_expression_now_allowed(run):
    # Part 3 changed this: a scalar is implicitly [0:0], so a[0] is valid.
    res = check(run, "input a\noutput y\ny = a[0]\n")
    assert res.code == 0, res.stdout


@pytest.mark.parametrize("expr", ["X", "AND(a, X)", "NOT(X)"])
def test_literal_x_forbidden(run, expr):
    res = check(run, f"input a\noutput y\ny = {expr}\n")
    data = assert_error(res, 2, "CircParseError")
    assert data["error"]["line"] == 3


def test_parse_error_col_is_one_based(run):
    # "@" at column 5 of line 3
    res = check(run, "input a\noutput y\ny = @\n")
    data = assert_error(res, 2, "CircParseError")
    assert data["error"]["line"] == 3
    assert data["error"]["col"] == 5


def test_parse_error_plain_exit(run):
    res = run("check", "bad.circ", files={"bad.circ": "input a\noutput y\ny = AND(a\n"})
    assert res.code == 2


# ---------- validation errors ----------

def test_declaration_after_assignment(run):
    res = check(run, "input a\noutput y\ny = a\nwire t\n")
    assert_error(res, 3, "DeclarationAfterAssignmentError")


def test_input_after_assignment(run):
    res = check(run, "input a\noutput y\ny = a\ninput b\n")
    assert_error(res, 3, "DeclarationAfterAssignmentError")


@pytest.mark.parametrize("src", [
    "input a a\noutput y\ny = a\n",
    "input a\noutput a\na = 1\n",
    "input a\noutput y\nwire y\ny = a\n",
    "input a\ninput a\noutput y\ny = a\n",
    "input a\noutput y\nwire t t\nt = a\ny = t\n",
])
def test_duplicate_names(run, src):
    assert_error(check(run, src), 3, "DuplicateNameError")


def test_undefined_name_in_expr(run):
    assert_error(check(run, "input a\noutput y\ny = AND(a, b)\n"), 3, "UndefinedNameError")


def test_undefined_lhs(run):
    assert_error(check(run, "input a\noutput y\ny = a\nq = a\n"), 3, "UndefinedNameError")


def test_case_sensitive_undefined(run):
    assert_error(check(run, "input a\noutput y\ny = NOT(A)\n"), 3, "UndefinedNameError")


def test_unassigned_output(run):
    assert_error(check(run, "input a\noutput y z\ny = a\n"), 3, "UnassignedSignalError")


def test_unassigned_wire(run):
    assert_error(check(run, "input a\noutput y\nwire t\ny = a\n"), 3, "UnassignedSignalError")


def test_input_assignment(run):
    assert_error(check(run, "input a b\noutput y\ny = a\na = b\n"), 3, "InputAssignmentError")


def test_multiple_assignment(run):
    assert_error(check(run, "input a\noutput y\ny = a\ny = NOT(a)\n"), 3, "MultipleAssignmentError")


@pytest.mark.parametrize("expr", [
    "NOT(a, b)", "BUF(a, b)", "AND(a)", "OR(a)", "XOR(a)",
    "NAND(a)", "NOR(a)", "XNOR(a)", "NOT(AND(a))",
])
def test_arity_errors(run, expr):
    assert_error(check(run, f"input a b\noutput y\ny = {expr}\n"), 3, "ArityError")


def test_cycle_two_wires(run):
    src = "input a\noutput y\nwire t1 t2\nt1 = AND(a, t2)\nt2 = NOT(t1)\ny = t1\n"
    data = assert_error(check(run, src), 3, "CycleError")
    msg = data["error"]["message"]
    assert "t1 -> t2 -> t1" in msg or "t2 -> t1 -> t2" in msg


def test_self_cycle(run):
    src = "input a\noutput y\nwire t\nt = OR(t, a)\ny = t\n"
    data = assert_error(check(run, src), 3, "CycleError")
    assert "t -> t" in data["error"]["message"]


def test_cycle_three_nodes(run):
    src = ("input a\noutput y\nwire p q r\n"
           "p = AND(a, r)\nq = NOT(p)\nr = BUF(q)\ny = p\n")
    data = assert_error(check(run, src), 3, "CycleError")
    msg = data["error"]["message"]
    assert any(c in msg for c in ("p -> q -> r -> p", "q -> r -> p -> q", "r -> p -> q -> r"))


def test_validation_error_plain_exit(run):
    res = run("check", "c.circ", files={"c.circ": "input a\noutput y z\ny = a\n"})
    assert res.code == 3
