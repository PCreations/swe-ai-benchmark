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


def check_ok(run, circ, text):
    name = circ(text)
    res = run("check", name, "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is True
    assert obj["command"] == "check"
    return obj


def check_err(run, circ, text, code, etype):
    name = circ(text)
    res = run("check", name, "--json")
    assert res.code == code, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is False
    assert obj["command"] == "check"
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype
    assert isinstance(obj["error"]["message"], str)
    return obj


def test_full_adder(run, circ):
    obj = check_ok(run, circ, ADDER)
    assert obj["format"] == "circ"
    assert obj["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert obj["outputs"] == [sig("cout"), sig("sum")]


def test_full_adder_non_json_exit_zero(run, circ):
    name = circ(ADDER)
    res = run("check", name)
    assert res.code == 0


def test_json_flag_before_command(run, circ):
    name = circ(ADDER)
    res = run("--json", "check", name)
    assert res.code == 0
    assert res.json()["ok"] is True


def test_sorted_interface(run, circ):
    obj = check_ok(run, circ, "input zz b a\noutput y x\nx = AND(zz, b)\ny = OR(a, b)\n")
    assert [s["name"] for s in obj["inputs"]] == ["a", "b", "zz"]
    assert [s["name"] for s in obj["outputs"]] == ["x", "y"]


def test_no_wires_ok(run, circ):
    obj = check_ok(run, circ, "input a b\noutput y\ny = AND(a, b)\n")
    assert obj["inputs"] == [sig("a"), sig("b")]
    assert obj["outputs"] == [sig("y")]


def test_multiple_declaration_lines(run, circ):
    obj = check_ok(run, circ, "input a\ninput b\noutput y\noutput z\nwire t\nwire u\n"
                   "t = AND(a, b)\nu = OR(a, b)\ny = BUF(t)\nz = NOT(u)\n")
    assert obj["inputs"] == [sig("a"), sig("b")]
    assert obj["outputs"] == [sig("y"), sig("z")]


def test_comments_and_blank_lines(run, circ):
    text = "# header\n\n   # indented comment\ninput a\n\noutput y\n  \n# mid\ny = NOT(a)\n\n"
    obj = check_ok(run, circ, text)
    assert obj["inputs"] == [sig("a")]


def test_case_insensitive_keywords_and_ops(run, circ):
    text = "INPUT a b\nOutput y z\nWire t\nt = and(a, b)\ny = Or(t, a)\nz = xNoR(a, b)\n"
    obj = check_ok(run, circ, text)
    assert obj["inputs"] == [sig("a"), sig("b")]
    assert obj["outputs"] == [sig("y"), sig("z")]


def test_case_sensitive_names(run, circ):
    obj = check_ok(run, circ, "input Foo foo\noutput y\ny = AND(Foo, foo)\n")
    assert sorted(s["name"] for s in obj["inputs"]) == ["Foo", "foo"]


def test_case_sensitive_undefined(run, circ):
    check_err(run, circ, "input foo\noutput y\ny = BUF(Foo)\n", 3, "UndefinedNameError")


def test_all_operators(run, circ):
    text = ("input a b c\noutput o1 o2 o3 o4 o5 o6 o7 o8\n"
            "o1 = NOT(a)\no2 = BUF(a)\no3 = AND(a, b, c)\no4 = OR(a, b)\n"
            "o5 = XOR(a, b, c)\no6 = NAND(a, b)\no7 = NOR(a, b, c)\no8 = XNOR(a, b)\n")
    obj = check_ok(run, circ, text)
    assert len(obj["outputs"]) == 8


def test_literals_and_nested(run, circ):
    text = "input a b\noutput y z w\ny = AND(OR(a, 0), NOT(XOR(b, 1)))\nz = 1\nw = a\n"
    check_ok(run, circ, text)


def test_identifier_containing_x(run, circ):
    obj = check_ok(run, circ, "input myXvar X1 x_\noutput y\ny = AND(myXvar, X1, x_)\n")
    assert [s["name"] for s in obj["inputs"]] == sorted(["myXvar", "X1", "x_"])


def test_identifiers_with_underscore_digits(run, circ):
    check_ok(run, circ, "input _a a1_b\noutput out_2\nout_2 = OR(_a, a1_b)\n")


def test_assignment_order_independent(run, circ):
    check_ok(run, circ, "input a\noutput y\nwire t\ny = NOT(t)\nt = BUF(a)\n")


# ---------- parse errors ----------

def test_parse_error_example_location(run, circ):
    name = circ("input a b\noutput y\ny = AND(a, b\n", name="bad.circ")
    res = run("check", name, "--json")
    assert res.code == 2
    obj = res.json()
    assert obj["ok"] is False
    assert obj["command"] == "check"
    assert obj["exit_code"] == 2
    err = obj["error"]
    assert err["type"] == "CircParseError"
    assert err["file"] == "bad.circ"
    assert err["line"] == 3
    assert err["col"] == 12


def test_parse_error_non_json_exit(run, circ):
    name = circ("input a b\noutput y\ny = AND(a, b\n")
    assert run("check", name).code == 2


@pytest.mark.parametrize("text", [
    "input a\noutput y\ny = X\n",
    "input a\noutput y\ny = AND(a, X)\n",
])
def test_literal_x_forbidden(run, circ, text):
    check_err(run, circ, text, 2, "CircParseError")


# Part 3 makes vector declarations/indexing legal; only the malformed
# single-index declaration form remains a parse error.
@pytest.mark.parametrize("text", [
    "input a\noutput y[0]\ny = BUF(a)\n",
])
def test_brackets_parse_error(run, circ, text):
    check_err(run, circ, text, 2, "CircParseError")


@pytest.mark.parametrize("text", [
    "input a\noutput y\ny = AND(a, )\n",
    "input a\noutput y\ny AND(a, a)\n",
    "input a\noutput y\ny = \n",
    "input a\noutput y\ny = AND(a, a))\n",
    "input a\noutput y\ny = 2\n",
    "input 1a\noutput y\ny = BUF(a)\n",
    "input a\noutput y\ny = a b\n",
])
def test_misc_syntax_errors(run, circ, text):
    obj = check_err(run, circ, text, 2, "CircParseError")
    err = obj["error"]
    assert isinstance(err["line"], int) and err["line"] >= 1
    assert isinstance(err["col"], int) and err["col"] >= 1
    assert err["file"] == "c.circ"


def test_parse_error_line_number(run, circ):
    obj = check_err(run, circ, "# c\ninput a\n\noutput y\ny = AND(a,, a)\n", 2, "CircParseError")
    assert obj["error"]["line"] == 5


def test_unknown_operator(run, circ):
    name = circ("input a b\noutput y\ny = FOO(a, b)\n")
    res = run("check", name, "--json")
    assert res.code in (2, 3)
    assert res.json()["ok"] is False


# ---------- validation errors ----------

def test_declaration_after_assignment(run, circ):
    check_err(run, circ, "input a\noutput y\ny = BUF(a)\nwire t\n", 3,
              "DeclarationAfterAssignmentError")


def test_input_after_assignment(run, circ):
    check_err(run, circ, "input a\noutput y\ny = BUF(a)\ninput b\n", 3,
              "DeclarationAfterAssignmentError")


@pytest.mark.parametrize("text", [
    "input a a\noutput y\ny = BUF(a)\n",
    "input a\noutput a\na = NOT(a)\n",
    "input a\noutput y\nwire y\ny = BUF(a)\n",
    "input a\ninput a\noutput y\ny = BUF(a)\n",
])
def test_duplicate_names(run, circ, text):
    check_err(run, circ, text, 3, "DuplicateNameError")


def test_undefined_rhs(run, circ):
    check_err(run, circ, "input a\noutput y\ny = AND(a, b)\n", 3, "UndefinedNameError")


def test_undefined_lhs(run, circ):
    check_err(run, circ, "input a\noutput y\ny = BUF(a)\nq = BUF(a)\n", 3, "UndefinedNameError")


def test_unassigned_output(run, circ):
    check_err(run, circ, "input a\noutput y z\ny = BUF(a)\n", 3, "UnassignedSignalError")


def test_unassigned_wire(run, circ):
    check_err(run, circ, "input a\noutput y\nwire t\ny = BUF(a)\n", 3, "UnassignedSignalError")


def test_input_assignment(run, circ):
    check_err(run, circ, "input a b\noutput y\ny = BUF(a)\na = BUF(b)\n", 3,
              "InputAssignmentError")


def test_multiple_assignment(run, circ):
    check_err(run, circ, "input a b\noutput y\ny = BUF(a)\ny = BUF(b)\n", 3,
              "MultipleAssignmentError")


@pytest.mark.parametrize("expr", [
    "NOT(a, b)", "BUF(a, b)", "AND(a)", "OR(a)", "XOR(a)", "NAND(a)", "NOR(a)", "XNOR(a)",
])
def test_arity_errors(run, circ, expr):
    check_err(run, circ, f"input a b\noutput y\ny = {expr}\n", 3, "ArityError")


def test_nested_arity_error(run, circ):
    check_err(run, circ, "input a b\noutput y\ny = AND(a, NOT(a, b))\n", 3, "ArityError")


def test_cycle_error_with_path(run, circ):
    obj = check_err(run, circ,
                    "input a\noutput y\nwire t1 t2\nt1 = AND(a, t2)\nt2 = NOT(t1)\ny = BUF(t1)\n",
                    3, "CycleError")
    msg = obj["error"]["message"]
    assert "t1" in msg and "t2" in msg
    assert ("t1 -> t2 -> t1" in msg) or ("t2 -> t1 -> t2" in msg)


def test_self_cycle(run, circ):
    obj = check_err(run, circ, "input a\noutput y\ny = AND(a, y)\n", 3, "CycleError")
    assert "y -> y" in obj["error"]["message"]


def test_three_node_cycle(run, circ):
    obj = check_err(run, circ,
                    "input a\noutput y\nwire p q\np = BUF(q)\nq = BUF(y)\ny = AND(p, a)\n",
                    3, "CycleError")
    msg = obj["error"]["message"]
    assert any(c in msg for c in ("p -> q -> y -> p", "q -> y -> p -> q", "y -> p -> q -> y"))


def test_validation_error_non_json_exit(run, circ):
    name = circ("input a\noutput y z\ny = BUF(a)\n")
    assert run("check", name).code == 3
