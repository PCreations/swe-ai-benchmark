"""Part 8 acceptance tests: the `opt` command."""
import json
import re

import pytest

# ----------------------------------------------------------------------------
# Fixtures / circuits
# ----------------------------------------------------------------------------

ADDER = """input a b cin
output sum cout
wire t1 t2 t3
t1 = XOR(a, b)
sum = XOR(t1, cin)
t2 = AND(a, b)
t3 = AND(cin, t1)
cout = OR(t2, t3)
"""

ADDER_BENCH = """INPUT(a)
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

# A deliberately messy scalar circuit exercising many rewrites.
MESSY = """input a b c d e
output y z w v
wire t1 t2 t3 t4 t5 dead1 dead2 n1 n2
t1 = AND(b, a)
t2 = AND(a, b)
t3 = NAND(c, d)
t4 = ITE(e, t1, t2)
t5 = XNOR(a, NOR(b, c))
dead1 = OR(a, b, c)
dead2 = XOR(dead1, d)
n1 = AND(AND(d, c), AND(b, a))
n2 = OR(a, AND(a, b))
y = OR(t4, AND(t3, 0), OR(t2, 0))
z = XOR(t5, t5, n1, 0)
w = MUX(1, t1, t3)
v = AND(OR(n2, n2), MUX(c, t3, t3), NOT(0), e)
"""

VECTOR = """input a[3:0] b[3:0] s
output y[3:0] z[3:0]
wire t[3:0] u[3:0]
t = AND(a, 4'b1111)
u = OR(b, 4'b0000)
y = MUX(s, XOR(t, 4'b0000), NAND(u, a))
z = XNOR(a, b)
"""

WIDE = """input a b c d e f g h
output y z w
y = AND(a, b, c, d, e, f, g, h)
z = OR(h, g, f, e, d, c, b, a)
w = XOR(a, c, e, g, b, d, f, h)
"""

NARY_OPS = ("AND", "OR", "XOR")
NONCANON = ("ITE", "NAND", "NOR", "XNOR")


def sig(n, msb=0, lsb=0):
    return {"name": n, "msb": msb, "lsb": lsb}


def ok(r, command="opt", code=0):
    assert r.code == code, (r.out, r.err)
    data = r.json()
    assert data["ok"] is True
    assert data["command"] == command
    return data


def err(r, code, etype, command="opt"):
    assert r.code == code, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["command"] == command
    assert data["exit_code"] == code
    assert data["error"]["type"] == etype
    return data


def read(tmp_path, name):
    return (tmp_path / name).read_text()


def opt(run, src_name, out_name, *extra):
    r = run("opt", src_name, "-o", out_name, *extra, "--json")
    data = ok(r)
    assert data["out_path"] == out_name
    return data


def assert_check_ok(run, name):
    r = run("check", name, "--json")
    assert r.code == 0, (r.out, r.err)


def assert_equiv(run, a, b):
    r = run("equiv", a, b, "--max-input-bits", "16", "--json")
    data = ok(r, "equiv")
    assert data["equivalent"] is True
    assert data["method"] == "exhaustive"


# ----------------------------------------------------------------------------
# A tiny expression parser for structural postcondition checks.
# ----------------------------------------------------------------------------

TOKEN_RE = re.compile(
    r"\s*(\d+'[bBhHdD][0-9a-fA-F_]+|0[bB][01_]+|0[xX][0-9a-fA-F_]+|\d+"
    r"|[A-Za-z_][A-Za-z0-9_$.]*|[(),{}\[\]:])")


def tokenize(text):
    pos = 0
    toks = []
    text = text.strip()
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        assert m, f"cannot tokenize {text!r} at {pos}"
        toks.append(m.group(1))
        pos = m.end()
    return toks


def parse_expr(text):
    toks = tokenize(text)
    i = 0

    def peek():
        return toks[i] if i < len(toks) else None

    def take():
        nonlocal i
        t = toks[i]
        i += 1
        return t

    def primary():
        t = take()
        if t == "{":
            items = [primary()]
            while peek() == ",":
                take()
                items.append(primary())
            assert take() == "}"
            return ("concat", items)
        if t[0].isdigit():
            return ("lit", t)
        if peek() == "(":
            take()
            args = [primary()]
            while peek() == ",":
                take()
                args.append(primary())
            assert take() == ")"
            return ("call", t.upper(), args)
        name = t
        if peek() == "[":
            take()
            idx = take()
            if peek() == ":":
                take()
                idx += ":" + take()
            assert take() == "]"
            name = f"{t}[{idx}]"
        return ("ref", name)

    e = primary()
    assert i == len(toks), f"trailing tokens in {text!r}"
    return e


def lit_bits(t):
    """Return the literal's bit string (MSB first)."""
    t = t.replace("_", "")
    if "'" in t:
        w, rest = t.split("'", 1)
        w = int(w)
        base, digits = rest[0].lower(), rest[1:]
        v = int(digits, {"b": 2, "h": 16, "d": 10}[base])
        return format(v, f"0{w}b")
    low = t.lower()
    if low.startswith("0b"):
        return low[2:]
    if low.startswith("0x"):
        return format(int(low[2:], 16), f"0{4 * len(low[2:])}b")
    return format(int(t), "b")


def is_zero(e):
    return e[0] == "lit" and set(lit_bits(e[1])) <= {"0"}


def is_ones(e):
    return e[0] == "lit" and set(lit_bits(e[1])) == {"1"}


def show(e):
    if e[0] in ("lit", "ref"):
        return e[1]
    if e[0] == "concat":
        return "{" + ",".join(show(x) for x in e[1]) + "}"
    return e[1] + "(" + ",".join(show(x) for x in e[2]) + ")"


def walk(e):
    yield e
    if e[0] == "call":
        for a in e[2]:
            yield from walk(a)
    elif e[0] == "concat":
        for a in e[1]:
            yield from walk(a)


def refs(e):
    out = set()
    for n in walk(e):
        if n[0] == "ref":
            out.add(n[1].split("[")[0])
    return out


def structural_violations(circuit, fanin_limit=None):
    """Return a list of postcondition violations for a JSON-format circuit."""
    v = []
    exprs = {a["lhs"]: parse_expr(a["rhs"]) for a in circuit["assignments"]}
    for lhs, root in exprs.items():
        for e in walk(root):
            if e[0] != "call":
                continue
            op, args = e[1], e[2]
            s = f"{lhs}: {show(e)}"
            if op in NONCANON:
                v.append(f"non-canonical op {s}")
            if all(a[0] == "lit" for a in args):
                v.append(f"unfolded constant {s}")
            if op in NARY_OPS:
                if any(a[0] == "call" and a[1] == op for a in args):
                    v.append(f"not flattened {s}")
                plain = [a[1] for a in args
                         if a[0] == "ref" and "[" not in a[1]]
                if plain != sorted(plain):
                    v.append(f"not sorted {s}")
                strs = [show(a) for a in args]
                if len(set(strs)) != len(strs):
                    v.append(f"duplicate args {s}")
                if fanin_limit is not None and len(args) > fanin_limit:
                    v.append(f"fanin exceeded {s}")
            if op == "AND" and any(is_zero(a) for a in args):
                v.append(f"AND with zero {s}")
            if op == "OR" and any(is_ones(a) for a in args):
                v.append(f"OR with ones {s}")
            if op == "XOR" and any(is_zero(a) for a in args):
                v.append(f"XOR with zero {s}")
            if op == "NOT" and args[0][0] == "lit":
                v.append(f"NOT of literal {s}")
            if op == "MUX":
                if args[0][0] == "lit":
                    v.append(f"MUX constant select {s}")
                if show(args[1]) == show(args[2]):
                    v.append(f"MUX identical alternatives {s}")
    # CSE: no two assignments compute the same non-trivial expression.
    seen = {}
    for lhs, root in exprs.items():
        if root[0] in ("call", "concat"):
            key = show(root)
            if key in seen:
                v.append(f"CSE: {lhs} and {seen[key]} both compute {key}")
            seen[key] = lhs
    # DCE: every wire must be reachable from an output.
    outputs = {o["name"] for o in circuit["outputs"]}
    wires = {w["name"] for w in circuit["wires"]}
    deps = {}
    for lhs, root in exprs.items():
        deps.setdefault(lhs.split("[")[0], set()).update(refs(root))
    live, stack = set(), list(outputs)
    while stack:
        n = stack.pop()
        if n in live:
            continue
        live.add(n)
        stack.extend(deps.get(n, ()))
    for w in sorted(wires - live):
        v.append(f"dead wire {w}")
    return v


def opt_json(run, circ, tmp_path, src, *extra, out="out.json"):
    name = circ(src, "src.circ")
    opt(run, name, out, *extra)
    assert_check_ok(run, out)
    assert_equiv(run, name, out)
    return name, json.loads(read(tmp_path, out))


# ----------------------------------------------------------------------------
# Basic behavior / envelopes
# ----------------------------------------------------------------------------

def test_opt_success_envelope_exact(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    r = run("opt", name, "-o", "clean.circ", "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json() == {"ok": True, "command": "opt", "out_path": "clean.circ"}
    assert (tmp_path / "clean.circ").exists()


def test_opt_text_mode_exit_zero(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    r = run("opt", name, "-o", "clean.circ")
    assert r.code == 0, (r.out, r.err)
    assert (tmp_path / "clean.circ").exists()


def test_opt_messy_output_checks_and_is_equivalent(run, circ):
    name = circ(MESSY, "messy.circ")
    opt(run, name, "clean.circ")
    assert_check_ok(run, "clean.circ")
    assert_equiv(run, name, "clean.circ")


def test_opt_preserves_interface(run, circ):
    name = circ(MESSY, "messy.circ")
    opt(run, name, "clean.circ")
    r_in = run("stats", name, "--json")
    r_out = run("stats", "clean.circ", "--json")
    assert r_in.json()["inputs_count"] == r_out.json()["inputs_count"]
    assert r_in.json()["outputs_count"] == r_out.json()["outputs_count"]


def test_opt_preserves_interface_json_declarations(run, circ, tmp_path):
    name = circ(VECTOR, "vec.circ")
    opt(run, name, "out.json")
    data = json.loads(read(tmp_path, "out.json"))
    assert data["inputs"] == [sig("a", 3, 0), sig("b", 3, 0), sig("s")]
    assert data["outputs"] == [sig("y", 3, 0), sig("z", 3, 0)]


def test_opt_vector_equivalent(run, circ):
    name = circ(VECTOR, "vec.circ")
    opt(run, name, "out.circ")
    assert_check_ok(run, "out.circ")
    assert_equiv(run, name, "out.circ")


def test_opt_bench_input(run, circ):
    name = circ(ADDER_BENCH, "adder.bench")
    opt(run, name, "out.circ")
    assert_check_ok(run, "out.circ")
    assert_equiv(run, name, "out.circ")


def test_opt_json_input(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    opt(run, name, "a.json")
    opt(run, "a.json", "b.circ")
    assert_equiv(run, name, "b.circ")


def test_opt_explicit_input_format(run, circ):
    name = circ(ADDER_BENCH, "adder.txt")
    opt(run, name, "out.circ", "--format", "bench")
    assert_equiv(run, "out.circ", circ(ADDER, "adder.circ"))


# ----------------------------------------------------------------------------
# Output format selection
# ----------------------------------------------------------------------------

def test_opt_infers_json_from_extension(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    opt(run, name, "out.json")
    data = json.loads(read(tmp_path, "out.json"))
    assert data["format_version"] == 1
    assert data["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert sorted(o["name"] for o in data["outputs"]) == ["cout", "sum"]


def test_opt_infers_circ_from_extension(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    opt(run, name, "out.circ")
    text = read(tmp_path, "out.circ")
    assert text.startswith("input ")
    r = run("check", "out.circ", "--format", "circ", "--json")
    assert r.code == 0, (r.out, r.err)


def test_opt_out_format_overrides_extension(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    opt(run, name, "out.txt", "--out-format", "json")
    assert json.loads(read(tmp_path, "out.txt"))["format_version"] == 1
    opt(run, name, "out2.json", "--out-format", "circ")
    assert read(tmp_path, "out2.json").startswith("input ")
    opt(run, name, "out3.circ", "--out-format", "bench")
    assert read(tmp_path, "out3.circ").startswith("INPUT(")


def test_opt_unknown_extension(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    err(run("opt", name, "-o", "out.txt", "--json"), 1,
        "UnknownOutputFormatError")


# ----------------------------------------------------------------------------
# BENCH export
# ----------------------------------------------------------------------------

def test_opt_bench_export_structure(run, circ, tmp_path):
    name = circ(ADDER, "adder.circ")
    opt(run, name, "adder.bench")
    lines = [l for l in read(tmp_path, "adder.bench").splitlines() if l.strip()]
    assert lines[:5] == ["INPUT(a)", "INPUT(b)", "INPUT(cin)",
                         "OUTPUT(cout)", "OUTPUT(sum)"]
    assigns = lines[5:]
    assert assigns
    defined = {"a", "b", "cin"}
    for l in assigns:
        m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*) = ([A-Z]+)\(([^ ()]*)\)", l)
        assert m, l
        lhs, op, args = m.groups()
        assert op in ("NOT", "AND", "OR", "XOR", "BUF", "MUX"), l
        for a in args.split(","):
            assert a in defined, f"{a} used before definition in {l}"
        defined.add(lhs)
    assert {"sum", "cout"} <= defined
    assert_check_ok(run, "adder.bench")
    assert_equiv(run, name, "adder.bench")


def test_opt_bench_export_from_noncanonical(run, circ, tmp_path):
    src = ("input a b c\noutput x y\n"
           "x = NAND(a, NOR(b, c))\ny = XNOR(a, ITE(c, a, b))\n")
    name = circ(src, "nc.circ")
    opt(run, name, "nc.bench")
    text = read(tmp_path, "nc.bench")
    for op in NONCANON:
        assert op + "(" not in text
    assert " " not in "".join(re.findall(r"\(.*?\)", text))
    assert_equiv(run, name, "nc.bench")


def test_opt_bench_export_vector_fails(run, circ, tmp_path):
    name = circ(VECTOR, "vector.circ")
    data = err(run("opt", name, "-o", "vector.bench", "--json"), 1,
               "UnsupportedFeatureError")
    assert data["error"]["file"] is None


def test_opt_bench_out_format_vector_fails(run, circ):
    name = circ(VECTOR, "vector.circ")
    err(run("opt", name, "-o", "v.circ", "--out-format", "bench", "--json"),
        1, "UnsupportedFeatureError")


# ----------------------------------------------------------------------------
# Postconditions
# ----------------------------------------------------------------------------

def test_postconditions_messy_default(run, circ, tmp_path):
    _, data = opt_json(run, circ, tmp_path, MESSY)
    assert structural_violations(data) == []


def test_postconditions_vector_default(run, circ, tmp_path):
    _, data = opt_json(run, circ, tmp_path, VECTOR)
    assert structural_violations(data) == []


@pytest.mark.parametrize("pipeline", ["default", "clean", "area", "depth"])
def test_pipelines_correct_and_canonical(run, circ, tmp_path, pipeline):
    _, data = opt_json(run, circ, tmp_path, MESSY, "--pipeline", pipeline)
    for a in data["assignments"]:
        for e in walk(parse_expr(a["rhs"])):
            if e[0] == "call":
                assert e[1] not in NONCANON, a
    assert data["inputs"] == [sig(n) for n in "abcde"]
    assert sorted(o["name"] for o in data["outputs"]) == ["v", "w", "y", "z"]


def test_noncanonical_ops_rewritten(run, circ, tmp_path):
    src = ("input a b c\noutput p q r s\n"
           "p = NAND(a, b)\nq = NOR(a, b, c)\nr = XNOR(b, c)\ns = ITE(a, b, c)\n")
    _, data = opt_json(run, circ, tmp_path, src)
    assert structural_violations(data) == []
    r = run("stats", "out.json", "--json")
    hist = r.json()["op_histogram"]
    assert hist["NAND"] == hist["NOR"] == hist["XNOR"] == 0
    assert "ITE" not in read(tmp_path, "out.json")


def test_flatten_and_sort(run, circ, tmp_path):
    src = ("input a b c d\noutput y z\n"
           "y = AND(d, AND(c, AND(b, a)))\n"
           "z = OR(OR(d, b), OR(c, a))\n")
    _, data = opt_json(run, circ, tmp_path, src)
    assert structural_violations(data) == []
    rhs = {a["lhs"]: a["rhs"] for a in data["assignments"]}
    assert rhs["y"] == "AND(a, b, c, d)"
    assert rhs["z"] == "OR(a, b, c, d)"


@pytest.mark.parametrize("expr,expected", [
    ("NOT(0)", "1"),
    ("NOT(1)", "0"),
    ("AND(a, 0)", "0"),
    ("OR(b, 1)", "1"),
    ("MUX(0, a, b)", None),
    ("MUX(1, a, b)", None),
    ("MUX(c, a, a)", "a"),
    ("AND(a, a)", "a"),
    ("OR(b, b, b)", "b"),
    ("XOR(a, 0)", "a"),
    ("XOR(a, a)", "0"),
])
def test_trivial_constants_folded(run, circ, tmp_path, expr, expected):
    src = f"input a b c\noutput y\ny = {expr}\n"
    _, data = opt_json(run, circ, tmp_path, src)
    assert structural_violations(data) == []
    if expected is not None:
        rhs = {a["lhs"]: a["rhs"] for a in data["assignments"]}
        assert rhs["y"] == expected


def test_xor_duplicates_cancel_pairwise(run, circ, tmp_path):
    src = "input a b c\noutput y\ny = XOR(a, b, a, c, b, b)\n"
    _, data = opt_json(run, circ, tmp_path, src)
    assert structural_violations(data) == []
    rhs = {a["lhs"]: a["rhs"] for a in data["assignments"]}
    assert rhs["y"] == "XOR(b, c)"


def test_vector_width_matching_constants(run, circ, tmp_path):
    src = ("input a[3:0] b[3:0]\noutput y[3:0] z[3:0] w[3:0]\n"
           "y = AND(a, 4'b0000)\nz = OR(b, 4'b1111)\nw = XOR(a, 0b0000)\n")
    _, data = opt_json(run, circ, tmp_path, src)
    assert structural_violations(data) == []
    rhs = {a["lhs"]: a["rhs"] for a in data["assignments"]}
    assert rhs["w"] == "a"


@pytest.mark.parametrize("expr", ["OR(a, AND(a, b))", "AND(a, OR(b, a))"])
def test_absorption(run, circ, tmp_path, expr):
    src = f"input a b\noutput y\ny = {expr}\n"
    _, data = opt_json(run, circ, tmp_path, src)
    assert structural_violations(data) == []
    rhs = {a["lhs"]: a["rhs"] for a in data["assignments"]}
    assert rhs["y"] == "a"


def test_cse_merges_identical_wires(run, circ, tmp_path):
    src = ("input a b c d\noutput y z\nwire t1 t2\n"
           "t1 = AND(a, b)\nt2 = AND(b, a)\n"
           "y = OR(t1, c)\nz = XOR(t2, d)\n")
    _, data = opt_json(run, circ, tmp_path, src)
    assert structural_violations(data) == []
    rhs = [a["rhs"] for a in data["assignments"]]
    assert sum(1 for r in rhs if re.search(r"AND\(a, b\)", r)) <= 1


def test_cse_identical_outputs(run, circ, tmp_path):
    src = "input a b\noutput y z\ny = AND(a, b)\nz = AND(b, a)\n"
    _, data = opt_json(run, circ, tmp_path, src)
    assert structural_violations(data) == []
    rhs = [a["rhs"] for a in data["assignments"]]
    assert rhs.count("AND(a, b)") == 1


def test_dce_removes_dead_wires(run, circ, tmp_path):
    src = ("input a b c\noutput y\nwire t1 dead1 dead2\n"
           "t1 = XOR(a, b)\ndead1 = AND(a, c)\ndead2 = OR(dead1, b)\n"
           "y = AND(t1, c)\n")
    _, data = opt_json(run, circ, tmp_path, src)
    names = {w["name"] for w in data["wires"]}
    lhs = {a["lhs"] for a in data["assignments"]}
    assert "dead1" not in names | lhs
    assert "dead2" not in names | lhs
    assert structural_violations(data) == []


def test_custom_passes_dce_keeps_live_wire(run, circ, tmp_path):
    src = ("input a b c\noutput y\nwire t1 dead1\n"
           "t1 = XOR(a, b)\ndead1 = AND(a, c)\ny = AND(t1, c)\n")
    _, data = opt_json(run, circ, tmp_path, src,
                       "--passes", "normalize,dce", "--rename", "keep")
    names = {w["name"] for w in data["wires"]}
    assert "dead1" not in names
    assert "t1" in names


@pytest.mark.parametrize("k", [2, 3, 4])
def test_fanin_limit(run, circ, tmp_path, k):
    _, data = opt_json(run, circ, tmp_path, WIDE, "--fanin-limit", str(k))
    assert structural_violations(data, fanin_limit=k) == []


def test_fanin_none_allows_wide(run, circ, tmp_path):
    _, data = opt_json(run, circ, tmp_path, WIDE, "--fanin-limit", "none")
    assert structural_violations(data) == []
    rhs = {a["lhs"]: a["rhs"] for a in data["assignments"]}
    assert rhs["y"] == "AND(a, b, c, d, e, f, g, h)"


def test_fanin_limit_vectors(run, circ, tmp_path):
    src = ("input a[1:0] b[1:0] c[1:0] d[1:0] e[1:0]\noutput y[1:0]\n"
           "y = OR(a, b, c, d, e)\n")
    _, data = opt_json(run, circ, tmp_path, src, "--fanin-limit", "2")
    assert structural_violations(data, fanin_limit=2) == []


def test_rename_compact(run, circ, tmp_path):
    _, data = opt_json(run, circ, tmp_path, MESSY, "--rename", "compact")
    wires = [w["name"] for w in data["wires"]]
    wire_set = set(wires)
    order = [a["lhs"] for a in data["assignments"] if a["lhs"] in wire_set]
    assert order == [f"n{i}" for i in range(len(order))]
    assert wire_set == set(order)
    assert [i["name"] for i in data["inputs"]] == list("abcde")
    assert sorted(o["name"] for o in data["outputs"]) == ["v", "w", "y", "z"]


def test_rename_compact_adder_keeps_io_names(run, circ, tmp_path):
    _, data = opt_json(run, circ, tmp_path, ADDER, "--rename", "compact")
    wires = {w["name"] for w in data["wires"]}
    assert all(re.fullmatch(r"n\d+", w) for w in wires)
    lhs = {a["lhs"] for a in data["assignments"]}
    assert {"sum", "cout"} <= lhs


def test_rename_keep_keeps_wire_names(run, circ, tmp_path):
    _, data = opt_json(run, circ, tmp_path, ADDER, "--rename", "keep")
    wires = {w["name"] for w in data["wires"]}
    # The adder is already optimal; its wires should survive by name.
    assert "t1" in wires


# ----------------------------------------------------------------------------
# Iteration and report
# ----------------------------------------------------------------------------

STAT_KEYS = {"inputs_count", "outputs_count", "wires_count",
             "assignments_count", "edges_count", "depth", "op_histogram"}


def stats_of(run, name):
    r = run("stats", name, "--json")
    assert r.code == 0, (r.out, r.err)
    d = r.json()
    del d["ok"], d["command"]
    return d


def test_report_envelope_and_stats(run, circ, tmp_path):
    name = circ(MESSY, "messy.circ")
    r = run("opt", name, "-o", "clean.circ", "--report", "report.json", "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json() == {"ok": True, "command": "opt", "out_path": "clean.circ",
                        "report_path": "report.json"}
    rep = json.loads(read(tmp_path, "report.json"))
    assert set(STAT_KEYS) <= set(rep["input_stats"])
    assert set(STAT_KEYS) <= set(rep["output_stats"])
    exp_in = stats_of(run, name)
    exp_out = stats_of(run, "clean.circ")
    for k in STAT_KEYS:
        assert rep["input_stats"][k] == exp_in[k], k
        assert rep["output_stats"][k] == exp_out[k], k


def test_report_passes_single_iteration(run, circ, tmp_path):
    name = circ(MESSY, "messy.circ")
    opt(run, name, "o.circ", "--passes", "normalize,dce", "--max-iters", "1",
        "--report", "rep.json")
    rep = json.loads(read(tmp_path, "rep.json"))
    assert [p["name"] for p in rep["passes"]] == ["normalize", "dce"]
    assert all(isinstance(p["changed"], bool) for p in rep["passes"])
    # MESSY has dead wires and non-canonical operators: both passes change it.
    assert [p["changed"] for p in rep["passes"]] == [True, True]


def test_report_passes_iterate_until_fixpoint(run, circ, tmp_path):
    name = circ(MESSY, "messy.circ")
    passes = ["normalize", "constfold", "algebra", "cse", "dce"]
    opt(run, name, "o.circ", "--passes", ",".join(passes),
        "--report", "rep.json")
    rep = json.loads(read(tmp_path, "rep.json"))
    seq = rep["passes"]
    n = len(passes)
    assert len(seq) % n == 0
    iters = len(seq) // n
    assert 1 <= iters <= 6
    for it in range(iters):
        chunk = seq[it * n:(it + 1) * n]
        assert [p["name"] for p in chunk] == passes
        if it < iters - 1:
            assert any(p["changed"] for p in chunk)
    assert any(p["changed"] for p in seq[:n])
    if iters < 6:
        assert not any(p["changed"] for p in seq[-n:])


def test_report_already_optimal_stops_after_one_iteration(run, circ, tmp_path):
    name = circ("input a b\noutput y\ny = AND(a, b)\n", "and.circ")
    opt(run, name, "o.circ", "--passes", "normalize,constfold,algebra,cse,dce",
        "--report", "rep.json")
    rep = json.loads(read(tmp_path, "rep.json"))
    assert [p["name"] for p in rep["passes"]] == [
        "normalize", "constfold", "algebra", "cse", "dce"]
    assert [p["changed"] for p in rep["passes"]] == [False] * 5


def test_max_iters_caps_iterations(run, circ, tmp_path):
    name = circ(MESSY, "messy.circ")
    opt(run, name, "o.circ", "--max-iters", "2", "--passes", "normalize,algebra",
        "--report", "rep.json")
    rep = json.loads(read(tmp_path, "rep.json"))
    assert 2 <= len(rep["passes"]) <= 4
    assert len(rep["passes"]) % 2 == 0
    assert_equiv(run, name, "o.circ")


def test_report_default_pipeline_names_known(run, circ, tmp_path):
    name = circ(MESSY, "messy.circ")
    opt(run, name, "o.circ", "--report", "rep.json")
    rep = json.loads(read(tmp_path, "rep.json"))
    known = {"normalize", "constfold", "algebra", "cse", "dce", "fanin"}
    assert rep["passes"]
    assert {p["name"] for p in rep["passes"]} <= known


# ----------------------------------------------------------------------------
# Verify
# ----------------------------------------------------------------------------

def test_verify_success_envelope(run, circ):
    name = circ(MESSY, "messy.circ")
    r = run("opt", name, "-o", "clean.circ", "--verify",
            "--max-input-bits", "16", "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json() == {"ok": True, "command": "opt", "out_path": "clean.circ"}


def test_verify_randomized_success(run, circ):
    name = circ(WIDE, "wide.circ")
    r = run("opt", name, "-o", "w.circ", "--verify", "--max-input-bits", "4",
            "--trials", "50", "--seed", "7", "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json() == {"ok": True, "command": "opt", "out_path": "w.circ"}


def test_verify_with_report(run, circ):
    name = circ(ADDER, "adder.circ")
    r = run("opt", name, "-o", "a.circ", "--verify", "--max-input-bits", "16",
            "--report", "r.json", "--json")
    assert r.code == 0, (r.out, r.err)
    assert r.json() == {"ok": True, "command": "opt", "out_path": "a.circ",
                        "report_path": "r.json"}


def test_verify_requires_max_input_bits(run, circ):
    name = circ(ADDER, "adder.circ")
    r = run("opt", name, "-o", "a.circ", "--verify", "--json")
    assert r.code == 1, (r.out, r.err)
    data = r.json()
    assert data["ok"] is False
    assert data["exit_code"] == 1


# ----------------------------------------------------------------------------
# Determinism
# ----------------------------------------------------------------------------

@pytest.mark.parametrize("ext,src", [
    ("circ", MESSY), ("json", MESSY), ("bench", MESSY), ("circ", VECTOR)])
def test_deterministic_bytes(run, circ, tmp_path, ext, src):
    name = circ(src, "src.circ")
    opt(run, name, f"a.{ext}", "--report", "ra.json")
    opt(run, name, f"b.{ext}", "--report", "rb.json")
    assert (tmp_path / f"a.{ext}").read_bytes() == \
        (tmp_path / f"b.{ext}").read_bytes()
    assert (tmp_path / "ra.json").read_bytes() == \
        (tmp_path / "rb.json").read_bytes()


def test_deterministic_compact_fanin(run, circ, tmp_path):
    name = circ(WIDE, "wide.circ")
    args = ("--rename", "compact", "--fanin-limit", "2", "--pipeline", "area")
    opt(run, name, "a.circ", *args)
    opt(run, name, "b.circ", *args)
    assert read(tmp_path, "a.circ") == read(tmp_path, "b.circ")


# ----------------------------------------------------------------------------
# Errors
# ----------------------------------------------------------------------------

def test_opt_missing_file(run):
    err(run("opt", "nope.circ", "-o", "o.circ", "--json"), 1,
        "FileNotFoundError")


def test_opt_parse_error(run, circ):
    name = circ("input a\noutput y\ny = AND(a,\n", "bad.circ")
    err(run("opt", name, "-o", "o.circ", "--json"), 2, "CircParseError")


def test_opt_undefined_name(run, circ, tmp_path):
    name = circ("input a\noutput y\ny = AND(a, q)\n", "bad.circ")
    err(run("opt", name, "-o", "o.circ", "--json"), 3, "UndefinedNameError")


def test_opt_unknown_pass_is_usage_error(run, circ):
    name = circ(ADDER, "adder.circ")
    r = run("opt", name, "-o", "o.circ", "--passes", "normalize,bogus", "--json")
    assert r.code == 1, (r.out, r.err)
    assert r.json()["ok"] is False


def test_opt_unknown_pipeline_is_usage_error(run, circ):
    name = circ(ADDER, "adder.circ")
    r = run("opt", name, "-o", "o.circ", "--pipeline", "fast", "--json")
    assert r.code == 1, (r.out, r.err)
    assert r.json()["ok"] is False
