"""Part 8: the `opt` command."""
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

MESSY = """input a b c d s
output y z w v
wire t1 t2 t3 t4 dead1 dead2 k

t1 = AND(b, a)
t2 = AND(a, b)
t3 = OR(t1, AND(c, OR(d, c)))
t4 = ITE(s, t2, NAND(c, d))
k = NOT(0)
dead1 = XOR(a, b, c)
dead2 = NOR(dead1, d)
y = AND(AND(t3, k), OR(t2, a))
z = XNOR(t4, XOR(a, a, b))
w = MUX(s, NOR(a, b), NOR(b, a))
v = OR(AND(a, 0), XOR(c, 0), MUX(1, d, s), NOT(1))
"""

CANONICAL = {"NOT", "AND", "OR", "XOR", "MUX", "BUF"}
NONCANON = {"ITE", "NAND", "NOR", "XNOR"}
ASSOC = ("AND", "OR", "XOR")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def write(tmp_path):
    def make(name, content):
        p = tmp_path / name
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        p.write_text(content)
        return p

    return make


def jrun(run, args, cwd):
    r = run([*args, "--json"], cwd=cwd)
    try:
        obj = json.loads(r.out)
    except ValueError:
        raise AssertionError("not JSON: %r / %r" % (r.out, r.err))
    return r, obj


def opt(run, path, out_name, extra=()):
    r, obj = jrun(run, ["opt", path.name, "-o", out_name, *extra], path.parent)
    assert r.code == 0, (r.out, r.err)
    expected = {"ok": True, "command": "opt", "out_path": out_name}
    if "--report" in extra:
        # Spec: when --report is used, the success object also has report_path.
        expected["report_path"] = extra[list(extra).index("--report") + 1]
    assert obj == expected, obj
    return (path.parent / out_name).read_text()


def expect_err(run, args, cwd, etype, code):
    r, obj = jrun(run, args, cwd)
    assert r.code == code, (r.out, r.err)
    assert obj["ok"] is False
    assert obj["command"] == "opt"
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype, obj
    assert isinstance(obj["error"]["message"], str) and obj["error"]["message"]
    return obj


def check_ports(run, path):
    r, obj = jrun(run, ["check", path.name], path.parent)
    assert r.code == 0, (r.out, r.err)
    return obj["inputs"], obj["outputs"]


def assert_correct(run, src, out, max_bits=16):
    """Output passes check, has same ports, and is 2val equivalent."""
    assert check_ports(run, out) == check_ports(run, src)
    r, obj = jrun(run, ["equiv", src.name, out.name, "--max-input-bits", str(max_bits)],
                  src.parent)
    assert r.code == 0, (r.out, r.err)
    assert obj["equivalent"] is True
    assert obj["method"] == "exhaustive"


_TOK = re.compile(r"\s*(0b[01_]+|0x[0-9a-fA-F_]+|\d+'[bhd][0-9a-fA-F_]+|\d+|[A-Za-z_][A-Za-z0-9_$]*|[(),{}\[\]:])")


def _tokens(s):
    pos, out = 0, []
    s = s.strip()
    while pos < len(s):
        m = _TOK.match(s, pos)
        assert m, "cannot tokenize %r at %d" % (s, pos)
        out.append(m.group(1))
        pos = m.end()
    return out


def _lit_value(tok):
    """Return (value, width or None) for literal token, else None."""
    if tok.startswith("0b"):
        b = tok[2:].replace("_", "")
        return int(b, 2), len(b)
    if tok.startswith("0x"):
        h = tok[2:].replace("_", "")
        return int(h, 16), 4 * len(h)
    if tok.isdigit():
        return int(tok), None
    return None


def parse_expr(s):
    """Parse into a tree: ('lit', v, w) | ('ref', text) | ('op', OP, [args]) | ('cat', [..])."""
    toks = _tokens(s)
    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else None

    def take():
        t = toks[pos[0]]
        pos[0] += 1
        return t

    def expr():
        t = take()
        if t == "{":
            items = [expr()]
            while peek() == ",":
                take()
                items.append(expr())
            assert take() == "}"
            return ("cat", items)
        lv = _lit_value(t)
        if lv is not None:
            return ("lit", lv[0], lv[1])
        if peek() == "(":
            take()
            args = [expr()]
            while peek() == ",":
                take()
                args.append(expr())
            assert take() == ")"
            return ("op", t.upper(), args)
        text = t
        if peek() == "[":
            while True:
                x = take()
                text += x
                if x == "]":
                    break
        return ("ref", text)

    e = expr()
    assert pos[0] == len(toks), s
    return e


def fmt(e):
    if e[0] == "lit":
        return "lit:%d:%s" % (e[1], e[2])
    if e[0] == "ref":
        return e[1]
    if e[0] == "cat":
        return "{" + ",".join(fmt(a) for a in e[1]) + "}"
    return "%s(%s)" % (e[1], ",".join(fmt(a) for a in e[2]))


def parse_circ(text):
    decl = {"input": [], "output": [], "wire": []}
    assigns = []
    for raw in text.splitlines():
        line = raw.split("#")[0].strip()
        if not line:
            continue
        head = line.split()[0]
        if head in decl:
            for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_$]*(?:\[[^\]]*\])?", line[len(head):]):
                decl[head].append(tok.split("[")[0])
            continue
        lhs, rhs = line.split("=", 1)
        assigns.append((lhs.strip(), parse_expr(rhs)))
    return decl, assigns


def walk(e):
    yield e
    if e[0] == "op":
        for a in e[2]:
            yield from walk(a)
    elif e[0] == "cat":
        for a in e[1]:
            yield from walk(a)


def refs(e):
    return {x[1].split("[")[0] for x in walk(e) if x[0] == "ref"}


def is_zero(e):
    return e[0] == "lit" and e[1] == 0


def is_ones(e, width=1):
    if e[0] != "lit":
        return False
    w = e[2] if e[2] is not None else width
    return e[1] == (1 << w) - 1


def assert_postconditions(text, fanin=None, scalar=True):
    decl, assigns = parse_circ(text)
    for lhs, e in assigns:
        for n in walk(e):
            if n[0] != "op":
                continue
            op, args = n[1], n[2]
            assert op not in NONCANON, (lhs, fmt(e))
            if scalar:
                assert op in CANONICAL, (lhs, fmt(e))
            if op in ASSOC:
                for a in args:
                    assert not (a[0] == "op" and a[1] == op), ("not flattened", lhs, fmt(e))
                keys = [fmt(a) for a in args]
                assert len(set(keys)) == len(keys), ("duplicate args", lhs, fmt(e))
                if all(a[0] == "ref" for a in args):
                    assert keys == sorted(keys), ("not sorted", lhs, fmt(e))
                if fanin is not None:
                    assert len(args) <= fanin, ("fanin", lhs, fmt(e))
            if op == "NOT":
                assert args[0][0] != "lit", (lhs, fmt(e))
            if op in ("AND", "XOR"):
                assert not any(is_zero(a) for a in args), (lhs, fmt(e))
            if op == "OR" and scalar:
                assert not any(is_ones(a) for a in args), (lhs, fmt(e))
            if op == "MUX":
                assert args[0][0] != "lit", (lhs, fmt(e))
                assert fmt(args[1]) != fmt(args[2]), (lhs, fmt(e))
    # CSE: no two assignments compute the same op expression
    rhs = [fmt(e) for _, e in assigns if e[0] == "op"]
    assert len(set(rhs)) == len(rhs), ("CSE", rhs)
    # DCE: every wire is reachable from some output
    deps = {}
    for lhs, e in assigns:
        deps.setdefault(lhs.split("[")[0], set()).update(refs(e))
    seen, stack = set(), list(decl["output"])
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(deps.get(n, ()))
    for wname in decl["wire"]:
        assert wname in seen, ("dead wire", wname)
    return decl, assigns


# ---------------------------------------------------------------------------
# basic behaviour
# ---------------------------------------------------------------------------


def test_opt_adder_basic(run, write):
    src = write("adder.circ", ADDER)
    text = opt(run, src, "clean.circ")
    assert_correct(run, src, src.parent / "clean.circ")
    assert_postconditions(text)


def test_opt_messy_default(run, write):
    src = write("messy.circ", MESSY)
    text = opt(run, src, "clean.circ")
    assert_correct(run, src, src.parent / "clean.circ")
    decl, _ = assert_postconditions(text)
    for d in ("dead1", "dead2"):
        assert d not in decl["wire"]


def test_opt_plain_mode_exit_zero(run, write):
    src = write("adder.circ", ADDER)
    r = run(["opt", src.name, "-o", "out.circ"], cwd=src.parent)
    assert r.code == 0, (r.out, r.err)
    assert (src.parent / "out.circ").exists()
    assert_correct(run, src, src.parent / "out.circ")


@pytest.mark.parametrize("pipeline", ["default", "clean", "area", "depth"])
def test_opt_pipelines_correct(run, write, pipeline):
    src = write("messy.circ", MESSY)
    text = opt(run, src, "o.circ", ["--pipeline", pipeline])
    assert_correct(run, src, src.parent / "o.circ")
    # non-canonical operators never survive
    _, assigns = parse_circ(text)
    for _, e in assigns:
        for n in walk(e):
            if n[0] == "op":
                assert n[1] in CANONICAL, fmt(e)


@pytest.mark.parametrize("passes", [
    "normalize", "normalize,dce", "normalize,constfold,algebra,cse,dce,fanin",
    "dce,cse,algebra,constfold,normalize",
])
def test_opt_custom_passes_correct(run, write, passes):
    src = write("messy.circ", MESSY)
    opt(run, src, "o.circ", ["--passes", passes])
    assert_correct(run, src, src.parent / "o.circ")


def test_opt_max_iters_one_correct(run, write):
    src = write("messy.circ", MESSY)
    opt(run, src, "o.circ", ["--max-iters", "1"])
    assert_correct(run, src, src.parent / "o.circ")


# ---------------------------------------------------------------------------
# individual postconditions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rhs", [
    "ITE(s, a, b)", "NAND(a, b, s)", "NOR(a, b)", "XNOR(a, b, s)",
    "NOT(NAND(NOR(a, s), XNOR(b, s)))",
])
def test_opt_noncanonical_removed(run, write, rhs):
    src = write("t.circ", "input a b s\noutput y\ny = %s\n" % rhs)
    text = opt(run, src, "o.circ")
    assert_correct(run, src, src.parent / "o.circ")
    assert_postconditions(text)
    for op in NONCANON:
        assert op + "(" not in text.upper()


def test_opt_flatten_and_sort(run, write):
    src = write("t.circ", "input a b c d e\noutput x y z\n"
                          "x = AND(e, AND(d, AND(c, b)), a)\n"
                          "y = OR(OR(e, c), OR(b, d))\n"
                          "z = XOR(XOR(e, d), XOR(c, b))\n")
    text = opt(run, src, "o.circ")
    assert_correct(run, src, src.parent / "o.circ")
    assert_postconditions(text)
    _, assigns = parse_circ(text)
    got = {lhs: fmt(e) for lhs, e in assigns}
    assert got["x"] == "AND(a,b,c,d,e)"
    assert got["y"] == "OR(b,c,d,e)"
    assert got["z"] == "XOR(b,c,d,e)"


@pytest.mark.parametrize("rhs,expected", [
    ("NOT(0)", "1"),
    ("NOT(1)", "0"),
    ("AND(a, 0)", "0"),
    ("OR(a, 1, b)", "1"),
    ("XOR(a, 0)", "a"),
    ("MUX(0, a, b)", "b"),
    ("MUX(1, a, b)", "a"),
    ("MUX(s, a, a)", "a"),
    ("AND(a, a)", "a"),
    ("OR(b, b)", "b"),
    ("XOR(a, a)", "0"),
    ("XOR(a, b, a)", "b"),
    ("OR(a, AND(a, b))", "a"),
    ("AND(a, OR(a, b))", "a"),
])
def test_opt_simplifications(run, write, rhs, expected):
    src = write("t.circ", "input a b s\noutput y\ny = %s\n" % rhs)
    text = opt(run, src, "o.circ")
    assert_correct(run, src, src.parent / "o.circ")
    assert_postconditions(text)
    _, assigns = parse_circ(text)
    # y must be computed trivially: directly a literal/name or a BUF of it
    (lhs, e), = [x for x in assigns if x[0] == "y"]
    while e[0] == "op" and e[1] == "BUF":
        e = e[2][0]
    if expected in ("0", "1"):
        assert e[0] == "lit" and e[1] == int(expected), fmt(e)
    else:
        assert e == ("ref", expected), fmt(e)


def test_opt_constant_wires_propagate(run, write):
    src = write("t.circ", "input a b\noutput y\nwire k z\n"
                          "k = NOT(0)\nz = AND(k, 0)\ny = OR(AND(a, k), z, AND(b, z))\n")
    text = opt(run, src, "o.circ")
    assert_correct(run, src, src.parent / "o.circ")
    assert_postconditions(text)
    _, assigns = parse_circ(text)
    for _, e in assigns:
        assert "b" not in refs(e)


def test_opt_cse(run, write):
    src = write("t.circ", "input a b c\noutput y z\nwire t1 t2\n"
                          "t1 = AND(a, b)\nt2 = AND(b, a)\n"
                          "y = OR(t1, c)\nz = XOR(t2, c)\n")
    text = opt(run, src, "o.circ")
    assert_correct(run, src, src.parent / "o.circ")
    _, assigns = assert_postconditions(text)
    ands = [e for _, e in assigns for n in walk(e) if n[0] == "op" and n[1] == "AND"]
    assert len(ands) == 1, text


def test_opt_cse_identical_outputs(run, write):
    src = write("t.circ", "input a b c\noutput y z\n"
                          "y = AND(a, OR(b, c))\nz = AND(OR(c, b), a)\n")
    text = opt(run, src, "o.circ")
    assert_correct(run, src, src.parent / "o.circ")
    assert_postconditions(text)


def test_opt_dce_removes_dead_wires(run, write):
    src = write("t.circ", "input a b c\noutput y\nwire u1 u2 used\n"
                          "u1 = XOR(a, c)\nu2 = AND(u1, b)\nused = OR(a, b)\n"
                          "y = NOT(used)\n")
    text = opt(run, src, "o.circ")
    assert_correct(run, src, src.parent / "o.circ")
    decl, assigns = assert_postconditions(text)
    assert "u1" not in decl["wire"] and "u2" not in decl["wire"]
    assert all(lhs not in ("u1", "u2") for lhs, _ in assigns)


def test_opt_dce_only_pass(run, write):
    src = write("t.circ", "input a b c\noutput y\nwire u1 u2\n"
                          "u1 = XOR(a, c)\nu2 = AND(u1, b)\ny = AND(a, b)\n")
    text = opt(run, src, "o.circ", ["--passes", "dce"])
    assert_correct(run, src, src.parent / "o.circ")
    decl, assigns = parse_circ(text)
    assert decl["wire"] == []
    assert [lhs for lhs, _ in assigns] == ["y"]


def test_opt_unused_input_kept(run, write):
    src = write("t.circ", "input a b c\noutput y\ny = AND(a, b)\n")
    text = opt(run, src, "o.circ")
    assert_correct(run, src, src.parent / "o.circ")
    decl, _ = parse_circ(text)
    assert sorted(decl["input"]) == ["a", "b", "c"]


WIDE = ("input a b c d e f g h\noutput x y z\n"
        "x = AND(a, b, c, d, e, f, g, h)\n"
        "y = OR(h, g, f, e, d)\n"
        "z = XOR(a, c, e, g, b)\n")


@pytest.mark.parametrize("k", [2, 3, 4])
def test_opt_fanin_limit(run, write, k):
    src = write("wide.circ", WIDE)
    text = opt(run, src, "narrow.circ", ["--fanin-limit", str(k)])
    assert_correct(run, src, src.parent / "narrow.circ")
    _, assigns = parse_circ(text)
    for _, e in assigns:
        for n in walk(e):
            if n[0] == "op" and n[1] in ASSOC:
                assert len(n[2]) <= k, fmt(e)
                for a in n[2]:
                    assert not (a[0] == "op" and a[1] == n[1]), fmt(e)


def test_opt_fanin_none_keeps_wide(run, write):
    src = write("wide.circ", WIDE)
    text = opt(run, src, "o.circ", ["--fanin-limit", "none"])
    assert_correct(run, src, src.parent / "o.circ")
    assert_postconditions(text)
    _, assigns = parse_circ(text)
    got = {lhs: fmt(e) for lhs, e in assigns}
    assert got["x"] == "AND(a,b,c,d,e,f,g,h)"


def test_opt_fanin_with_area_pipeline(run, write):
    src = write("wide.circ", WIDE)
    text = opt(run, src, "o.circ", ["--pipeline", "area", "--fanin-limit", "2"])
    assert_correct(run, src, src.parent / "o.circ")
    _, assigns = parse_circ(text)
    for _, e in assigns:
        for n in walk(e):
            if n[0] == "op" and n[1] in ASSOC:
                assert len(n[2]) <= 2, fmt(e)


def test_opt_rename_compact(run, write):
    src = write("wide.circ", WIDE)
    text = opt(run, src, "o.circ", ["--rename", "compact", "--fanin-limit", "2"])
    assert_correct(run, src, src.parent / "o.circ")
    decl, assigns = parse_circ(text)
    internal = [lhs for lhs, _ in assigns if lhs not in decl["output"]]
    assert internal, text
    assert internal == ["n%d" % i for i in range(len(internal))]
    assert sorted(decl["wire"]) == sorted(internal)


def test_opt_rename_compact_adder(run, write):
    src = write("adder.circ", ADDER)
    text = opt(run, src, "o.circ", ["--rename", "compact"])
    assert_correct(run, src, src.parent / "o.circ")
    decl, assigns = parse_circ(text)
    assert sorted(decl["input"]) == ["a", "b", "cin"]
    assert sorted(decl["output"]) == ["cout", "sum"]
    internal = [lhs for lhs, _ in assigns if lhs not in decl["output"]]
    assert internal == ["n%d" % i for i in range(len(internal))]
    for name in ("t1", "t2", "t3"):
        assert not re.search(r"\b%s\b" % name, text)


def test_opt_rename_keep(run, write):
    src = write("adder.circ", ADDER)
    text = opt(run, src, "o.circ", ["--rename", "keep"])
    assert_correct(run, src, src.parent / "o.circ")
    decl, _ = parse_circ(text)
    assert not any(re.fullmatch(r"n\d+", w) for w in decl["wire"])


# ---------------------------------------------------------------------------
# vectors
# ---------------------------------------------------------------------------


VEC = ("input a[3:0] b[3:0] s\noutput y[3:0] z[3:0] q\nwire t[3:0] dead[3:0]\n"
       "t = AND(b, a)\ndead = OR(a, b)\n"
       "y = ITE(s, t, AND(a, b))\n"
       "z = XNOR(OR(a, 0b0000), NAND(b, 0b1111))\n"
       "q = AND(REDUCE_OR(t), s, s)\n")


def test_opt_vectors_correct(run, write):
    src = write("vector.circ", VEC)
    text = opt(run, src, "o.circ")
    assert_correct(run, src, src.parent / "o.circ", max_bits=9)
    assert_postconditions(text, scalar=False)


def test_opt_vectors_json_output(run, write):
    src = write("vector.circ", VEC)
    opt(run, src, "o.json")
    data = json.loads((src.parent / "o.json").read_text())
    assert isinstance(data, dict)
    assert_correct(run, src, src.parent / "o.json", max_bits=9)


def test_opt_bench_rejects_vectors(run, write):
    src = write("vector.circ", VEC)
    obj = expect_err(run, ["opt", src.name, "-o", "vector.bench"], src.parent,
                     "UnsupportedFeatureError", 1)
    assert obj["error"]["file"] is None


def test_opt_bench_rejects_vectors_out_format(run, write):
    src = write("vector.circ", VEC)
    expect_err(run, ["opt", src.name, "-o", "v.out", "--out-format", "bench"], src.parent,
               "UnsupportedFeatureError", 1)


# ---------------------------------------------------------------------------
# output formats
# ---------------------------------------------------------------------------


def test_opt_bench_export_adder(run, write):
    src = write("adder.circ", ADDER)
    opt(run, src, "adder.bench")
    out = src.parent / "adder.bench"
    text = out.read_text()
    assert_correct(run, src, out)
    lines = [l for l in text.splitlines() if l.strip()]
    ins = [l for l in lines if l.startswith("INPUT(")]
    outs = [l for l in lines if l.startswith("OUTPUT(")]
    assigns = [l for l in lines if "=" in l]
    assert ins == ["INPUT(a)", "INPUT(b)", "INPUT(cin)"]
    assert outs == ["OUTPUT(cout)", "OUTPUT(sum)"]
    assert len(ins) + len(outs) + len(assigns) == len(lines)
    defined = {"a", "b", "cin"}
    for l in assigns:
        m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*) = ([A-Z]+)\(([^() ]*)\)", l)
        assert m, l
        args = m.group(3).split(",")
        for a in args:
            assert a in defined, ("dependency order", l)
        defined.add(m.group(1))
    assert {"cout", "sum"} <= defined


def test_opt_bench_export_matches_check(run, write):
    src = write("adder.circ", ADDER)
    opt(run, src, "adder.bench")
    r, obj = jrun(run, ["check", "adder.bench"], src.parent)
    assert r.code == 0
    assert obj["format"] == "bench"


def test_opt_out_format_overrides_extension(run, write):
    src = write("adder.circ", ADDER)
    opt(run, src, "out.txt", ["--out-format", "json"])
    data = json.loads((src.parent / "out.txt").read_text())
    assert [i["name"] for i in data["inputs"]] == ["a", "b", "cin"] or \
        sorted(i["name"] for i in data["inputs"]) == ["a", "b", "cin"]
    r, obj = jrun(run, ["check", "out.txt", "--format", "json"], src.parent)
    assert r.code == 0, (r.out, r.err)


def test_opt_out_format_circ(run, write):
    src = write("adder.circ", ADDER)
    opt(run, src, "out.bench", ["--out-format", "circ"])
    r, obj = jrun(run, ["check", "out.bench", "--format", "circ"], src.parent)
    assert r.code == 0, (r.out, r.err)
    assert obj["format"] == "circ"


def test_opt_unknown_extension(run, write):
    src = write("adder.circ", ADDER)
    expect_err(run, ["opt", src.name, "-o", "out.xyz"], src.parent,
               "UnknownOutputFormatError", 1)
    assert not (src.parent / "out.xyz").exists()


def test_opt_input_bench_and_json(run, write):
    bench = write("in.bench", "INPUT(a)\nINPUT(b)\nOUTPUT(y)\nt = NAND(a, b)\ny = NOT(t)\n")
    text = opt(run, bench, "o.circ")
    assert_correct(run, bench, bench.parent / "o.circ")
    assert_postconditions(text)
    opt(run, bench, "o2.json")
    assert_correct(run, bench, bench.parent / "o2.json")


def test_opt_input_format_override(run, write):
    src = write("adder.txt", ADDER)
    ref = write("adder.circ", ADDER)
    opt(run, src, "o.circ", ["--format", "circ"])
    assert_correct(run, ref, src.parent / "o.circ")


# ---------------------------------------------------------------------------
# determinism
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ext", ["circ", "json", "bench"])
def test_opt_deterministic(run, write, ext):
    src = write("messy.circ", MESSY)
    opt(run, src, "o1." + ext, ["--rename", "compact", "--report", "r1.json"])
    opt_r = run(["opt", src.name, "-o", "o2." + ext, "--rename", "compact",
                 "--report", "r2.json"], cwd=src.parent)
    assert opt_r.code == 0, (opt_r.out, opt_r.err)
    a = (src.parent / ("o1." + ext)).read_bytes()
    b = (src.parent / ("o2." + ext)).read_bytes()
    assert a == b
    assert (src.parent / "r1.json").read_bytes() == (src.parent / "r2.json").read_bytes()


def test_opt_idempotent_output_correct(run, write):
    src = write("messy.circ", MESSY)
    opt(run, src, "o1.circ")
    o1 = src.parent / "o1.circ"
    text2 = opt(run, o1, "o2.circ")
    assert_correct(run, src, src.parent / "o2.circ")
    assert_postconditions(text2)


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------

STAT_FIELDS = {"inputs_count", "outputs_count", "wires_count", "assignments_count",
               "edges_count", "depth", "op_histogram"}


def _stats(run, path):
    r, obj = jrun(run, ["stats", path.name], path.parent)
    assert r.code == 0, (r.out, r.err)
    return obj


def test_opt_report(run, write):
    src = write("messy.circ", MESSY)
    r, obj = jrun(run, ["opt", src.name, "-o", "clean.circ", "--report", "report.json"],
                  src.parent)
    assert r.code == 0, (r.out, r.err)
    assert obj == {"ok": True, "command": "opt", "out_path": "clean.circ",
                   "report_path": "report.json"}
    rep = json.loads((src.parent / "report.json").read_text())
    for key in ("input_stats", "output_stats"):
        assert STAT_FIELDS <= set(rep[key]), rep[key]
    si = _stats(run, src)
    so = _stats(run, src.parent / "clean.circ")
    for f in STAT_FIELDS:
        assert rep["input_stats"][f] == si[f], f
        assert rep["output_stats"][f] == so[f], f
    passes = rep["passes"]
    assert isinstance(passes, list) and passes
    for p in passes:
        assert set(p) >= {"name", "changed"}
        assert p["name"] in {"normalize", "constfold", "algebra", "cse", "dce", "fanin"}
        assert isinstance(p["changed"], bool)
    assert any(p["changed"] for p in passes)


def test_opt_report_custom_passes_single_iter(run, write):
    src = write("messy.circ", MESSY)
    opt(run, src, "o.circ", ["--passes", "normalize,dce", "--max-iters", "1",
                             "--report", "rep.json"])
    rep = json.loads((src.parent / "rep.json").read_text())
    assert [p["name"] for p in rep["passes"]] == ["normalize", "dce"]
    assert [p["changed"] for p in rep["passes"]] == [True, True]


def test_opt_report_iterates_until_fixpoint(run, write):
    src = write("messy.circ", MESSY)
    opt(run, src, "o.circ", ["--passes", "normalize,constfold,algebra,cse,dce",
                             "--max-iters", "50", "--report", "rep.json"])
    rep = json.loads((src.parent / "rep.json").read_text())
    names = [p["name"] for p in rep["passes"]]
    seq = ["normalize", "constfold", "algebra", "cse", "dce"]
    assert len(names) % 5 == 0 and len(names) >= 10
    assert names == seq * (len(names) // 5)
    iters = [rep["passes"][i:i + 5] for i in range(0, len(names), 5)]
    # last iteration made no change; all earlier ones did
    assert not any(p["changed"] for p in iters[-1])
    for it in iters[:-1]:
        assert any(p["changed"] for p in it)


def test_opt_report_max_iters_cap(run, write):
    src = write("messy.circ", MESSY)
    opt(run, src, "o.circ", ["--passes", "normalize,dce", "--max-iters", "2",
                             "--report", "rep.json"])
    rep = json.loads((src.parent / "rep.json").read_text())
    names = [p["name"] for p in rep["passes"]]
    assert names in (["normalize", "dce"], ["normalize", "dce", "normalize", "dce"])


def test_opt_report_default_max_iters_six(run, write):
    src = write("messy.circ", MESSY)
    opt(run, src, "o.circ", ["--passes", "normalize", "--report", "rep.json"])
    rep = json.loads((src.parent / "rep.json").read_text())
    names = [p["name"] for p in rep["passes"]]
    assert set(names) == {"normalize"}
    assert 1 <= len(names) <= 6
    assert rep["passes"][0]["changed"] is True


def test_opt_report_noop_circuit(run, write):
    src = write("t.circ", "input a b\noutput y\ny = AND(a, b)\n")
    opt(run, src, "o.circ", ["--passes", "normalize,dce", "--report", "rep.json"])
    rep = json.loads((src.parent / "rep.json").read_text())
    assert rep["passes"] == [{"name": "normalize", "changed": False},
                             {"name": "dce", "changed": False}] or (
        [p["name"] for p in rep["passes"]] == ["normalize", "dce"]
        and not any(p["changed"] for p in rep["passes"]))


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


def test_opt_verify_ok(run, write):
    src = write("messy.circ", MESSY)
    r, obj = jrun(run, ["opt", src.name, "-o", "clean.circ", "--verify",
                        "--max-input-bits", "16"], src.parent)
    assert r.code == 0, (r.out, r.err)
    assert obj == {"ok": True, "command": "opt", "out_path": "clean.circ"}
    assert_correct(run, src, src.parent / "clean.circ")


def test_opt_verify_randomized_ok(run, write):
    src = write("vector.circ", VEC)
    r, obj = jrun(run, ["opt", src.name, "-o", "o.circ", "--verify",
                        "--max-input-bits", "4", "--trials", "300", "--seed", "7"],
                  src.parent)
    assert r.code == 0, (r.out, r.err)
    assert obj == {"ok": True, "command": "opt", "out_path": "o.circ"}


def test_opt_verify_with_report(run, write):
    src = write("adder.circ", ADDER)
    r, obj = jrun(run, ["opt", src.name, "-o", "o.circ", "--verify", "--max-input-bits",
                        "8", "--report", "rep.json"], src.parent)
    assert r.code == 0, (r.out, r.err)
    assert obj == {"ok": True, "command": "opt", "out_path": "o.circ",
                   "report_path": "rep.json"}


def test_opt_verify_requires_max_input_bits(run, write):
    src = write("adder.circ", ADDER)
    r, obj = jrun(run, ["opt", src.name, "-o", "o.circ", "--verify"], src.parent)
    assert r.code == 1, (r.out, r.err)
    assert obj["ok"] is False
    assert obj["command"] == "opt"
    assert obj["error"]["type"] == "CliUsageError"


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------


def test_opt_invalid_input_circuit(run, write):
    src = write("bad.circ", "input a\noutput y\ny = AND(a, q)\n")
    expect_err(run, ["opt", src.name, "-o", "o.circ"], src.parent, "UndefinedNameError", 3)


def test_opt_missing_output_flag(run, write):
    src = write("adder.circ", ADDER)
    r, obj = jrun(run, ["opt", src.name], src.parent)
    assert r.code == 1, (r.out, r.err)
    assert obj["ok"] is False
    assert obj["command"] == "opt"
