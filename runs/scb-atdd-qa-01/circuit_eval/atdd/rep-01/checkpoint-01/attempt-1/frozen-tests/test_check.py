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
    r = run("check", name, "--json")
    assert r.code == 0, (r.out, r.err)
    data = r.json()
    assert data["ok"] is True
    assert data["command"] == "check"
    assert data["format"] == "circ"
    return data


def check_err(run, circ, text, etype, code):
    name = circ(text)
    r = run("check", name, "--json")
    assert r.code == code, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["command"] == "check"
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype
    assert isinstance(data["error"]["message"], str) and data["error"]["message"]
    return data


# ---------- success ----------

def test_full_adder(run, circ):
    data = check_ok(run, circ, ADDER)
    assert data["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert data["outputs"] == [sig("cout"), sig("sum")]


def test_full_adder_without_json(run, circ):
    name = circ(ADDER)
    r = run("check", name)
    assert r.code == 0


def test_sorted_lexicographically(run, circ):
    data = check_ok(run, circ, "input z m a\noutput q b\nb = AND(z, m)\nq = OR(a, m)\n")
    assert [s["name"] for s in data["inputs"]] == ["a", "m", "z"]
    assert [s["name"] for s in data["outputs"]] == ["b", "q"]


def test_multiple_declaration_lines(run, circ):
    data = check_ok(run, circ, "input a\ninput b\noutput y\noutput z\ny = AND(a, b)\nz = OR(a, b)\n")
    assert data["inputs"] == [sig("a"), sig("b")]
    assert data["outputs"] == [sig("y"), sig("z")]


def test_no_wires(run, circ):
    check_ok(run, circ, "input a b\noutput y\ny = XOR(a, b)\n")


def test_comments_and_blank_lines(run, circ):
    text = "# header\n\ninput a b\n   # indented comment\noutput y\n\n\ny = NAND(a, b)\n"
    data = check_ok(run, circ, text)
    assert data["inputs"] == [sig("a"), sig("b")]


def test_case_sensitive_names(run, circ):
    data = check_ok(run, circ, "input Foo foo\noutput y\ny = AND(Foo, foo)\n")
    assert [s["name"] for s in data["inputs"]] == ["Foo", "foo"]


def test_keywords_case_insensitive(run, circ):
    data = check_ok(run, circ, "INPUT a b\nOutput y\nWiRe t\nt = and(a, b)\ny = Not(t)\n")
    assert data["inputs"] == [sig("a"), sig("b")]
    assert data["outputs"] == [sig("y")]


@pytest.mark.parametrize("op", ["AND", "OR", "XOR", "NAND", "NOR", "XNOR"])
def test_nary_ops(run, circ, op):
    check_ok(run, circ, f"input a b c\noutput y z\ny = {op}(a, b)\nz = {op}(a, b, c)\n")


@pytest.mark.parametrize("op", ["NOT", "BUF"])
def test_unary_ops(run, circ, op):
    check_ok(run, circ, f"input a\noutput y\ny = {op}(a)\n")


def test_literals(run, circ):
    check_ok(run, circ, "input a\noutput y z w\ny = AND(a, 1)\nz = 0\nw = 1\n")


def test_nested_expression(run, circ):
    check_ok(run, circ, "input a b c\noutput y\ny = OR(AND(a, b), NOT(XOR(b, c)))\n")


def test_identifier_containing_x(run, circ):
    data = check_ok(run, circ, "input myXvar X1 Xa\noutput y\ny = AND(myXvar, X1, Xa)\n")
    assert [s["name"] for s in data["inputs"]] == ["X1", "Xa", "myXvar"]


def test_identifier_with_underscore_and_digits(run, circ):
    data = check_ok(run, circ, "input _a b_2\noutput out_1\nout_1 = OR(_a, b_2)\n")
    assert [s["name"] for s in data["outputs"]] == ["out_1"]


def test_output_used_as_operand(run, circ):
    check_ok(run, circ, "input a b\noutput y z\ny = AND(a, b)\nz = NOT(y)\n")


def test_assignment_order_independent(run, circ):
    check_ok(run, circ, "input a b\noutput y\nwire t\ny = NOT(t)\nt = AND(a, b)\n")


def test_output_directly_input(run, circ):
    check_ok(run, circ, "input a\noutput y\ny = a\n")


# ---------- parse errors ----------

def test_spec_parse_error_example(run, tmp_path):
    (tmp_path / "bad.circ").write_text("input a b\noutput y\ny = AND(a, b\n")
    r = run("check", "bad.circ", "--json")
    assert r.code == 2
    data = r.json()
    assert data["ok"] is False
    assert data["command"] == "check"
    assert data["exit_code"] == 2
    err = data["error"]
    assert err["type"] == "CircParseError"
    assert err["file"] == "bad.circ"
    assert err["line"] == 3
    assert err["col"] == 12


def test_parse_error_without_json_exit_code(run, circ):
    name = circ("input a b\noutput y\ny = AND(a, b\n")
    r = run("check", name)
    assert r.code == 2


@pytest.mark.parametrize(
    "text,line",
    [
        ("input a\noutput y\ny = AND(a, )\n", 3),
        ("input a\noutput y\ny = \n", 3),
        ("input a\noutput y\ny AND(a, a)\n", 3),
        ("input a\noutput y\n\ny = AND(a,, a)\n", 4),
        ("input a\noutput y\ny = a b\n", 3),
        ("input a\noutput y\ny = AND(a, a))\n", 3),
        ("input 1a\noutput y\ny = 1\n", 1),
        ("input a\noutput y\ny = a & a\n", 3),
    ],
)
def test_parse_errors(run, circ, text, line):
    data = check_err(run, circ, text, "CircParseError", 2)
    err = data["error"]
    assert err["file"] == "t.circ"
    assert err["line"] == line
    assert isinstance(err["col"], int) and err["col"] >= 1


def test_brackets_in_declaration(run, circ):
    data = check_err(run, circ, "input a[3:0]\noutput y\ny = 1\n", "CircParseError", 2)
    assert data["error"]["line"] == 1
    assert isinstance(data["error"]["col"], int)


def test_brackets_in_expression(run, circ):
    data = check_err(run, circ, "input a\noutput y\ny = a[0]\n", "CircParseError", 2)
    assert data["error"]["line"] == 3


@pytest.mark.parametrize("lit", ["X"])
def test_literal_x_forbidden(run, circ, lit):
    data = check_err(run, circ, f"input a\noutput y\ny = AND(a, {lit})\n", "CircParseError", 2)
    assert data["error"]["line"] == 3


def test_literal_x_as_whole_rhs(run, circ):
    data = check_err(run, circ, "input a\noutput y\ny = X\n", "CircParseError", 2)
    assert data["error"]["line"] == 3


# ---------- validation errors ----------

def test_declaration_after_assignment(run, circ):
    check_err(run, circ, "input a\noutput y\ny = BUF(a)\nwire t\n", "DeclarationAfterAssignmentError", 3)


def test_input_after_assignment(run, circ):
    check_err(run, circ, "input a\noutput y\ny = BUF(a)\ninput b\n", "DeclarationAfterAssignmentError", 3)


@pytest.mark.parametrize(
    "text",
    [
        "input a a\noutput y\ny = a\n",
        "input a\noutput a\n",
        "input a\noutput y\nwire y\ny = a\n",
        "input a\ninput a\noutput y\ny = a\n",
        "input a\noutput y\nwire t t\nt = a\ny = t\n",
    ],
)
def test_duplicate_names(run, circ, text):
    check_err(run, circ, text, "DuplicateNameError", 3)


def test_undefined_operand(run, circ):
    check_err(run, circ, "input a\noutput y\ny = AND(a, b)\n", "UndefinedNameError", 3)


def test_undefined_lhs(run, circ):
    check_err(run, circ, "input a\noutput y\ny = a\nq = a\n", "UndefinedNameError", 3)


def test_undefined_case_sensitive(run, circ):
    check_err(run, circ, "input a\noutput y\ny = BUF(A)\n", "UndefinedNameError", 3)


def test_unassigned_output(run, circ):
    check_err(run, circ, "input a\noutput y z\ny = a\n", "UnassignedSignalError", 3)


def test_unassigned_wire(run, circ):
    check_err(run, circ, "input a\noutput y\nwire t\ny = a\n", "UnassignedSignalError", 3)


def test_input_assignment(run, circ):
    check_err(run, circ, "input a b\noutput y\na = b\ny = a\n", "InputAssignmentError", 3)


def test_multiple_assignment(run, circ):
    check_err(run, circ, "input a b\noutput y\ny = a\ny = b\n", "MultipleAssignmentError", 3)


@pytest.mark.parametrize(
    "expr",
    ["NOT(a, b)", "BUF(a, b)", "AND(a)", "OR(a)", "XOR(a)", "NAND(a)", "NOR(a)", "XNOR(a)", "NOT()"],
)
def test_arity_errors(run, circ, expr):
    check_err(run, circ, f"input a b\noutput y\ny = {expr}\n", "ArityError", 3)


def test_two_cycle(run, circ):
    data = check_err(
        run, circ,
        "input a\noutput y\nwire t1 t2\nt1 = AND(a, t2)\nt2 = NOT(t1)\ny = t1\n",
        "CycleError", 3,
    )
    msg = data["error"]["message"]
    assert ("t1 -> t2 -> t1" in msg) or ("t2 -> t1 -> t2" in msg)


def test_self_cycle(run, circ):
    data = check_err(run, circ, "input a\noutput y\nwire t\nt = AND(a, t)\ny = t\n", "CycleError", 3)
    assert "t -> t" in data["error"]["message"]


def test_three_cycle(run, circ):
    data = check_err(
        run, circ,
        "input a\noutput y\nwire p q r\np = BUF(q)\nq = BUF(r)\nr = BUF(p)\ny = AND(a, p)\n",
        "CycleError", 3,
    )
    msg = data["error"]["message"]
    assert any(c in msg for c in ("p -> q -> r -> p", "q -> r -> p -> q", "r -> p -> q -> r"))


def test_validation_error_without_json_exit_code(run, circ):
    name = circ("input a\noutput y\ny = AND(a, b)\n")
    r = run("check", name)
    assert r.code == 3
