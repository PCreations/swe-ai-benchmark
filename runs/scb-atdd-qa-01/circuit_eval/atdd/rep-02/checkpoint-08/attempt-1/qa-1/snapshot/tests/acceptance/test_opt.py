"""Part 8 acceptance tests: the `opt` command."""
import json
import re

import pytest


def sig(n, msb=0, lsb=0):
    return {"name": n, "msb": msb, "lsb": lsb}


def assert_error(res, code, etype, command="opt"):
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


# ---------------------------------------------------------------- circuits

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
output y z w
wire t1 t2 t3 t4 dead
t1 = NAND(a, b)
t2 = NOR(c, AND(d, 1))
t3 = XNOR(t1, t2)
t4 = ITE(s, t3, t3)
dead = OR(a, b)
y = AND(AND(t4, a), OR(a, AND(a, b)), a)
z = XOR(XOR(c, d), c, MUX(0, a, b), NOT(NOT(0)))
w = OR(AND(b, a), AND(a, b), 0)
"""

WIDE = """input a b c d e f
output x y z
x = AND(a, b, c, d, e, f)
y = OR(f, e, d, c, b, a)
z = XOR(a, b, c, d, e, f)
"""

VECTOR = """input a[3:0] b[3:0] s
output y[3:0] z[3:0]
y = MUX(s, AND(a, 0b1111), NAND(a, b))
z = XOR(a, 0b0000)
"""

CANONICAL_OPS = {"NOT", "AND", "OR", "XOR", "MUX", "BUF"}


# ---------------------------------------------------------------- expression parser

_TOKEN = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_]*|[0-9][0-9A-Za-z_']*|[(),{}\[\]:])")


def _tokenize(s):
    pos, out = 0, []
    s = s.strip()
    while pos < len(s):
        m = _TOKEN.match(s, pos)
        assert m, f"cannot tokenize {s!r} at {pos}"
        out.append(m.group(1))
        pos = m.end()
    return out


def parse_expr(s):
    toks = _tokenize(s)
    i = 0

    def atom():
        nonlocal i
        t = toks[i]
        i += 1
        if t == "{":
            args = []
            while True:
                args.append(atom())
                t2 = toks[i]
                i += 1
                if t2 == "}":
                    break
                assert t2 == ","
            return ("op", "CONCAT", args)
        if t[0].isdigit():
            return ("lit", t)
        if i < len(toks) and toks[i] == "(":
            i += 1
            args = []
            if toks[i] != ")":
                while True:
                    args.append(atom())
                    t2 = toks[i]
                    i += 1
                    if t2 == ")":
                        break
                    assert t2 == ","
            else:
                i += 1
            return ("op", t.upper(), args)
        name = t
        if i < len(toks) and toks[i] == "[":
            j = toks.index("]", i)
            name = t + "[" + "".join(toks[i + 1:j]) + "]"
            i = j + 1
        return ("ref", name)

    node = atom()
    assert i == len(toks), f"trailing tokens in {s!r}"
    return node


def walk(node):
    yield node
    if node[0] == "op":
        for a in node[2]:
            yield from walk(a)


def key(node):
    if node[0] == "op":
        return node[1] + "(" + ",".join(key(a) for a in node[2]) + ")"
    return node[1]


def lit_bits(text):
    t = text.lower().replace("_", "")
    if "'" in t:
        t = t.split("'", 1)[1]
        base, digits = t[0], t[1:]
    elif t.startswith("0b"):
        base, digits = "b", t[2:]
    elif t.startswith("0x"):
        base, digits = "h", t[2:]
    else:
        base, digits = "d", t
    if base == "b":
        return digits
    if base in ("h", "x"):
        return "".join(format(int(c, 16), "04b") for c in digits)
    return bin(int(digits))[2:]


def is_zero_lit(n):
    return n[0] == "lit" and set(lit_bits(n[1])) <= {"0"}


def is_ones_lit(n):
    return n[0] == "lit" and set(lit_bits(n[1])) == {"1"}


def is_lit(n):
    return n[0] == "lit"


def all_nodes(doc):
    for a in doc["assignments"]:
        yield from walk(parse_expr(a["rhs"]))


def ops_used(doc):
    return {n[1] for n in all_nodes(doc) if n[0] == "op"}


def assert_postconditions(doc, fanin=None):
    rhs_keys = []
    for a in doc["assignments"]:
        root = parse_expr(a["rhs"])
        if root[0] == "op":
            rhs_keys.append(key(root))
        for n in walk(root):
            if n[0] != "op":
                continue
            op, args = n[1], n[2]
            assert op in CANONICAL_OPS or op == "CONCAT", (op, a)
            if op in ("AND", "OR", "XOR"):
                for x in args:
                    assert not (x[0] == "op" and x[1] == op), ("not flattened", a)
                ks = [key(x) for x in args]
                if op in ("AND", "OR"):
                    assert len(set(ks)) == len(ks), ("duplicate args", a)
                else:
                    assert all(ks.count(k) % 2 == 1 for k in ks), ("xor dup", a)
                    assert len(set(ks)) == len(ks), ("xor dup", a)
                if op == "AND":
                    assert not any(is_zero_lit(x) for x in args), a
                if op == "OR":
                    assert not any(is_ones_lit(x) for x in args), a
                if op == "XOR":
                    assert not any(is_zero_lit(x) for x in args), a
                if fanin is not None:
                    assert len(args) <= fanin, ("fanin", a)
            if op == "NOT":
                assert not is_lit(args[0]), a
            if op == "MUX":
                assert not is_lit(args[0]), ("const select", a)
                assert key(args[1]) != key(args[2]), ("identical alts", a)
    assert len(rhs_keys) == len(set(rhs_keys)), ("CSE", rhs_keys)


# ---------------------------------------------------------------- helpers

def opt_json(run, tmp_path, src, *extra, name="in.circ", out="out.json"):
    res = run("opt", name, "-o", out, *extra, files={name: src})
    assert res.code == 0, (res.stdout, res.stderr)
    return json.loads((tmp_path / out).read_text())


def assert_equivalent(run, a, b, bits="16"):
    res = run("equiv", a, b, "--max-input-bits", bits, "--json")
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json()["equivalent"] is True


def assert_same_interface(run, a, b):
    ra = run("check", a, "--json")
    rb = run("check", b, "--json")
    assert ra.code == 0 and rb.code == 0, (ra.stdout, rb.stdout)
    da, db = ra.json(), rb.json()
    assert da["inputs"] == db["inputs"]
    assert da["outputs"] == db["outputs"]


# ================================================================ CLI basics

def test_opt_json_success_output(run, tmp_path):
    res = run("opt", "messy.circ", "-o", "clean.circ", "--json",
              files={"messy.circ": MESSY})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "clean.circ"}
    assert (tmp_path / "clean.circ").exists()


def test_opt_plain_success_exit_zero(run, tmp_path):
    res = run("opt", "messy.circ", "-o", "clean.circ", files={"messy.circ": MESSY})
    assert res.code == 0, (res.stdout, res.stderr)
    assert (tmp_path / "clean.circ").exists()


@pytest.mark.parametrize("src", [ADDER, MESSY, WIDE, VECTOR])
def test_opt_output_checks_same_interface_and_equivalent(run, tmp_path, src):
    res = run("opt", "in.circ", "-o", "out.circ", files={"in.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    assert_same_interface(run, "in.circ", "out.circ")
    assert_equivalent(run, "in.circ", "out.circ")


def test_opt_keeps_unused_inputs_and_outputs(run, tmp_path):
    src = "input c b a\noutput z y\ny = AND(b, a)\nz = OR(a, 1)\n"
    res = run("opt", "in.circ", "-o", "out.circ", files={"in.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    chk = run("check", "out.circ", "--json")
    assert chk.code == 0, chk.stdout
    data = chk.json()
    assert data["inputs"] == [sig("a"), sig("b"), sig("c")]
    assert data["outputs"] == [sig("y"), sig("z")]
    assert_equivalent(run, "in.circ", "out.circ")


def test_opt_vector_ranges_preserved(run, tmp_path):
    src = "input a[7:4] b[3:0]\noutput y[3:0]\ny = AND(a, b, 0b1111)\n"
    res = run("opt", "in.circ", "-o", "out.circ", files={"in.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    assert_same_interface(run, "in.circ", "out.circ")
    assert_equivalent(run, "in.circ", "out.circ")


def test_opt_json_input_format(run, tmp_path):
    run("cone", "adder.circ", "-o", "adder.json", "--outputs", "sum,cout",
        files={"adder.circ": ADDER})
    res = run("opt", "adder.json", "-o", "out.circ")
    assert res.code == 0, (res.stdout, res.stderr)
    assert_equivalent(run, "adder.circ", "out.circ")


def test_opt_format_override(run, tmp_path):
    res = run("opt", "adder.txt", "-o", "out.circ", "--format", "circ",
              files={"adder.txt": ADDER})
    assert res.code == 0, (res.stdout, res.stderr)
    (tmp_path / "adder.circ").write_text(ADDER)
    assert_equivalent(run, "adder.circ", "out.circ")


def test_opt_invalid_input_error(run):
    src = "input a\noutput y\ny = AND(a, nope)\n"
    res = run("opt", "c.circ", "-o", "out.circ", "--json", files={"c.circ": src})
    assert_error(res, 3, "UndefinedNameError")


def test_opt_missing_file(run):
    res = run("opt", "nope.circ", "-o", "out.circ", "--json")
    assert_error(res, 1, "FileNotFoundError")


def test_opt_missing_output_flag(run):
    res = run("opt", "adder.circ", "--json", files={"adder.circ": ADDER})
    assert res.code == 1, (res.stdout, res.stderr)
    data = res.json()
    assert data["ok"] is False and data["command"] == "opt"


# ================================================================ output formats

def test_opt_unknown_extension(run):
    res = run("opt", "adder.circ", "-o", "out.txt", "--json",
              files={"adder.circ": ADDER})
    assert_error(res, 1, "UnknownOutputFormatError")


def test_opt_out_format_overrides_extension(run, tmp_path):
    res = run("opt", "adder.circ", "-o", "out.txt", "--out-format", "json",
              files={"adder.circ": ADDER})
    assert res.code == 0, (res.stdout, res.stderr)
    doc = json.loads((tmp_path / "out.txt").read_text())
    assert doc["format_version"] == 1
    assert doc["inputs"] == [sig("a"), sig("b"), sig("cin")]


def test_opt_json_output_by_extension(run, tmp_path):
    doc = opt_json(run, tmp_path, ADDER)
    assert doc["format_version"] == 1
    assert doc["inputs"] == [sig("a"), sig("b"), sig("cin")]
    assert doc["outputs"] == [sig("cout"), sig("sum")]
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_bench_output_adder(run, tmp_path):
    res = run("opt", "adder.circ", "-o", "adder.bench", "--json",
              files={"adder.circ": ADDER})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "adder.bench"}
    lines = [l for l in (tmp_path / "adder.bench").read_text().splitlines() if l.strip()]
    assert lines[:5] == ["INPUT(a)", "INPUT(b)", "INPUT(cin)",
                         "OUTPUT(cout)", "OUTPUT(sum)"]
    defined = {"a", "b", "cin"}
    for line in lines[5:]:
        m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*) = ([A-Z]+)\(([A-Za-z0-9_,]*)\)", line)
        assert m, line
        lhs, _op, args = m.groups()
        for a in args.split(","):
            if not a[0].isdigit():
                assert a in defined, ("not in dependency order", line)
        defined.add(lhs)
    assert {"sum", "cout"} <= defined
    assert_equivalent(run, "adder.circ", "adder.bench")


def test_opt_bench_out_format_flag(run, tmp_path):
    res = run("opt", "adder.circ", "-o", "out.data", "--out-format", "bench",
              files={"adder.circ": ADDER})
    assert res.code == 0, (res.stdout, res.stderr)
    text = (tmp_path / "out.data").read_text()
    assert "INPUT(a)" in text and "OUTPUT(sum)" in text
    (tmp_path / "copy.bench").write_text(text)
    assert_equivalent(run, "adder.circ", "copy.bench")


def test_opt_bench_vector_output_rejected(run):
    res = run("opt", "vector.circ", "-o", "vector.bench", "--json",
              files={"vector.circ": VECTOR})
    assert_error(res, 1, "UnsupportedFeatureError")


def test_opt_bench_vector_rejected_via_out_format(run):
    res = run("opt", "vector.circ", "-o", "v.circ", "--out-format", "bench",
              "--json", files={"vector.circ": VECTOR})
    assert_error(res, 1, "UnsupportedFeatureError")


def test_opt_bench_from_noncanonical_scalar(run, tmp_path):
    res = run("opt", "messy.circ", "-o", "messy.bench", files={"messy.circ": MESSY})
    assert res.code == 0, (res.stdout, res.stderr)
    text = (tmp_path / "messy.bench").read_text()
    for bad in ("NAND", "NOR", "XNOR", "ITE"):
        assert bad + "(" not in text
    assert_equivalent(run, "messy.circ", "messy.bench")


# ================================================================ determinism

@pytest.mark.parametrize("ext", ["circ", "json", "bench"])
def test_opt_deterministic_bytes(run, tmp_path, ext):
    r1 = run("opt", "m.circ", "-o", f"o1.{ext}", files={"m.circ": MESSY})
    r2 = run("opt", "m.circ", "-o", f"o2.{ext}")
    assert r1.code == 0 and r2.code == 0, (r1.stdout, r2.stdout)
    assert (tmp_path / f"o1.{ext}").read_bytes() == (tmp_path / f"o2.{ext}").read_bytes()


def test_opt_argument_order_irrelevant(run, tmp_path):
    s1 = "input a b c\noutput y z\ny = AND(c, a, b)\nz = OR(b, XOR(c, a))\n"
    s2 = "input a b c\noutput y z\ny = AND(b, c, a)\nz = OR(XOR(a, c), b)\n"
    r1 = run("opt", "c1.circ", "-o", "o1.circ", files={"c1.circ": s1})
    r2 = run("opt", "c2.circ", "-o", "o2.circ", files={"c2.circ": s2})
    assert r1.code == 0 and r2.code == 0
    assert (tmp_path / "o1.circ").read_bytes() == (tmp_path / "o2.circ").read_bytes()


# ================================================================ postconditions

@pytest.mark.parametrize("pipeline", ["default", "clean", "area", "depth"])
@pytest.mark.parametrize("src", [MESSY, WIDE, VECTOR, ADDER])
def test_opt_pipelines_postconditions(run, tmp_path, pipeline, src):
    doc = opt_json(run, tmp_path, src, "--pipeline", pipeline)
    assert_postconditions(doc)
    assert_same_interface(run, "in.circ", "out.json")
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_invalid_pipeline(run):
    res = run("opt", "adder.circ", "-o", "o.circ", "--pipeline", "fast", "--json",
              files={"adder.circ": ADDER})
    assert res.code == 1, (res.stdout, res.stderr)
    assert res.json()["ok"] is False
    assert res.json()["command"] == "opt"


def test_opt_noncanonical_ops_removed(run, tmp_path):
    src = ("input a b c s\noutput p q r t\n"
           "p = NAND(a, b, c)\nq = NOR(a, b)\nr = XNOR(a, c)\nt = ITE(s, a, b)\n")
    doc = opt_json(run, tmp_path, src)
    assert ops_used(doc) <= CANONICAL_OPS
    assert_postconditions(doc)
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_flattening(run, tmp_path):
    src = ("input a b c d\noutput y z x\n"
           "y = AND(AND(d, c), AND(b, a))\nz = OR(a, OR(b, OR(c, d)))\n"
           "x = XOR(XOR(a, b), XOR(c, d))\n")
    doc = opt_json(run, tmp_path, src)
    assert_postconditions(doc)
    assert_equivalent(run, "in.circ", "out.json")


@pytest.mark.parametrize("expr,forbidden", [
    ("AND(a, 0)", "AND"),
    ("OR(a, 1)", "OR"),
    ("XOR(a, 0)", "XOR"),
    ("NOT(0)", "NOT"),
    ("NOT(1)", "NOT"),
    ("MUX(0, a, b)", "MUX"),
    ("MUX(1, a, b)", "MUX"),
    ("MUX(b, a, a)", "MUX"),
    ("OR(a, AND(a, b))", "AND"),
    ("AND(a, OR(a, b))", "OR"),
    ("XOR(a, b, a, b)", "XOR"),
    ("AND(a, a)", "AND"),
    ("OR(a, a)", "OR"),
])
def test_opt_trivial_operations_folded(run, tmp_path, expr, forbidden):
    src = f"input a b\noutput y\ny = {expr}\n"
    doc = opt_json(run, tmp_path, src)
    assert forbidden not in ops_used(doc), doc["assignments"]
    assert_postconditions(doc)
    assert_same_interface(run, "in.circ", "out.json")
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_vector_constant_folding(run, tmp_path):
    src = ("input a[3:0]\noutput y[3:0] z[3:0] w[3:0]\n"
           "y = AND(a, 0b0000)\nz = OR(a, 0b1111)\nw = XOR(a, 0b0000)\n")
    doc = opt_json(run, tmp_path, src)
    assert not ({"AND", "OR", "XOR"} & ops_used(doc)), doc["assignments"]
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_duplicate_args_removed(run, tmp_path):
    src = "input a b c\noutput y z x\ny = AND(a, b, a, c)\nz = OR(c, b, c)\nx = XOR(a, b, a, c)\n"
    doc = opt_json(run, tmp_path, src)
    assert_postconditions(doc)
    for n in all_nodes(doc):
        if n[0] == "op" and n[1] == "XOR":
            assert "a" not in [key(x) for x in n[2]]
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_cse_identical_outputs(run, tmp_path):
    src = "input a b\noutput y z\ny = AND(a, b)\nz = AND(b, a)\n"
    doc = opt_json(run, tmp_path, src)
    assert_postconditions(doc)
    ands = [n for n in all_nodes(doc) if n[0] == "op" and n[1] == "AND"]
    assert len(ands) == 1, doc["assignments"]
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_cse_shared_wires(run, tmp_path):
    src = ("input a b c d\noutput y z\nwire w1 w2\n"
           "w1 = XOR(a, b)\nw2 = XOR(b, a)\ny = AND(w1, c)\nz = OR(w2, d)\n")
    doc = opt_json(run, tmp_path, src)
    assert_postconditions(doc)
    xors = [n for n in all_nodes(doc)
            if n[0] == "op" and n[1] == "XOR" and sorted(key(x) for x in n[2]) == ["a", "b"]]
    assert len(xors) == 1, doc["assignments"]
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_dce_removes_dead_wires(run, tmp_path):
    src = ("input a b\noutput y\nwire dead1 dead2 live\n"
           "dead1 = OR(a, b)\ndead2 = NOT(dead1)\nlive = AND(a, b)\ny = NOT(live)\n")
    doc = opt_json(run, tmp_path, src)
    names = {w["name"] for w in doc["wires"]}
    lhs = {a["lhs"] for a in doc["assignments"]}
    assert "dead1" not in names | lhs
    assert "dead2" not in names | lhs
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_no_unreachable_wires_generic(run, tmp_path):
    doc = opt_json(run, tmp_path, MESSY)
    outputs = {o["name"] for o in doc["outputs"]}
    deps = {}
    for a in doc["assignments"]:
        base = a["lhs"].split("[")[0]
        refs = {n[1].split("[")[0] for n in walk(parse_expr(a["rhs"])) if n[0] == "ref"}
        deps.setdefault(base, set()).update(refs)
    reach, stack = set(), list(outputs)
    while stack:
        n = stack.pop()
        if n in reach:
            continue
        reach.add(n)
        stack.extend(deps.get(n, ()))
    for w in doc["wires"]:
        assert w["name"] in reach, w


# ================================================================ fanin

@pytest.mark.parametrize("k", [2, 3, 4])
def test_opt_fanin_limit(run, tmp_path, k):
    doc = opt_json(run, tmp_path, WIDE, "--fanin-limit", str(k))
    assert_postconditions(doc, fanin=k)
    assert_same_interface(run, "in.circ", "out.json")
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_fanin_none_allows_wide(run, tmp_path):
    doc = opt_json(run, tmp_path, WIDE, "--fanin-limit", "none")
    assert_postconditions(doc)
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_fanin_limit_with_area_pipeline(run, tmp_path):
    doc = opt_json(run, tmp_path, WIDE, "--pipeline", "area", "--fanin-limit", "2")
    assert_postconditions(doc, fanin=2)
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_invalid_fanin_limit(run):
    res = run("opt", "w.circ", "-o", "o.circ", "--fanin-limit", "7", "--json",
              files={"w.circ": WIDE})
    assert res.code == 1, (res.stdout, res.stderr)
    assert res.json()["ok"] is False
    assert res.json()["command"] == "opt"


# ================================================================ renaming

def test_opt_rename_compact(run, tmp_path):
    src = ("input a b c d\noutput y z\nwire shared other\n"
           "shared = XOR(a, b)\nother = AND(shared, c)\n"
           "y = OR(other, shared, d)\nz = AND(other, shared, NOT(d))\n")
    doc = opt_json(run, tmp_path, src, "--rename", "compact")
    wire_names = {w["name"] for w in doc["wires"]}
    assert wire_names, doc
    assert all(re.fullmatch(r"n[0-9]+", n) for n in wire_names), wire_names
    order = []
    for a in doc["assignments"]:
        base = a["lhs"].split("[")[0]
        if base in wire_names and base not in order:
            order.append(base)
    assert order == [f"n{i}" for i in range(len(order))]
    assert set(order) == wire_names
    assert {o["name"] for o in doc["outputs"]} == {"y", "z"}
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_rename_compact_fanin(run, tmp_path):
    doc = opt_json(run, tmp_path, WIDE, "--rename", "compact", "--fanin-limit", "2")
    wire_names = [w["name"] for w in doc["wires"]]
    assert all(re.fullmatch(r"n[0-9]+", n) for n in wire_names), wire_names
    order = [a["lhs"] for a in doc["assignments"] if a["lhs"] in wire_names]
    assert order == [f"n{i}" for i in range(len(order))]
    assert_postconditions(doc, fanin=2)
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_rename_keep(run, tmp_path):
    doc = opt_json(run, tmp_path, ADDER, "--rename", "keep")
    names = {w["name"] for w in doc["wires"]}
    assert names <= {"t1", "t2", "t3"}, names
    assert "t1" in names
    assert_equivalent(run, "in.circ", "out.json")


# ================================================================ passes and iteration

def test_opt_custom_passes(run, tmp_path):
    doc = opt_json(run, tmp_path, MESSY, "--passes", "normalize,dce")
    assert_same_interface(run, "in.circ", "out.json")
    assert_equivalent(run, "in.circ", "out.json")
    assert ops_used(doc) <= CANONICAL_OPS


def test_opt_all_passes_explicit(run, tmp_path):
    doc = opt_json(run, tmp_path, MESSY, "--passes",
                   "normalize,constfold,algebra,cse,dce,fanin", "--fanin-limit", "2")
    assert_postconditions(doc, fanin=2)
    assert_equivalent(run, "in.circ", "out.json")


def test_opt_max_iters_one(run, tmp_path):
    doc = opt_json(run, tmp_path, MESSY, "--max-iters", "1")
    assert_equivalent(run, "in.circ", "out.json")


# ================================================================ report

STAT_KEYS = {"inputs_count", "outputs_count", "wires_count", "assignments_count",
             "edges_count", "depth", "op_histogram"}


def _stats(run, path):
    res = run("stats", path, "--json")
    assert res.code == 0, res.stdout
    d = res.json()
    return {k: d[k] for k in STAT_KEYS}


def test_opt_report(run, tmp_path):
    res = run("opt", "messy.circ", "-o", "clean.circ", "--report", "report.json",
              "--json", files={"messy.circ": MESSY})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "clean.circ",
                          "report_path": "report.json"}
    rep = json.loads((tmp_path / "report.json").read_text())
    assert set(rep["input_stats"]) == STAT_KEYS
    assert set(rep["output_stats"]) == STAT_KEYS
    assert rep["input_stats"] == _stats(run, "messy.circ")
    assert rep["output_stats"] == _stats(run, "clean.circ")
    assert isinstance(rep["passes"], list) and rep["passes"]
    for p in rep["passes"]:
        assert set(p) >= {"name", "changed"}
        assert isinstance(p["name"], str)
        assert isinstance(p["changed"], bool)
    assert any(p["changed"] for p in rep["passes"])


def test_opt_report_iterates_until_no_change(run, tmp_path):
    src = ("input a b\noutput y\nwire dead live\n"
           "dead = OR(a, b)\nlive = AND(a, b)\ny = NOT(live)\n")
    res = run("opt", "c.circ", "-o", "o.circ", "--passes", "dce",
              "--report", "r.json", files={"c.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    rep = json.loads((tmp_path / "r.json").read_text())
    dce = [p["changed"] for p in rep["passes"] if p["name"] == "dce"]
    assert dce == [True, False]


def test_opt_report_max_iters_limits_invocations(run, tmp_path):
    src = ("input a b\noutput y\nwire dead live\n"
           "dead = OR(a, b)\nlive = AND(a, b)\ny = NOT(live)\n")
    res = run("opt", "c.circ", "-o", "o.circ", "--passes", "dce", "--max-iters", "1",
              "--report", "r.json", files={"c.circ": src})
    assert res.code == 0, (res.stdout, res.stderr)
    rep = json.loads((tmp_path / "r.json").read_text())
    dce = [p["changed"] for p in rep["passes"] if p["name"] == "dce"]
    assert dce == [True]


def test_opt_report_pass_order(run, tmp_path):
    res = run("opt", "m.circ", "-o", "o.circ", "--passes", "normalize,constfold,dce",
              "--report", "r.json", files={"m.circ": MESSY})
    assert res.code == 0, (res.stdout, res.stderr)
    rep = json.loads((tmp_path / "r.json").read_text())
    names = [p["name"] for p in rep["passes"]]
    assert names[:3] == ["normalize", "constfold", "dce"]
    n = len(names) - len(names) % 3
    assert names[:n] == ["normalize", "constfold", "dce"] * (n // 3)
    assert n // 3 <= 6


def test_opt_report_deterministic(run, tmp_path):
    r1 = run("opt", "m.circ", "-o", "o1.circ", "--report", "r1.json",
             files={"m.circ": MESSY})
    r2 = run("opt", "m.circ", "-o", "o2.circ", "--report", "r2.json")
    assert r1.code == 0 and r2.code == 0
    assert (json.loads((tmp_path / "r1.json").read_text())
            == json.loads((tmp_path / "r2.json").read_text()))


# ================================================================ verify

def test_opt_verify_success(run, tmp_path):
    res = run("opt", "messy.circ", "-o", "clean.circ", "--verify",
              "--max-input-bits", "16", "--json", files={"messy.circ": MESSY})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "clean.circ"}


def test_opt_verify_randomized_success(run, tmp_path):
    res = run("opt", "wide.circ", "-o", "o.circ", "--verify", "--max-input-bits", "2",
              "--trials", "50", "--seed", "3", "--json", files={"wide.circ": WIDE})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "o.circ"}


def test_opt_verify_with_report(run, tmp_path):
    res = run("opt", "messy.circ", "-o", "clean.circ", "--verify",
              "--max-input-bits", "16", "--report", "rep.json", "--json",
              files={"messy.circ": MESSY})
    assert res.code == 0, (res.stdout, res.stderr)
    assert res.json() == {"ok": True, "command": "opt", "out_path": "clean.circ",
                          "report_path": "rep.json"}


# ================================================================ QA round 1: absorption across wires

def _absorption_violations(doc):
    """Find OR(x, AND(x, ...)) / AND(x, OR(x, ...)) patterns, also when the
    inner operand is a reference to a wire (or output) defined elsewhere."""
    defs = {a["lhs"]: parse_expr(a["rhs"]) for a in doc["assignments"]}

    def resolve(n):
        seen = set()
        while n[0] == "ref" and n[1] in defs and n[1] not in seen:
            seen.add(n[1])
            n = defs[n[1]]
        return n

    bad = []
    for a in doc["assignments"]:
        for n in walk(parse_expr(a["rhs"])):
            if n[0] != "op" or n[1] not in ("AND", "OR"):
                continue
            inner = "OR" if n[1] == "AND" else "AND"

            def argset(x):
                r = resolve(x)
                if r[0] == "op" and r[1] == inner:
                    return {key(y) for y in r[2]} | {key(resolve(y)) for y in r[2]}
                return {key(x), key(r)}

            args = n[2]
            for i, x in enumerate(args):
                for j, y in enumerate(args):
                    if i == j:
                        continue
                    ry = resolve(y)
                    if not (ry[0] == "op" and ry[1] == inner):
                        continue
                    rx = resolve(x)
                    if rx[0] == "op" and rx[1] == inner:
                        if {key(z) for z in rx[2]} <= {key(z) for z in ry[2]}:
                            bad.append((a["lhs"], a["rhs"]))
                    elif argset(x) & argset(y):
                        bad.append((a["lhs"], a["rhs"]))
    return bad


ABSORB_OR_WIRE = """input a b
output y
wire t
t = AND(a, b)
y = OR(a, t)
"""

ABSORB_AND_WIRE = """input a b
output y
wire t
t = OR(a, b)
y = AND(a, t)
"""

ABSORB_OR_SHARED = """input a b c
output y z
wire t
t = AND(a, b)
y = OR(a, t)
z = AND(c, t)
"""

ABSORB_AND_SHARED = """input a b c
output y z
wire t
t = OR(a, b)
y = AND(t, a)
z = OR(c, t)
"""


@pytest.mark.parametrize("src", [ABSORB_OR_WIRE, ABSORB_OR_SHARED], ids=["single", "shared"])
def test_opt_absorption_or_through_wire(run, tmp_path, src):
    doc = opt_json(run, tmp_path, src)
    assert_postconditions(doc)
    assert not _absorption_violations(doc), doc["assignments"]
    res = run("opt", "in.circ", "-o", "out.circ")
    assert res.code == 0
    assert_equivalent(run, "in.circ", "out.circ")


@pytest.mark.parametrize("src", [ABSORB_AND_WIRE, ABSORB_AND_SHARED], ids=["single", "shared"])
def test_opt_absorption_and_through_wire(run, tmp_path, src):
    doc = opt_json(run, tmp_path, src)
    assert_postconditions(doc)
    assert not _absorption_violations(doc), doc["assignments"]
    res = run("opt", "in.circ", "-o", "out.circ")
    assert res.code == 0
    assert_equivalent(run, "in.circ", "out.circ")


def test_opt_absorption_or_through_wire_simplifies_to_input(run, tmp_path):
    doc = opt_json(run, tmp_path, ABSORB_OR_WIRE)
    ys = [a for a in doc["assignments"] if a["lhs"] == "y"]
    assert len(ys) == 1 and ys[0]["rhs"].replace(" ", "") == "a", doc["assignments"]


def test_opt_absorption_and_through_wire_simplifies_to_input(run, tmp_path):
    doc = opt_json(run, tmp_path, ABSORB_AND_WIRE)
    ys = [a for a in doc["assignments"] if a["lhs"] == "y"]
    assert len(ys) == 1 and ys[0]["rhs"].replace(" ", "") == "a", doc["assignments"]


@pytest.mark.parametrize("src,expected", [
    ("input a b\noutput y\ny = OR(a, AND(a, b))\n", "a"),
    ("input a b\noutput y\ny = AND(a, OR(a, b))\n", "a"),
    ("input a b c\noutput y\ny = OR(AND(a, b), AND(a, b, c))\n", "AND(a,b)"),
], ids=["or-inline", "and-inline", "or-subset"])
def test_opt_absorption_inline_regression(run, tmp_path, src, expected):
    doc = opt_json(run, tmp_path, src)
    ys = [a for a in doc["assignments"] if a["lhs"] == "y"]
    assert ys[0]["rhs"].replace(" ", "") == expected
    assert not _absorption_violations(doc)
