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


def sig(name):
    return {"name": name, "msb": 0, "lsb": 0}


def check_ok(run, path):
    r = run(["check", str(path), "--json"], cwd=path.parent)
    assert r.code == 0, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is True
    assert obj["command"] == "check"
    assert obj["format"] == "circ"
    return obj


def check_err(run, path, etype, code):
    r = run(["check", path.name, "--json"], cwd=path.parent)
    assert r.code == code, (r.out, r.err)
    obj = json.loads(r.out)
    assert obj["ok"] is False
    assert obj["command"] == "check"
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype, obj
    assert isinstance(obj["error"]["message"], str) and obj["error"]["message"]
    return obj


def test_full_adder_example(run, circ):
    p = circ(ADDER, "adder.circ")
    obj = check_ok(run, p)
    assert obj["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert obj["outputs"] == [sig("cout"), sig("sum")]


def test_full_adder_plain_exit_zero(run, circ):
    p = circ(ADDER, "adder.circ")
    r = run(["check", p.name], cwd=p.parent)
    assert r.code == 0


def test_json_stdout_single_object(run, circ):
    p = circ(ADDER, "adder.circ")
    r = run(["check", p.name, "--json"], cwd=p.parent)
    # Must parse as exactly one JSON object (json.loads rejects trailing data)
    obj = json.loads(r.out)
    assert isinstance(obj, dict)


def test_json_flag_before_command(run, circ):
    p = circ(ADDER, "adder.circ")
    r = run(["--json", "check", p.name], cwd=p.parent)
    assert r.code == 0
    assert json.loads(r.out)["command"] == "check"


def test_sorted_lexicographically(run, circ):
    p = circ("input b a2 a10 B\noutput z y\ny = AND(b, a2)\nz = OR(a10, B)\n")
    obj = check_ok(run, p)
    assert [s["name"] for s in obj["inputs"]] == sorted(["b", "a2", "a10", "B"])
    assert [s["name"] for s in obj["outputs"]] == ["y", "z"]


def test_multiple_declaration_lines_and_no_wires(run, circ):
    p = circ("input a\ninput b\noutput y\noutput z\ny = AND(a, b)\nz = NOT(a)\n")
    obj = check_ok(run, p)
    assert obj["inputs"] == [sig("a"), sig("b")]
    assert obj["outputs"] == [sig("y"), sig("z")]


def test_comments_and_blank_lines(run, circ):
    text = "# header comment\n\ninput a b\n   # indented comment\n\noutput y\n\n\t# tab comment\ny = NAND(a, b)\n\n"
    obj = check_ok(run, circ(text))
    assert obj["inputs"] == [sig("a"), sig("b")]


def test_keywords_and_ops_case_insensitive(run, circ):
    text = "INPUT a b\nOutput y z\nWiRe t\nt = xor(a, b)\ny = Nor(t, a)\nz = bUf(t)\n"
    obj = check_ok(run, circ(text))
    assert obj["inputs"] == [sig("a"), sig("b")]
    assert obj["outputs"] == [sig("y"), sig("z")]


def test_names_case_sensitive(run, circ):
    text = "input Foo foo\noutput Y y\nY = AND(Foo, foo)\ny = OR(foo, Foo)\n"
    obj = check_ok(run, circ(text))
    assert [s["name"] for s in obj["inputs"]] == sorted(["Foo", "foo"])
    assert [s["name"] for s in obj["outputs"]] == sorted(["Y", "y"])


def test_all_operators_and_literals(run, circ):
    text = (
        "input a b c\n"
        "output o1 o2 o3 o4 o5 o6 o7 o8 o9 o10\n"
        "o1 = NOT(a)\n"
        "o2 = BUF(b)\n"
        "o3 = AND(a, b, c)\n"
        "o4 = OR(a, b)\n"
        "o5 = XOR(a, b, c)\n"
        "o6 = NAND(a, 1)\n"
        "o7 = NOR(0, b)\n"
        "o8 = XNOR(a, b, c, 1)\n"
        "o9 = 0\n"
        "o10 = 1\n"
    )
    obj = check_ok(run, circ(text))
    assert len(obj["outputs"]) == 10


def test_nested_expressions_and_identifier_rhs(run, circ):
    text = "input a b c\noutput y z\ny = OR(AND(a, NOT(b)), XOR(b, NAND(a, c)))\nz = a\n"
    check_ok(run, circ(text))


def test_identifier_containing_X(run, circ):
    text = "input myXvar Xa\noutput y\ny = AND(myXvar, Xa)\n"
    obj = check_ok(run, circ(text))
    assert [s["name"] for s in obj["inputs"]] == sorted(["myXvar", "Xa"])


def test_underscore_identifiers(run, circ):
    text = "input _a b_1\noutput out_y\nout_y = OR(_a, b_1)\n"
    check_ok(run, circ(text))


def test_assignment_order_independent(run, circ):
    # wire used before its assignment line: still acyclic
    text = "input a b\noutput y\nwire t\ny = NOT(t)\nt = AND(a, b)\n"
    check_ok(run, circ(text))


# ---------------- parse errors ----------------


def test_parse_error_example(run, circ):
    p = circ("input a b\noutput y\ny = AND(a, b\n", "bad.circ")
    obj = check_err(run, p, "CircParseError", 2)
    assert obj["error"]["file"] == "bad.circ"
    assert obj["error"]["line"] == 3
    assert obj["error"]["col"] == 12


def test_parse_error_plain_exit_code(run, circ):
    p = circ("input a b\noutput y\ny = AND(a, b\n", "bad.circ")
    r = run(["check", p.name], cwd=p.parent)
    assert r.code == 2


def test_parse_error_has_location(run, circ):
    p = circ("input a\noutput y\n\ny = = a\n")
    obj = check_err(run, p, "CircParseError", 2)
    assert obj["error"]["file"] == "t.circ"
    assert obj["error"]["line"] == 4
    assert isinstance(obj["error"]["col"], int) and obj["error"]["col"] >= 1


@pytest.mark.parametrize(
    "text",
    [
        # Part 3 made `v[msb:lsb]` declarations and `a[i]` indexing valid; only
        # malformed bracket syntax is still a parse error.
        "input a\noutput y[1]\ny = BUF(a)\n",
        "input a[0:3]\noutput y\ny = BUF(a[0])\n",
        "input a[3:]\noutput y\ny = BUF(a[0])\n",
        "input a\noutput y\ny = BUF(a[])\n",
    ],
)
def test_brackets_rejected(run, circ, text):
    obj = check_err(run, circ(text), "CircParseError", 2)
    assert isinstance(obj["error"]["line"], int)


def test_brackets_now_vector_semantics(run, circ):
    # Part 3: vector declaration is valid, but width 4 -> width 1 assignment mismatches.
    check_err(run, circ("input a[3:0]\noutput y\ny = BUF(a)\n"), "WidthMismatchError", 3)
    # Part 3: a scalar is implicitly [0:0], so a[0] is a valid bit index.
    r = run(["check", "t.circ"], cwd=circ("input a\noutput y\ny = BUF(a[0])\n").parent)
    assert r.code == 0, (r.out, r.err)


@pytest.mark.parametrize(
    "rhs",
    ["X", "AND(a, X)", "OR(X, a)", "NOT(X)"],
)
def test_literal_X_rejected(run, circ, rhs):
    text = f"input a\noutput y\ny = {rhs}\n"
    obj = check_err(run, circ(text), "CircParseError", 2)
    assert obj["error"]["line"] == 3


def test_parse_error_missing_rhs(run, circ):
    obj = check_err(run, circ("input a\noutput y\ny =\n"), "CircParseError", 2)
    assert obj["error"]["line"] == 3


def test_parse_error_trailing_garbage(run, circ):
    obj = check_err(run, circ("input a b\noutput y\ny = AND(a, b))\n"), "CircParseError", 2)
    assert obj["error"]["line"] == 3


# ---------------- validation errors ----------------


def test_declaration_after_assignment(run, circ):
    text = "input a\noutput y z\ny = NOT(a)\nwire t\nz = BUF(a)\n"
    check_err(run, circ(text), "DeclarationAfterAssignmentError", 3)


def test_declaration_after_assignment_input(run, circ):
    text = "input a\noutput y\ny = NOT(a)\ninput b\n"
    check_err(run, circ(text), "DeclarationAfterAssignmentError", 3)


@pytest.mark.parametrize(
    "decls",
    [
        "input a b\noutput y a\n",
        "input a b\noutput y\nwire b\n",
        "input a b\ninput a\noutput y\n",
        "input a b\noutput y\nwire t t\n",
    ],
)
def test_duplicate_names(run, circ, decls):
    text = decls + "y = AND(a, b)\n"
    check_err(run, circ(text), "DuplicateNameError", 3)


def test_undefined_name_in_expression(run, circ):
    text = "input a\noutput y\ny = AND(a, q)\n"
    check_err(run, circ(text), "UndefinedNameError", 3)


def test_undefined_lhs(run, circ):
    text = "input a\noutput y\ny = NOT(a)\nq = BUF(a)\n"
    check_err(run, circ(text), "UndefinedNameError", 3)


def test_undefined_name_case_sensitive(run, circ):
    text = "input a\noutput y\ny = NOT(A)\n"
    check_err(run, circ(text), "UndefinedNameError", 3)


def test_input_assignment(run, circ):
    text = "input a b\noutput y\ny = AND(a, b)\na = NOT(b)\n"
    check_err(run, circ(text), "InputAssignmentError", 3)


def test_unassigned_output(run, circ):
    text = "input a b\noutput y z\ny = AND(a, b)\n"
    check_err(run, circ(text), "UnassignedSignalError", 3)


def test_unassigned_wire(run, circ):
    text = "input a b\noutput y\nwire t\ny = AND(a, b)\n"
    check_err(run, circ(text), "UnassignedSignalError", 3)


def test_multiple_assignment_output(run, circ):
    text = "input a b\noutput y\ny = AND(a, b)\ny = OR(a, b)\n"
    check_err(run, circ(text), "MultipleAssignmentError", 3)


def test_multiple_assignment_wire(run, circ):
    text = "input a b\noutput y\nwire t\nt = AND(a, b)\nt = OR(a, b)\ny = BUF(t)\n"
    check_err(run, circ(text), "MultipleAssignmentError", 3)


@pytest.mark.parametrize(
    "rhs",
    ["NOT(a, b)", "BUF(a, b)", "AND(a)", "OR(a)", "XOR(a)", "NAND(b)", "NOR(a)", "XNOR(b)"],
)
def test_arity_errors(run, circ, rhs):
    text = f"input a b\noutput y\ny = {rhs}\n"
    check_err(run, circ(text), "ArityError", 3)


def test_arity_error_nested(run, circ):
    text = "input a b\noutput y\ny = AND(a, NOT(a, b))\n"
    check_err(run, circ(text), "ArityError", 3)


def _rotations(cycle):
    # cycle like ["t1", "t2"]; yields "t1 -> t2 -> t1", "t2 -> t1 -> t2"
    out = []
    for i in range(len(cycle)):
        rot = cycle[i:] + cycle[:i]
        out.append(" -> ".join(rot + [rot[0]]))
    return out


def test_cycle_two_wires(run, circ):
    text = "input a\noutput y\nwire t1 t2\nt1 = AND(a, t2)\nt2 = NOT(t1)\ny = BUF(t1)\n"
    obj = check_err(run, circ(text), "CycleError", 3)
    msg = obj["error"]["message"]
    # t1 depends on t2 depends on t1; accept either direction/rotation
    candidates = _rotations(["t1", "t2"])
    assert any(c in msg for c in candidates), msg


def test_cycle_three_wires(run, circ):
    text = (
        "input a\noutput y\nwire p q r\n"
        "p = AND(a, q)\nq = OR(a, r)\nr = NOT(p)\ny = BUF(p)\n"
    )
    obj = check_err(run, circ(text), "CycleError", 3)
    msg = obj["error"]["message"]
    candidates = _rotations(["p", "q", "r"]) + _rotations(["p", "r", "q"])
    assert any(c in msg for c in candidates), msg


def test_self_loop(run, circ):
    text = "input a\noutput y\ny = AND(a, y)\n"
    obj = check_err(run, circ(text), "CycleError", 3)
    assert "y -> y" in obj["error"]["message"]


def test_validation_error_plain_exit_code(run, circ):
    p = circ("input a\noutput y\ny = AND(a, q)\n")
    r = run(["check", p.name], cwd=p.parent)
    assert r.code == 3
