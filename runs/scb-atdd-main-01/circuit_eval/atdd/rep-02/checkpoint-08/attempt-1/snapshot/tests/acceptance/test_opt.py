"""Part 8 acceptance tests: the `opt` optimizer command."""
import json
import re

import pytest


# ------------------------------------------------------------------ circuits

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
output y z w q
wire u1 u2 u3 dead1 dead2 k
u1 = NAND(a, b)
u2 = NOR(c, d)
u3 = XNOR(a, c)
k = ITE(s, u1, u2)
dead1 = AND(a, b, c)
dead2 = OR(dead1, d)
y = AND(AND(k, u3), AND(a, a), 1)
z = OR(OR(b, 0), AND(b, c), XOR(d, d))
w = MUX(s, u3, u3)
q = XOR(NOT(NOT(a)), NAND(b, b), 0)
"""

VECTOR = """input a[3:0] b[3:0] s
output y[3:0] z[3:0] r
wire t[3:0]
t = AND(a, b)
y = MUX(s, t, OR(a, 4'h0))
z = XOR(AND(b, a), 4'h0)
r = REDUCE_OR(t)
"""

CANONICAL_OPS = {"NOT", "AND", "OR", "XOR", "MUX", "BUF"}
NON_CANONICAL = {"ITE", "NAND", "NOR", "XNOR"}
ASSOC = {"AND", "OR", "XOR"}


# ------------------------------------------------------------ expr parsing

TOKEN_RE = re.compile(
    r"\s*(?:(\d+'[bBhHdD][0-9a-fA-F_xXzZ]+)|(\d+)|([A-Za-z_][A-Za-z0-9_]*)"
    r"|([(),{}\[\]:]))")


def tokenize(text):
    pos = 0
    toks = []
    text = text.strip()
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        assert m and m.end() > pos, "cannot tokenize %r at %d" % (text, pos)
        pos = m.end()
        if m.group(1):
            toks.append(("lit", m.group(1)))
        elif m.group(2):
            toks.append(("num", m.group(2)))
        elif m.group(3):
            toks.append(("id", m.group(3)))
        else:
            toks.append(("p", m.group(4)))
    return toks


def lit_value(text):
    """Return (width, int value) of a literal; width None if unsized."""
    if "'" in text:
        w, rest = text.split("'", 1)
        base = {"b": 2, "h": 16, "d": 10}[rest[0].lower()]
        digits = rest[1:].replace("_", "")
        return int(w), int(digits, base)
    return None, int(text)


class Parser:
    def __init__(self, text):
        self.toks = tokenize(text)
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def expect(self, v):
        t = self.take()
        assert t == ("p", v), (t, v, self.toks)

    def parse(self):
        e = self.expr()
        assert self.i == len(self.toks), self.toks
        return e

    def args(self, close):
        out = [self.expr()]
        while self.peek() == ("p", ","):
            self.take()
            out.append(self.expr())
        self.expect(close)
        return out

    def expr(self):
        kind, val = self.take()
        if kind in ("lit", "num"):
            return ("lit", val)
        if kind == "p" and val == "{":
            return ("cat", self.args("}"))
        assert kind == "id", (kind, val)
        if self.peek() == ("p", "("):
            self.take()
            return ("op", val.upper(), self.args(")"))
        if self.peek() == ("p", "["):
            self.take()
            hi = self.take()[1]
            lo = hi
            if self.peek() == ("p", ":"):
                self.take()
                lo = self.take()[1]
            self.expect("]")
            return ("ref", val, (int(hi), int(lo)))
        return ("ref", val, None)


def parse_expr(text):
    return Parser(text).parse()


def walk(e):
    yield e
    if e[0] == "op" or e[0] == "cat":
        for a in (e[2] if e[0] == "op" else e[1]):
            yield from walk(a)


def ops_in(e):
    return [n for n in walk(e) if n[0] == "op"]


def show(e):
    if e[0] == "lit":
        return e[1]
    if e[0] == "ref":
        if e[2] is None:
            return e[1]
        return "%s[%d:%d]" % (e[1], e[2][0], e[2][1])
    if e[0] == "cat":
        return "{" + ",".join(show(a) for a in e[1]) + "}"
    return e[1] + "(" + ",".join(show(a) for a in e[2]) + ")"


def is_zero_lit(e):
    return e[0] == "lit" and lit_value(e[1])[1] == 0


def is_ones_lit(e):
    if e[0] != "lit":
        return False
    w, v = lit_value(e[1])
    if w is None:
        return v == 1
    return v == (1 << w) - 1


def is_const_lit(e):
    return e[0] == "lit"


# ------------------------------------------------------------ circ parsing

def parse_circ(text):
    """Parse a .circ file into decl dict and ordered list of (lhs, expr)."""
    decls = {"input": [], "output": [], "wire": []}
    assigns = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        kw = line.split(None, 1)[0]
        if kw in decls and "=" not in line:
            rest = line[len(kw):]
            names = re.findall(r"([A-Za-z_][A-Za-z0-9_]*)(\[\d+:\d+\])?", rest)
            decls[kw].extend(n for n, _ in names)
            continue
        assert "=" in line, line
        lhs, rhs = line.split("=", 1)
        assigns.append((lhs.strip(), parse_expr(rhs)))
    return decls, assigns


# ----------------------------------------------------------------- helpers

def ok_json(res, command="opt"):
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is True
    assert obj["command"] == command
    return obj


def assert_error(res, code, etype, command="opt"):
    assert res.code == code, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["ok"] is False
    assert obj["command"] == command
    assert obj["exit_code"] == code
    assert obj["error"]["type"] == etype, obj
    return obj


def do_opt(run, src, out, *flags):
    res = run("opt", src, "-o", out, *flags, "--json")
    obj = ok_json(res)
    assert obj["out_path"] == out
    return obj


def assert_correct(run, src, out):
    """Output passes check, same interface, and is equivalent."""
    a = ok_json(run("check", src, "--json"), "check")
    b = ok_json(run("check", out, "--json"), "check")
    assert a["inputs"] == b["inputs"]
    assert a["outputs"] == b["outputs"]
    res = run("equiv", src, out, "--max-input-bits", "16", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    obj = res.json()
    assert obj["equivalent"] is True, obj
    assert obj["method"] == "exhaustive"


def assert_canonical(assigns):
    for lhs, e in assigns:
        for n in ops_in(e):
            assert n[1] in CANONICAL_OPS, (lhs, show(e))


def assert_postconditions(assigns, decls, check_flat=True):
    assert_canonical(assigns)
    for lhs, e in assigns:
        for n in ops_in(e):
            op, args = n[1], n[2]
            if op in ASSOC and check_flat:
                for a in args:
                    assert not (a[0] == "op" and a[1] == op), (lhs, show(e))
            if op == "NOT":
                assert not is_const_lit(args[0]), (lhs, show(e))
            if op == "AND":
                assert not any(is_zero_lit(a) for a in args), (lhs, show(e))
            if op == "OR":
                assert not any(is_ones_lit(a) for a in args), (lhs, show(e))
            if op == "XOR":
                assert not any(is_zero_lit(a) for a in args), (lhs, show(e))
            if op == "MUX":
                assert not is_const_lit(args[0]), (lhs, show(e))
                assert show(args[1]) != show(args[2]), (lhs, show(e))
            if op in ("AND", "OR", "XOR"):
                shown = [show(a) for a in args]
                assert len(shown) == len(set(shown)), (lhs, show(e))
    # CSE: no two assignments compute the same non-trivial expression
    rhs = [show(e) for _, e in assigns
           if e[0] == "op" and e[1] != "BUF"]
    assert len(rhs) == len(set(rhs)), rhs
    # DCE: every internal wire reachable from an output
    amap = {lhs: e for lhs, e in assigns}
    seen = set()
    stack = list(decls["output"])
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        if n in amap:
            for node in walk(amap[n]):
                if node[0] == "ref":
                    stack.append(node[1])
    for w in decls["wire"]:
        assert w in seen, "dead wire %s" % w


def stats(run, path):
    return ok_json(run("stats", path, "--json"), "stats")


def output_hist(run, path):
    return stats(run, path)["op_histogram"]


def only_buf_ops(run, path):
    hist = output_hist(run, path)
    for k, v in hist.items():
        if k != "BUF":
            assert v == 0, (k, hist)


# ===================================================================== basic

def test_opt_success_json_and_correct(run, circ, tmp_path):
    src = circ(ADDER, "adder.circ")
    res = run("opt", src, "-o", "clean.circ", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "clean.circ"}
    assert (tmp_path / "clean.circ").exists()
    assert_correct(run, src, "clean.circ")


def test_opt_without_json_exit_zero(run, circ, tmp_path):
    src = circ(MESSY, "messy.circ")
    res = run("opt", src, "-o", "clean.circ")
    assert res.code == 0, (res.stdout, res.stderr)
    assert (tmp_path / "clean.circ").exists()
    assert_correct(run, src, "clean.circ")


def test_opt_messy_default_postconditions(run, circ, tmp_path):
    src = circ(MESSY, "messy.circ")
    do_opt(run, src, "clean.circ")
    assert_correct(run, src, "clean.circ")
    decls, assigns = parse_circ((tmp_path / "clean.circ").read_text())
    assert_postconditions(assigns, decls)
    assert "dead1" not in decls["wire"]
    assert "dead2" not in decls["wire"]


@pytest.mark.parametrize("pipeline", ["default", "clean", "area", "depth"])
def test_opt_pipelines_correct_and_canonical(run, circ, tmp_path, pipeline):
    src = circ(MESSY, "messy.circ")
    do_opt(run, src, "out.circ", "--pipeline", pipeline)
    assert_correct(run, src, "out.circ")
    decls, assigns = parse_circ((tmp_path / "out.circ").read_text())
    assert_canonical(assigns)
    assert_postconditions(assigns, decls, check_flat=(pipeline != "area"))


def test_opt_custom_passes(run, circ, tmp_path):
    src = circ(MESSY, "messy.circ")
    do_opt(run, src, "out.circ", "--passes", "normalize,dce")
    assert_correct(run, src, "out.circ")
    decls, assigns = parse_circ((tmp_path / "out.circ").read_text())
    assert_canonical(assigns)


def test_opt_vector_circuit(run, circ, tmp_path):
    src = circ(VECTOR, "vec.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    decls, assigns = parse_circ((tmp_path / "out.circ").read_text())
    for lhs, e in assigns:
        for n in ops_in(e):
            assert n[1] not in NON_CANONICAL
            if n[1] in ("AND", "OR", "XOR"):
                if n[1] in ("AND", "XOR"):
                    assert not any(is_zero_lit(a) for a in n[2]), show(e)


@pytest.mark.parametrize("fmt", ["json", "bench"])
def test_opt_input_formats(run, circ, tmp_path, fmt):
    src = circ(ADDER, "adder.circ")
    # produce another-format copy via opt itself? use hand-written instead
    if fmt == "json":
        data = {
            "format_version": 1,
            "inputs": [{"name": n, "msb": 0, "lsb": 0} for n in ("a", "b", "cin")],
            "outputs": [{"name": n, "msb": 0, "lsb": 0} for n in ("cout", "sum")],
            "wires": [{"name": n, "msb": 0, "lsb": 0} for n in ("t1", "t2", "t3")],
            "assignments": [
                {"lhs": "t1", "rhs": "XOR(a, b)"},
                {"lhs": "sum", "rhs": "XOR(t1, cin)"},
                {"lhs": "t2", "rhs": "AND(a, b)"},
                {"lhs": "t3", "rhs": "AND(cin, t1)"},
                {"lhs": "cout", "rhs": "OR(t2, t3)"},
            ],
        }
        (tmp_path / "in.dat").write_text(json.dumps(data))
    else:
        (tmp_path / "in.dat").write_text(
            "INPUT(a)\nINPUT(b)\nINPUT(cin)\nOUTPUT(sum)\nOUTPUT(cout)\n"
            "t1 = XOR(a, b)\nsum = XOR(t1, cin)\nt2 = AND(a, b)\n"
            "t3 = AND(cin, t1)\ncout = OR(t2, t3)\n")
    do_opt(run, "in.dat", "out.circ", "--format", fmt)
    assert_correct(run, src, "out.circ")


# =========================================================== postconditions

def test_opt_non_canonical_operators_rewritten(run, circ, tmp_path):
    src = circ("input a b s\noutput p q r t\n"
               "p = ITE(s, a, b)\nq = NAND(a, b)\nr = NOR(a, b)\n"
               "t = XNOR(a, b)\n", "nc.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    hist = output_hist(run, "out.circ")
    for op in ("NAND", "NOR", "XNOR"):
        assert hist[op] == 0, hist
    text = (tmp_path / "out.circ").read_text()
    for op in NON_CANONICAL:
        assert op + "(" not in text.upper(), text


def test_opt_flattens_nested_assoc(run, circ, tmp_path):
    src = circ("input a b c d\noutput x y z\n"
               "x = AND(d, AND(c, AND(b, a)))\n"
               "y = OR(OR(d, a), OR(b, c))\n"
               "z = XOR(c, XOR(b, XOR(d, a)))\n", "n.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    decls, assigns = parse_circ((tmp_path / "out.circ").read_text())
    assert_postconditions(assigns, decls)
    amap = dict(assigns)
    for name, op in (("x", "AND"), ("y", "OR"), ("z", "XOR")):
        e = amap[name]
        assert e[0] == "op" and e[1] == op, show(e)
        assert sorted(show(a) for a in e[2]) == ["a", "b", "c", "d"], show(e)


def test_opt_sorted_args_permutation_invariant(run, circ, tmp_path):
    a = circ("input a b c d\noutput y z\ny = AND(c, a, d, b)\n"
             "z = OR(d, XOR(b, c), a)\n", "p1.circ")
    b = circ("input a b c d\noutput y z\ny = AND(b, d, a, c)\n"
             "z = OR(a, d, XOR(c, b))\n", "p2.circ")
    do_opt(run, a, "o1.circ")
    do_opt(run, b, "o2.circ")
    assert (tmp_path / "o1.circ").read_bytes() == (tmp_path / "o2.circ").read_bytes()


def test_opt_trivial_constants_folded(run, circ, tmp_path):
    src = circ("input a b s\noutput y1 y2 y3 y4 y5 y6 y7 y8\n"
               "y1 = NOT(0)\ny2 = AND(a, 0)\ny3 = OR(a, 1)\n"
               "y4 = XOR(a, 0)\ny5 = MUX(0, a, b)\ny6 = MUX(1, a, b)\n"
               "y7 = MUX(s, a, a)\ny8 = NOT(1)\n", "k.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    only_buf_ops(run, "out.circ")
    decls, assigns = parse_circ((tmp_path / "out.circ").read_text())
    assert_postconditions(assigns, decls)


def test_opt_vector_constants_folded(run, circ, tmp_path):
    src = circ("input v[3:0]\noutput y[3:0] z[3:0] x[3:0]\n"
               "y = AND(v, 4'h0)\nz = OR(v, 4'hF)\nx = XOR(4'b0000, v)\n",
               "vk.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    only_buf_ops(run, "out.circ")


def test_opt_duplicate_args_removed(run, circ, tmp_path):
    src = circ("input a b c\noutput x y z\n"
               "x = AND(a, b, a, c)\ny = OR(b, b, c)\nz = XOR(a, b, a, c)\n",
               "d.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    decls, assigns = parse_circ((tmp_path / "out.circ").read_text())
    assert_postconditions(assigns, decls)
    amap = dict(assigns)
    assert sorted(show(a) for a in amap["x"][2]) == ["a", "b", "c"]
    assert sorted(show(a) for a in amap["y"][2]) == ["b", "c"]
    assert amap["z"][0] == "op" and amap["z"][1] == "XOR"
    assert sorted(show(a) for a in amap["z"][2]) == ["b", "c"]


def test_opt_xor_pair_cancels_to_constant(run, circ, tmp_path):
    src = circ("input a\noutput y\ny = XOR(a, a)\n", "x.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    only_buf_ops(run, "out.circ")


def test_opt_absorption(run, circ, tmp_path):
    src = circ("input a b\noutput y z\n"
               "y = OR(a, AND(a, b))\nz = AND(b, OR(b, a))\n", "ab.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    only_buf_ops(run, "out.circ")


def test_opt_cse(run, circ, tmp_path):
    src = circ("input a b c\noutput y z\nwire p q\n"
               "p = AND(a, b)\nq = AND(b, a)\n"
               "y = OR(p, c)\nz = XOR(q, c)\n", "cse.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    assert output_hist(run, "out.circ")["AND"] == 1
    decls, assigns = parse_circ((tmp_path / "out.circ").read_text())
    assert_postconditions(assigns, decls)


def test_opt_cse_identical_outputs(run, circ, tmp_path):
    src = circ("input a b\noutput y z\ny = AND(a, b)\nz = AND(b, a)\n",
               "cse2.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    decls, assigns = parse_circ((tmp_path / "out.circ").read_text())
    assert_postconditions(assigns, decls)


def test_opt_dce(run, circ, tmp_path):
    src = circ("input a b\noutput y\nwire dead live\n"
               "dead = AND(a, b)\nlive = NOT(a)\ny = OR(live, b)\n", "dce.circ")
    do_opt(run, src, "out.circ")
    assert_correct(run, src, "out.circ")
    text = (tmp_path / "out.circ").read_text()
    assert "dead" not in text
    decls, assigns = parse_circ(text)
    assert_postconditions(assigns, decls)


def test_opt_dce_only_pass(run, circ, tmp_path):
    src = circ("input a b\noutput y\nwire dead\n"
               "dead = AND(a, b)\ny = OR(a, b)\n", "dce.circ")
    do_opt(run, src, "out.circ", "--passes", "dce")
    assert_correct(run, src, "out.circ")
    assert "dead" not in (tmp_path / "out.circ").read_text()


# =================================================================== fanin

WIDE = ("input a b c d e f g\noutput x y z\n"
        "x = AND(a, b, c, d, e, f, g)\n"
        "y = OR(g, f, e, d, c, b, a)\n"
        "z = XOR(a, c, e, g, b, d)\n")


@pytest.mark.parametrize("k", ["2", "3", "4"])
def test_opt_fanin_limit(run, circ, tmp_path, k):
    src = circ(WIDE, "wide.circ")
    do_opt(run, src, "narrow.circ", "--fanin-limit", k)
    assert_correct(run, src, "narrow.circ")
    decls, assigns = parse_circ((tmp_path / "narrow.circ").read_text())
    assert_canonical(assigns)
    for lhs, e in assigns:
        for n in ops_in(e):
            if n[1] in ASSOC:
                assert len(n[2]) <= int(k), (lhs, show(e))


def test_opt_fanin_limit_with_area_pipeline(run, circ, tmp_path):
    src = circ(WIDE, "wide.circ")
    do_opt(run, src, "narrow.circ", "--pipeline", "area", "--fanin-limit", "2")
    assert_correct(run, src, "narrow.circ")
    decls, assigns = parse_circ((tmp_path / "narrow.circ").read_text())
    for lhs, e in assigns:
        for n in ops_in(e):
            if n[1] in ASSOC:
                assert len(n[2]) <= 2, (lhs, show(e))


def test_opt_fanin_none(run, circ, tmp_path):
    src = circ(WIDE, "wide.circ")
    do_opt(run, src, "out.circ", "--fanin-limit", "none")
    assert_correct(run, src, "out.circ")


# ================================================================= rename

def test_opt_rename_compact(run, circ, tmp_path):
    src = circ(ADDER, "adder.circ")
    do_opt(run, src, "out.circ", "--rename", "compact")
    assert_correct(run, src, "out.circ")
    decls, assigns = parse_circ((tmp_path / "out.circ").read_text())
    assert decls["input"] == ["a", "b", "cin"]
    assert sorted(decls["output"]) == ["cout", "sum"]
    wires = set(decls["wire"])
    order = [lhs for lhs, _ in assigns if lhs in wires]
    assert order == ["n%d" % i for i in range(len(order))]
    assert wires == set(order)
    for lhs, _ in assigns:
        assert lhs in wires or lhs in ("cout", "sum")


def test_opt_rename_compact_many_wires(run, circ, tmp_path):
    src = circ(WIDE, "wide.circ")
    do_opt(run, src, "out.circ", "--fanin-limit", "2", "--rename", "compact")
    assert_correct(run, src, "out.circ")
    decls, assigns = parse_circ((tmp_path / "out.circ").read_text())
    wires = set(decls["wire"])
    order = [lhs for lhs, _ in assigns if lhs in wires]
    assert order == ["n%d" % i for i in range(len(order))]
    assert wires == set(order)


def test_opt_rename_keep(run, circ, tmp_path):
    src = circ("input a b c\noutput y z\nwire shared\n"
               "shared = XOR(a, b)\ny = AND(shared, c)\nz = OR(shared, c)\n",
               "k.circ")
    do_opt(run, src, "out.circ", "--passes", "dce", "--rename", "keep")
    assert_correct(run, src, "out.circ")
    decls, _ = parse_circ((tmp_path / "out.circ").read_text())
    assert decls["wire"] == ["shared"]


# ========================================================= output formats

def test_opt_json_output_by_extension(run, circ, tmp_path):
    src = circ(ADDER, "adder.circ")
    do_opt(run, src, "out.json")
    data = json.loads((tmp_path / "out.json").read_text())
    assert data["format_version"] == 1
    assert "assignments" in data
    assert_correct(run, src, "out.json")


def test_opt_bench_output_by_extension(run, circ, tmp_path):
    src = circ(ADDER, "adder.circ")
    do_opt(run, src, "adder.bench")
    text = (tmp_path / "adder.bench").read_text()
    lines = [l for l in text.splitlines() if l.strip()]
    ins = [l for l in lines if l.startswith("INPUT(")]
    outs = [l for l in lines if l.startswith("OUTPUT(")]
    rest = [l for l in lines if not (l.startswith("INPUT(") or l.startswith("OUTPUT("))]
    assert ins == ["INPUT(a)", "INPUT(b)", "INPUT(cin)"]
    assert outs == ["OUTPUT(cout)", "OUTPUT(sum)"]
    assert lines[:5] == ins + outs
    for l in rest:
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*) = ([A-Z]+)\(([^ ()]*)\)$", l)
        assert m, l
    assert_correct(run, src, "adder.bench")


def test_opt_bench_dependency_order(run, circ, tmp_path):
    src = circ("input a b c\noutput y\nwire w1 w2\n"
               "y = OR(w2, c)\nw2 = AND(w1, b)\nw1 = XOR(a, c)\n", "o.circ")
    do_opt(run, src, "o.bench")
    text = (tmp_path / "o.bench").read_text()
    defined = {"a", "b", "c"}
    for l in text.splitlines():
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*) = [A-Z]+\(([^ ()]*)\)$", l)
        if not m:
            continue
        for arg in m.group(2).split(","):
            if arg and not re.match(r"^\d", arg):
                assert arg in defined, (arg, text)
        defined.add(m.group(1))
    assert_correct(run, src, "o.bench")


def test_opt_out_format_overrides_extension(run, circ, tmp_path):
    src = circ(ADDER, "adder.circ")
    do_opt(run, src, "out.txt", "--out-format", "json")
    data = json.loads((tmp_path / "out.txt").read_text())
    assert data["format_version"] == 1
    do_opt(run, src, "out2.txt", "--out-format", "circ")
    res = run("check", "out2.txt", "--format", "circ", "--json")
    ok_json(res, "check")
    do_opt(run, src, "out3.circ", "--out-format", "bench")
    assert "INPUT(a)" in (tmp_path / "out3.circ").read_text()
    res = run("check", "out3.circ", "--format", "bench", "--json")
    ok_json(res, "check")


def test_opt_unknown_output_extension(run, circ):
    src = circ(ADDER, "adder.circ")
    res = run("opt", src, "-o", "out.txt", "--json")
    assert_error(res, 1, "UnknownOutputFormatError")


def test_opt_bench_rejects_vectors(run, circ):
    src = circ(VECTOR, "vector.circ")
    res = run("opt", src, "-o", "vector.bench", "--json")
    obj = assert_error(res, 1, "UnsupportedFeatureError")
    assert obj["error"]["file"] is None
    assert obj["error"]["line"] is None
    assert obj["error"]["col"] is None


def test_opt_bench_rejects_vectors_out_format(run, circ):
    src = circ(VECTOR, "vector.circ")
    res = run("opt", src, "-o", "vector.out", "--out-format", "bench", "--json")
    assert_error(res, 1, "UnsupportedFeatureError")


# ================================================================== verify

def test_opt_verify_success(run, circ, tmp_path):
    src = circ(MESSY, "messy.circ")
    res = run("opt", src, "-o", "clean.circ", "--verify",
              "--max-input-bits", "16", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "clean.circ"}
    assert_correct(run, src, "clean.circ")


def test_opt_verify_randomized_success(run, circ, tmp_path):
    src = circ(VECTOR, "vec.circ")  # 9 input bits
    res = run("opt", src, "-o", "out.circ", "--verify", "--max-input-bits", "4",
              "--trials", "50", "--seed", "7", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "out.circ"}


def test_opt_verify_with_report(run, circ, tmp_path):
    src = circ(ADDER, "adder.circ")
    res = run("opt", src, "-o", "clean.circ", "--verify", "--max-input-bits",
              "16", "--report", "r.json", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "clean.circ",
                          "report_path": "r.json"}


# ================================================================== report

def test_opt_report_structure(run, circ, tmp_path):
    src = circ(MESSY, "messy.circ")
    res = run("opt", src, "-o", "clean.circ", "--report", "report.json", "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "clean.circ",
                          "report_path": "report.json"}
    rep = json.loads((tmp_path / "report.json").read_text())
    fields = ["inputs_count", "outputs_count", "wires_count",
              "assignments_count", "edges_count", "depth", "op_histogram"]
    for key in ("input_stats", "output_stats"):
        for f in fields:
            assert f in rep[key], (key, f)
    si = stats(run, src)
    so = stats(run, "clean.circ")
    for f in fields:
        assert rep["input_stats"][f] == si[f], f
        assert rep["output_stats"][f] == so[f], f
    assert isinstance(rep["passes"], list) and rep["passes"]
    for p in rep["passes"]:
        assert isinstance(p["name"], str)
        assert isinstance(p["changed"], bool)
    assert any(p["changed"] for p in rep["passes"])


def test_opt_report_custom_passes_order(run, circ, tmp_path):
    src = circ(MESSY, "messy.circ")
    do_opt(run, src, "out.circ", "--passes", "normalize,dce",
           "--max-iters", "1", "--report", "r.json")
    rep = json.loads((tmp_path / "r.json").read_text())
    assert [p["name"] for p in rep["passes"]] == ["normalize", "dce"]
    assert rep["passes"][0]["changed"] is True


def test_opt_report_iteration_semantics(run, circ, tmp_path):
    src = circ(MESSY, "messy.circ")
    passes = ["normalize", "constfold", "algebra", "cse", "dce"]
    do_opt(run, src, "out.circ", "--passes", ",".join(passes),
           "--max-iters", "10", "--report", "r.json")
    rep = json.loads((tmp_path / "r.json").read_text())
    names = [p["name"] for p in rep["passes"]]
    n = len(passes)
    assert len(names) % n == 0
    iters = len(names) // n
    assert 1 <= iters <= 10
    assert names == passes * iters
    changed = [p["changed"] for p in rep["passes"]]
    # every iteration except the last must report a change
    for i in range(iters - 1):
        assert any(changed[i * n:(i + 1) * n]), i
    if iters < 10:
        assert not any(changed[(iters - 1) * n:])


def test_opt_report_max_iters_cap(run, circ, tmp_path):
    src = circ(MESSY, "messy.circ")
    do_opt(run, src, "out.circ", "--passes", "normalize,constfold,algebra",
           "--max-iters", "2", "--report", "r.json")
    rep = json.loads((tmp_path / "r.json").read_text())
    names = [p["name"] for p in rep["passes"]]
    assert len(names) in (3, 6)
    assert names == ["normalize", "constfold", "algebra"] * (len(names) // 3)
    assert_correct(run, src, "out.circ")


def test_opt_report_default_max_iters_six(run, circ, tmp_path):
    src = circ(MESSY, "messy.circ")
    do_opt(run, src, "out.circ", "--passes", "normalize", "--report", "r.json")
    rep = json.loads((tmp_path / "r.json").read_text())
    assert 1 <= len(rep["passes"]) <= 6
    assert all(p["name"] == "normalize" for p in rep["passes"])


# ============================================================ determinism

@pytest.mark.parametrize("ext,flags", [
    ("circ", []),
    ("json", ["--rename", "compact"]),
    ("bench", ["--fanin-limit", "2"]),
    ("circ", ["--pipeline", "depth"]),
])
def test_opt_deterministic(run, circ, tmp_path, ext, flags):
    src = circ(MESSY, "messy.circ")
    outs = []
    for i in range(2):
        out = "o%d.%s" % (i, ext)
        do_opt(run, src, out, *flags, "--report", "r%d.json" % i)
        outs.append((tmp_path / out).read_bytes())
    assert outs[0] == outs[1]
