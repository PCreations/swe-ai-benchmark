"""Fuzz test for `circopt.py opt`: random circuits, random flags, check
equivalence, determinism and the structural postconditions."""
import json
import os
import random
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import circopt  # noqa: E402

PY = sys.executable
CANON = {"NOT", "AND", "OR", "XOR", "MUX", "BUF"}


def gen(rng, scalar):
    ins = {}
    for i in range(rng.randint(1, 4)):
        w = 1 if scalar or rng.random() < 0.6 else rng.randint(2, 3)
        ins["i%d" % i] = w
    sigs = dict(ins)
    lines = []
    wires, outs = [], []
    n = rng.randint(1, 9)

    def leaf(w):
        cands = [s for s, sw in sigs.items() if sw == w]
        r = rng.random()
        if r < 0.15:
            v = rng.choice([0, (1 << w) - 1, rng.getrandbits(w)])
            return str(v) if w == 1 else "0b" + format(v, "0%db" % w)
        if w == 1 and not scalar and r < 0.35:
            vec = [s for s, sw in sigs.items() if sw > 1]
            if vec:
                s = rng.choice(vec)
                return "%s[%d]" % (s, rng.randrange(sigs[s]))
        if cands:
            return rng.choice(cands)
        if w == 1:
            return rng.choice(["0", "1"])
        return "0b" + format(rng.getrandbits(w), "0%db" % w)

    def expr(w, d):
        if d <= 0 or rng.random() < 0.25:
            return leaf(w)
        ops = ["NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR", "MUX", "ITE"]
        if w == 1 and not scalar:
            ops += ["REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "EQ"]
        if w > 1 and not scalar:
            ops += ["CAT"]
        op = rng.choice(ops)
        if op in ("NOT", "BUF"):
            return "%s(%s)" % (op, expr(w, d - 1))
        if op in ("MUX", "ITE"):
            return "%s(%s, %s, %s)" % (op, expr(1, d - 1), expr(w, d - 1), expr(w, d - 1))
        if op.startswith("REDUCE") or op == "EQ":
            ww = rng.randint(1, 3)
            k = 1 if op != "EQ" else 2
            return "%s(%s)" % (op, ", ".join(expr(ww, d - 1) for _ in range(k)))
        if op == "CAT":
            a = rng.randint(1, w - 1)
            return "{%s, %s}" % (expr(a, d - 1), expr(w - a, d - 1))
        k = rng.randint(2, 5)
        args = []
        for _ in range(k):
            if args and rng.random() < 0.3:
                args.append(rng.choice(args))
            else:
                args.append(expr(w, d - 1))
        return "%s(%s)" % (op, ", ".join(args))

    for j in range(n):
        w = 1 if scalar or rng.random() < 0.6 else rng.randint(2, 3)
        is_out = j == n - 1 or rng.random() < 0.4
        name = ("o%d" if is_out else "w%d") % j
        (outs if is_out else wires).append((name, w))
        lines.append("%s = %s" % (name, expr(w, rng.randint(0, 3))))
        sigs[name] = w

    def decl(lst):
        return " ".join(n if w == 1 else "%s[%d:0]" % (n, w - 1) for n, w in lst)
    head = ["input " + decl(list(ins.items())), "output " + decl(outs)]
    if wires:
        head.append("wire " + decl(wires))
    return "\n".join(head + [""] + lines) + "\n"


def flat_check(e, path):
    """Structural postconditions on an Expr from the output file."""
    if e.kind != "call":
        for a in e.args:
            flat_check(a, path)
        return
    op = e.op
    assert op in CANON, (path, op)
    m = (1 << e.width) - 1
    consts = [a.value for a in e.args if a.kind == "const"]
    strs = [circopt.format_expr(a) for a in e.args]
    if op in ("AND", "OR", "XOR"):
        assert all(not (a.kind == "call" and a.op == op) for a in e.args), (path, strs)
        assert strs == sorted(strs), (path, strs)
        assert len(set(strs)) == len(strs), (path, strs)
    if op == "NOT":
        assert e.args[0].kind != "const", path
    if op == "AND":
        assert 0 not in consts, path
    if op == "OR":
        assert m not in consts, path
    if op == "XOR":
        assert 0 not in consts, path
    if op == "MUX":
        assert e.args[0].kind != "const", path
        assert strs[1] != strs[2], path
    for a in e.args:
        flat_check(a, path)


def run(args):
    p = subprocess.run([PY, os.path.join(ROOT, "circopt.py")] + args + ["--json"],
                       capture_output=True, text=True)
    return p.returncode, p.stdout


def main():
    seed0 = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 200
    tmp = tempfile.mkdtemp()
    for s in range(seed0, seed0 + count):
        rng = random.Random(s)
        scalar = rng.random() < 0.4
        src = gen(rng, scalar)
        inp = os.path.join(tmp, "in%d.circ" % s)
        with open(inp, "w") as f:
            f.write(src)
        ext = rng.choice([".circ", ".json"] + ([".bench"] if scalar else []))
        outp = os.path.join(tmp, "out%d%s" % (s, ext))
        flags = []
        if rng.random() < 0.5:
            flags += ["--pipeline", rng.choice(["default", "clean", "area", "depth"])]
        if rng.random() < 0.2:
            flags += ["--passes", ",".join(rng.sample(
                ["normalize", "constfold", "algebra", "cse", "dce", "fanin"], 2))]
        fl = rng.choice(["none", "2", "3", "4", None])
        if fl:
            flags += ["--fanin-limit", fl]
        if rng.random() < 0.5:
            flags += ["--rename", "compact"]
        if rng.random() < 0.3:
            flags += ["--max-iters", str(rng.randint(0, 3))]
        args = ["opt", inp, "-o", outp, "--verify", "--max-input-bits", "16"] + flags
        rc, out = run(args)
        if rc != 0:
            print("FAIL seed", s, rc, out, args)
            print(src)
            return 1
        text1 = open(outp).read()
        rc, out = run(args)
        if open(outp).read() != text1:
            print("NONDETERMINISTIC seed", s)
            return 1
        c, _ = circopt.load_circuit(outp)
        for n in c.assign_order:
            flat_check(c.assigns[n], (s, n))
        # CSE: no two assignments with same non-trivial RHS
        rhs = [circopt.format_expr(c.assigns[n]) for n in c.assign_order
               if c.assigns[n].kind in ("call", "concat")]
        assert len(rhs) == len(set(rhs)), (s, rhs)
        # DCE
        keep = circopt.backward_cone(c, c.outputs)
        assert all(w in keep for w in c.wires), s
        if fl and fl != "none":
            for n in c.assign_order:
                for call in c.assigns[n].calls():
                    if call.op in ("AND", "OR", "XOR"):
                        assert len(call.args) <= int(fl), (s, n)
        if "compact" in flags:
            ws = [n for n in c.assign_order if n not in c.outputs]
            assert ws == ["n%d" % i for i in range(len(ws))], (s, ws)
    print("ok", count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
