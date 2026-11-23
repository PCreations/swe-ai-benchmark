"""Circuit optimizer: configurable rewrite passes over a hash-consed expression IR.

Node representation (immutable tuples, structural equality):
    ('C', width, value)                       literal
    ('R', width, name)                        full signal reference
    ('I', width, name, hi, lo, is_bit)        bit / slice reference
    ('K', width, items)                       concatenation
    ('O', width, op, args)                    operator call
"""
import heapq
import json

from .circ import Call, Concat, Const, Ident, Index
from .errors import UnsupportedFeatureError

PASSES = ("normalize", "constfold", "algebra", "cse", "dce", "fanin")
PIPELINES = {
    "default": ("normalize", "constfold", "algebra", "cse", "dce"),
    "clean": ("normalize", "constfold", "dce"),
    "area": ("normalize", "constfold", "algebra", "cse", "dce", "fanin"),
    "depth": ("normalize", "constfold", "algebra", "cse", "dce", "fanin"),
}
ASSOC = ("AND", "OR", "XOR")
ALL_RULES = frozenset(("normalize", "constfold", "algebra"))


def _mask(w):
    return (1 << w) - 1


# ---------------------------------------------------------------- conversion / formatting

def from_ast(expr):
    if isinstance(expr, Const):
        return ("C", expr.width, expr.value)
    if isinstance(expr, Ident):
        return ("R", expr.width, expr.name)
    if isinstance(expr, Index):
        return ("I", expr.width, expr.name, expr.hi, expr.lo, expr.is_bit)
    if isinstance(expr, Concat):
        return ("K", expr.width, tuple(from_ast(a) for a in expr.items))
    if isinstance(expr, Call):
        return ("O", expr.width, expr.op.upper(), tuple(from_ast(a) for a in expr.args))
    raise AssertionError(f"unknown expression {expr!r}")


_FMT_CACHE = {}


def fmt(n):
    r = _FMT_CACHE.get(n)
    if r is not None:
        return r
    k = n[0]
    if k == "C":
        r = str(n[2]) if n[1] == 1 else "0b" + format(n[2], f"0{n[1]}b")
    elif k == "R":
        r = n[2]
    elif k == "I":
        r = f"{n[2]}[{n[3]}]" if n[5] else f"{n[2]}[{n[3]}:{n[4]}]"
    elif k == "K":
        r = "{" + ", ".join(fmt(a) for a in n[2]) + "}"
    else:
        r = n[2] + "(" + ", ".join(fmt(a) for a in n[3]) + ")"
    _FMT_CACHE[n] = r
    return r


def refs(n, out):
    k = n[0]
    if k in ("R", "I"):
        out.add(n[2])
    elif k == "K":
        for a in n[2]:
            refs(a, out)
    elif k == "O":
        for a in n[3]:
            refs(a, out)
    return out


def size(n):
    if n[0] == "K":
        return 1 + sum(size(a) for a in n[2])
    if n[0] == "O":
        return 1 + sum(size(a) for a in n[3])
    return 1


def nontrivial(n):
    return n[0] in ("O", "K")


# ---------------------------------------------------------------- state

class State:
    def __init__(self, circ):
        self.inputs = list(circ.inputs)
        self.outputs = list(circ.outputs)
        self.ranges = dict(circ.ranges)
        self.assigns = {name: from_ast(a.expr) for name, a in circ.assigns.items()}
        self.wires = set(circ.wires)
        self._counter = 0

    def used_names(self):
        return set(self.ranges)

    def new_wire(self, node):
        used = self.used_names()
        while f"n{self._counter}" in used:
            self._counter += 1
        name = f"n{self._counter}"
        self._counter += 1
        w = node[1]
        self.ranges[name] = (w - 1, 0)
        self.wires.add(name)
        self.assigns[name] = node
        return name

    def ref(self, name):
        msb, lsb = self.ranges[name]
        return ("R", msb - lsb + 1, name)

    def snapshot(self):
        return dict(self.assigns)


# ---------------------------------------------------------------- local rewriting

def const(w, v):
    return ("C", w, v & _mask(w))


def is_c(n):
    return n[0] == "C"


def mk_not(x, R):
    return build("NOT", (x,), x[1], R)


def build(op, args, w, R, ranges=None):
    """Construct a (canonicalized according to rule set R) operator node."""
    norm = "normalize" in R
    cf = "constfold" in R
    alg = "algebra" in R
    if norm:
        if op == "NAND":
            return mk_not(build("AND", args, w, R, ranges), R)
        if op == "NOR":
            return mk_not(build("OR", args, w, R, ranges), R)
        if op == "XNOR":
            return mk_not(build("XOR", args, w, R, ranges), R)
        if op == "ITE":
            op = "MUX"
        if op == "BUF":
            return args[0]
        if op == "EQ" and args[0][1] == 1:
            return mk_not(build("XOR", args, 1, R, ranges), R)
        if op.startswith("REDUCE_"):
            a = args[0]
            if a[1] == 1:
                return a
            bits = _bits_of(a, ranges)
            if bits is not None:
                return build(op[7:], tuple(bits), 1, R, ranges)
    if op in ASSOC:
        flat = []
        for a in args:
            if a[0] == "O" and a[2] == op:
                flat.extend(a[3])
            else:
                flat.append(a)
        ones = _mask(w)
        if cf:
            consts = [a for a in flat if is_c(a)]
            rest = [a for a in flat if not is_c(a)]
            if consts:
                if op == "AND":
                    c = ones
                    for x in consts:
                        c &= x[2]
                    if c == 0:
                        return const(w, 0)
                    flat = rest + ([] if c == ones else [const(w, c)])
                elif op == "OR":
                    c = 0
                    for x in consts:
                        c |= x[2]
                    if c == ones:
                        return const(w, ones)
                    flat = rest + ([] if c == 0 else [const(w, c)])
                else:
                    c = 0
                    for x in consts:
                        c ^= x[2]
                    if c == ones and rest:
                        return mk_not(build("XOR", tuple(rest), w, R, ranges), R)
                    flat = rest + ([] if c == 0 else [const(w, c)])
        if alg:
            if op in ("AND", "OR"):
                seen, uniq = set(), []
                for a in flat:
                    if a not in seen:
                        seen.add(a)
                        uniq.append(a)
                flat = uniq
                # complement: x op NOT(x)
                for a in flat:
                    if a[0] == "O" and a[2] == "NOT" and a[3][0] in seen:
                        return const(w, 0 if op == "AND" else ones)
                # absorption
                inner = "OR" if op == "AND" else "AND"

                def argset(x):
                    if x[0] == "O" and x[2] == inner:
                        return frozenset(x[3])
                    return frozenset((x,))
                sets = [argset(a) for a in flat]
                keep = []
                for i, a in enumerate(flat):
                    absorbed = False
                    if a[0] == "O" and a[2] == inner:
                        for j, b in enumerate(flat):
                            if j != i and sets[j] <= sets[i] and (sets[j] != sets[i] or j < i):
                                absorbed = True
                                break
                    if not absorbed:
                        keep.append(a)
                flat = keep
            else:
                counts = {}
                for a in flat:
                    counts[a] = counts.get(a, 0) + 1
                flat = [a for a in dict.fromkeys(flat) if counts[a] % 2 == 1]
        if norm or alg or cf:
            flat = sorted(flat, key=fmt)
        if not flat:
            return const(w, ones if op == "AND" else 0)
        if len(flat) == 1 and (cf or alg or norm):
            return flat[0]
        return ("O", w, op, tuple(flat))
    if op == "NOT":
        x = args[0]
        if cf and is_c(x):
            return const(w, ~x[2])
        if alg and x[0] == "O" and x[2] == "NOT":
            return x[3][0]
        return ("O", w, "NOT", (x,))
    if op in ("MUX", "ITE"):
        s, a, b = args
        if cf and is_c(s):
            return a if s[2] else b
        if (cf or alg) and a == b:
            return a
        if alg:
            if s[0] == "O" and s[2] == "NOT":
                return build(op, (s[3][0], b, a), w, R, ranges)
            if w == 1 and is_c(a) and is_c(b):
                return s if a[2] == 1 else mk_not(s, R)
        return ("O", w, op, (s, a, b))
    if cf and all(is_c(a) for a in args):
        v = args[0][2]
        aw = args[0][1]
        if op == "BUF":
            return const(w, v)
        if op == "EQ":
            return const(1, int(args[0][2] == args[1][2]))
        if op == "REDUCE_AND":
            return const(1, int(v == _mask(aw)))
        if op == "REDUCE_OR":
            return const(1, int(v != 0))
        if op == "REDUCE_XOR":
            return const(1, bin(v).count("1") & 1)
        if op in ("NAND", "NOR", "XNOR"):
            base = build(op[1:] if op != "XNOR" else "XOR", args, w, R, ranges)
            return const(w, ~base[2])
    if op == "BUF" and alg:
        return args[0]
    return ("O", w, op, tuple(args))


def _bits_of(a, ranges):
    if ranges is None:
        return None
    if a[0] == "R":
        msb, lsb = ranges[a[2]]
        return [("I", 1, a[2], i, i, True) for i in range(msb, lsb - 1, -1)]
    if a[0] == "I":
        return [("I", 1, a[2], i, i, True) for i in range(a[3], a[4] - 1, -1)]
    return None


def rewrite(n, R, ranges, subst=None, memo=None):
    if memo is not None and n in memo:
        return memo[n]
    k = n[0]
    if k in ("R", "I"):
        r = subst(n) if subst else n
    elif k == "C":
        r = n
    elif k == "K":
        items = tuple(rewrite(a, R, ranges, subst, memo) for a in n[2])
        if "constfold" in R and all(is_c(a) for a in items):
            v = 0
            for a in items:
                v = (v << a[1]) | a[2]
            r = const(n[1], v)
        elif "normalize" in R and len(items) == 1:
            r = items[0]
        else:
            r = ("K", n[1], items)
    else:
        args = tuple(rewrite(a, R, ranges, subst, memo) for a in n[3])
        r = build(n[2], args, n[1], R, ranges)
    if memo is not None:
        memo[n] = r
    return r


def _local_pass(st, R, subst=None):
    memo = {}
    for name in list(st.assigns):
        st.assigns[name] = rewrite(st.assigns[name], R, st.ranges, subst, memo)


# ---------------------------------------------------------------- passes

def _lower(st, n):
    """Rewrite vector EQ / REDUCE_* over computed operands so that their
    operand is a plain signal (introducing wires); normalize then expands them."""
    k = n[0]
    if k == "K":
        return ("K", n[1], tuple(_lower(st, a) for a in n[2]))
    if k != "O":
        return n
    args = tuple(_lower(st, a) for a in n[3])
    op = n[2]
    if op == "EQ" and args[0][1] > 1:
        diff = ("O", args[0][1], "NOT", (("O", args[0][1], "XOR", args),))
        return ("O", 1, "REDUCE_AND", (st.ref(st.new_wire(diff)),))
    if op.startswith("REDUCE_") and args[0][1] > 1 and args[0][0] not in ("R", "I"):
        return ("O", 1, op, (st.ref(st.new_wire(args[0])),))
    return ("O", n[1], op, args)


def p_normalize(st, limit):
    for name in list(st.assigns):
        st.assigns[name] = _lower(st, st.assigns[name])
    _local_pass(st, frozenset(("normalize",)))


def p_constfold(st, limit):
    # propagate constants and aliases through assigned signals
    table = {}
    for name, rhs in st.assigns.items():
        if rhs[0] == "C" or (rhs[0] == "R" and rhs[2] != name):
            table[name] = rhs

    def resolve(name, depth=0):
        rhs = table[name]
        while rhs[0] == "R" and rhs[2] in table and depth < 1000:
            rhs = table[rhs[2]]
            depth += 1
        return rhs

    def subst(n):
        name = n[2]
        if name not in table:
            return n
        tgt = resolve(name)
        msb, lsb = st.ranges[name]
        if n[0] == "R":
            return tgt
        hi, lo = n[3], n[4]
        if tgt[0] == "C":
            return const(hi - lo + 1, tgt[2] >> (lo - lsb))
        if tgt[0] == "R":
            tl = st.ranges[tgt[2]][1]
            return ("I", n[1], tgt[2], hi - lsb + tl, lo - lsb + tl, n[5])
        return n

    _local_pass(st, frozenset(("normalize", "constfold")), subst)


def p_algebra(st, limit):
    R = frozenset(("normalize", "algebra"))
    _local_pass(st, R)
    if _absorb_through_wires(st):
        _local_pass(st, R)


def _absorb_through_wires(st):
    """Apply absorption (x | (x & y) = x, x & (x | y) = x) where operands are
    references to signals whose definitions are the inner operator."""
    assigns = st.assigns

    def deref(n):
        seen = set()
        while n[0] == "R" and n[2] in assigns and n[2] not in seen:
            tgt = assigns[n[2]]
            if tgt[1] != n[1]:
                break
            seen.add(n[2])
            n = tgt
        return n

    def ekeys(z):
        return {z, deref(z)}

    def absorb(n):
        if n[0] == "K":
            return ("K", n[1], tuple(absorb(a) for a in n[2]))
        if n[0] != "O":
            return n
        args = tuple(absorb(a) for a in n[3])
        op = n[2]
        if op not in ("AND", "OR") or len(args) < 2:
            return ("O", n[1], op, args)
        inner = "OR" if op == "AND" else "AND"
        dr = [deref(a) for a in args]
        isin = [d[0] == "O" and d[2] == inner for d in dr]
        cover = [set().union(*(ekeys(z) for z in d[3])) if f else None
                 for d, f in zip(dr, isin)]
        items = [[ekeys(z) for z in d[3]] if f else [ekeys(a)]
                 for a, d, f in zip(args, dr, isin)]
        keep = []
        for i, a in enumerate(args):
            absorbed = False
            if isin[i]:
                for j in range(len(args)):
                    if j == i:
                        continue
                    if all(e & cover[i] for e in items[j]):
                        # j's literal set is within i's: i is absorbed
                        if isin[j] and all(e & cover[j] for e in items[i]) and j > i:
                            continue  # equivalent; keep the earlier one
                        absorbed = True
                        break
            if not absorbed:
                keep.append(a)
        if len(keep) == 1:
            return keep[0]
        return ("O", n[1], op, tuple(keep))

    changed = False
    for name in list(assigns):
        new = absorb(assigns[name])
        if new != assigns[name]:
            assigns[name] = new
            changed = True
    return changed


def _resort(st):
    _local_pass(st, frozenset(("normalize",)))


def p_cse(st, limit):
    # 1. identical top-level expressions
    seen = {}
    for name, rhs in list(st.assigns.items()):
        if not nontrivial(rhs):
            continue
        if rhs in seen:
            st.assigns[name] = st.ref(seen[rhs])
        else:
            seen[rhs] = name
    # 2. repeated subexpressions
    for _ in range(10000):
        counts = {}

        def count(n):
            if not nontrivial(n):
                return
            counts[n] = counts.get(n, 0) + 1
            for a in (n[2] if n[0] == "K" else n[3]):
                count(a)
        for rhs in st.assigns.values():
            count(rhs)
        dup = [n for n, c in counts.items() if c >= 2]
        if not dup:
            break
        target = max(dup, key=lambda n: (size(n), fmt(n)))
        owner = None
        for name, rhs in st.assigns.items():
            if rhs == target:
                owner = name
                break
        if owner is None:
            owner = st.new_wire(target)
        ref = st.ref(owner)

        def repl(n):
            if n == target:
                return ref
            if n[0] == "K":
                return ("K", n[1], tuple(repl(a) for a in n[2]))
            if n[0] == "O":
                return ("O", n[1], n[2], tuple(repl(a) for a in n[3]))
            return n
        for name in list(st.assigns):
            if name == owner:
                continue
            st.assigns[name] = repl(st.assigns[name])
    _resort(st)


def p_dce(st, limit):
    live, stack = set(), list(st.outputs)
    while stack:
        n = stack.pop()
        if n in live:
            continue
        live.add(n)
        if n in st.assigns:
            stack.extend(refs(st.assigns[n], set()))
    for name in list(st.assigns):
        if name not in live:
            del st.assigns[name]
            st.wires.discard(name)
            del st.ranges[name]


def p_fanin(st, limit):
    if limit is None:
        return
    made = {}
    for name, rhs in st.assigns.items():
        if nontrivial(rhs) and rhs not in made:
            made[rhs] = name

    def split(n):
        if n[0] == "K":
            return ("K", n[1], tuple(split(a) for a in n[2]))
        if n[0] != "O":
            return n
        args = tuple(split(a) for a in n[3])
        op, w = n[2], n[1]
        if op in ASSOC:
            args = list(args)
            while len(args) > limit:
                nxt = []
                for i in range(0, len(args), limit):
                    group = args[i:i + limit]
                    if len(group) == 1:
                        nxt.append(group[0])
                        continue
                    node = ("O", w, op, tuple(sorted(group, key=fmt)))
                    wn = made.get(node)
                    if wn is None:
                        wn = st.new_wire(node)
                        made[node] = wn
                    nxt.append(st.ref(wn))
                args = nxt
            args = tuple(sorted(args, key=fmt))
        return ("O", w, op, args)

    for name in list(st.assigns):
        st.assigns[name] = split(st.assigns[name])


PASS_FUNCS = {
    "normalize": p_normalize, "constfold": p_constfold, "algebra": p_algebra,
    "cse": p_cse, "dce": p_dce, "fanin": p_fanin,
}


def run_pass(st, name, limit):
    before = st.snapshot()
    PASS_FUNCS[name](st, limit)
    return st.assigns != before


def optimize(circ, passes, max_iters, limit):
    st = State(circ)
    log = []
    for _ in range(max_iters):
        changed = False
        for p in passes:
            c = run_pass(st, p, limit)
            log.append({"name": p, "changed": c})
            changed = changed or c
        if not changed:
            break
    # mandatory cleanup so that all postconditions hold
    final = ["normalize", "constfold", "algebra", "cse", "dce"]
    if limit is not None:
        final.append("fanin")
    for _ in range(50):
        changed = False
        for p in final:
            changed = run_pass(st, p, limit) or changed
        if not changed:
            break
    return st, log


# ---------------------------------------------------------------- ordering / renaming

def ordered(st):
    names = list(st.assigns)
    pos = {n: i for i, n in enumerate(names)}
    dep = {n: {d for d in refs(st.assigns[n], set()) if d in st.assigns and d != n}
           for n in names}
    users = {n: [] for n in names}
    for n, ds in dep.items():
        for d in ds:
            users[d].append(n)
    pending = {n: len(ds) for n, ds in dep.items()}
    heap = [(pos[n], n) for n in names if pending[n] == 0]
    heapq.heapify(heap)
    out = []
    while heap:
        _, n = heapq.heappop(heap)
        out.append(n)
        for u in users[n]:
            pending[u] -= 1
            if pending[u] == 0:
                heapq.heappush(heap, (pos[u], u))
    return out


def _rename_node(n, mapping):
    k = n[0]
    if k == "R":
        return ("R", n[1], mapping.get(n[2], n[2]))
    if k == "I":
        return ("I", n[1], mapping.get(n[2], n[2])) + n[3:]
    if k == "K":
        return ("K", n[1], tuple(_rename_node(a, mapping) for a in n[2]))
    if k == "O":
        return ("O", n[1], n[2], tuple(_rename_node(a, mapping) for a in n[3]))
    return n


def finalize(st, rename):
    order = ordered(st)
    st.assigns = {n: st.assigns[n] for n in order}
    if rename == "compact":
        ports = set(st.inputs) | set(st.outputs)
        mapping, k = {}, 0
        for n in order:
            if n in st.wires:
                while f"n{k}" in ports:
                    k += 1
                mapping[n] = f"n{k}"
                k += 1
        st.assigns = {mapping.get(n, n): _rename_node(r, mapping)
                      for n, r in st.assigns.items()}
        st.ranges = {mapping.get(n, n): v for n, v in st.ranges.items()}
        st.wires = {mapping.get(n, n) for n in st.wires}
        _resort(st)
    return st


# ---------------------------------------------------------------- writers

def _decl(st, name):
    msb, lsb = st.ranges[name]
    return name if (msb, lsb) == (0, 0) else f"{name}[{msb}:{lsb}]"


def _wires(st):
    return [n for n in st.assigns if n in st.wires]


def write_circ(st):
    lines = ["input " + " ".join(_decl(st, n) for n in sorted(st.inputs)),
             "output " + " ".join(_decl(st, n) for n in sorted(st.outputs))]
    ws = _wires(st)
    if ws:
        lines.append("wire " + " ".join(_decl(st, n) for n in ws))
    lines.append("")
    lines.extend(f"{n} = {fmt(r)}" for n, r in st.assigns.items())
    return "\n".join(lines) + "\n"


def write_json(st):
    def sig(n):
        msb, lsb = st.ranges[n]
        return {"name": n, "msb": msb, "lsb": lsb}
    doc = {
        "format_version": 1,
        "inputs": [sig(n) for n in sorted(st.inputs)],
        "outputs": [sig(n) for n in sorted(st.outputs)],
        "wires": [sig(n) for n in _wires(st)],
        "assignments": [{"lhs": n, "rhs": fmt(r)} for n, r in st.assigns.items()],
    }
    return json.dumps(doc, indent=2) + "\n"


def write_bench(st):
    if any(st.ranges[n] != (0, 0) and st.ranges[n][0] != st.ranges[n][1]
           for n in list(st.inputs) + list(st.outputs) + _wires(st)):
        raise UnsupportedFeatureError("BENCH format requires scalar-only circuits")
    used = set(st.ranges)
    counter = [0]
    gates = []
    memo = {}

    def fresh():
        while f"n{counter[0]}" in used:
            counter[0] += 1
        name = f"n{counter[0]}"
        used.add(name)
        return name

    def gate(op, argnames, lhs=None):
        key = (op, tuple(argnames))
        if lhs is None:
            if key in memo:
                return memo[key]
            lhs = fresh()
            memo[key] = lhs
        gates.append(f"{lhs} = {op}({','.join(argnames)})")
        return lhs

    def const_sig(v):
        if not st.inputs:
            raise UnsupportedFeatureError("BENCH cannot express constants without inputs")
        i = sorted(st.inputs)[0]
        ni = gate("NOT", [i])
        return gate("AND" if v == 0 else "OR", [i, ni])

    def top(n, lhs=None):
        """Emit n; returns (op, argnames) for the top gate or a signal name."""
        k = n[0]
        if k in ("R", "I"):
            return n[2] if lhs is None else gate("BUF", [n[2]], lhs)
        if k == "C":
            s = const_sig(n[2])
            return s if lhs is None else gate("BUF", [s], lhs)
        if k == "K":
            return top(n[2][0], lhs)
        op, args = n[2], n[3]
        if op == "MUX":
            s, a, b = (top(x) for x in args)
            t1 = gate("AND", sorted([s, a]))
            ns = gate("NOT", [s])
            t2 = gate("AND", sorted([ns, b]))
            return gate("OR", sorted([t1, t2]), lhs)
        names = [top(x) for x in args]
        return gate(op, names, lhs)

    for name, rhs in st.assigns.items():
        top(rhs, name)
    lines = [f"INPUT({n})" for n in sorted(st.inputs)]
    lines += [f"OUTPUT({n})" for n in sorted(st.outputs)]
    lines += gates
    return "\n".join(lines) + "\n"
