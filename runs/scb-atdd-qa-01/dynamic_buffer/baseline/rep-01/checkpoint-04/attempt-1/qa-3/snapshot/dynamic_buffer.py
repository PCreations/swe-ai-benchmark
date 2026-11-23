#!/usr/bin/env python3
"""Code generator: infer a row transformation from a sample and emit a
streaming ``DynamicPreprocessor`` module (Python or JavaScript)."""
import argparse
import hashlib
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
EXTS = ("csv", "tsv", "jsonl", "json")
OPS_STR = [["strip"], ["lower"], ["upper"], ["strip", "lower"], ["strip", "upper"]]
OPS_ALL = [[]] + OPS_STR
SPLIT_SEPS = [" ", ",", ";", "|", "-", "_", "/", ":", ".", "@", "\t", "#", "&", "+", "=", "~"]


def _read_text(name):
    with open(os.path.join(HERE, name), "r", encoding="utf-8") as f:
        return f.read()


RUNTIME_PY = _read_text("runtime_py.py")
RUNTIME_JS = _read_text("runtime_js.js")
RUNTIME_CPP = _read_text("runtime_cpp.cpp")
RUNTIME_RS = _read_text("runtime_rs.rs")

# Load the runtime helpers so inference uses exactly the generated semantics.
RT = {"__name__": "_dbuf_runtime"}
exec(
    compile(
        RUNTIME_PY.replace("__SPEC_REPR__", repr("{}")).replace("__HASH_REPR__", repr("")),
        "runtime_py",
        "exec",
    ),
    RT,
)
_num, _sv, _ops, _apply, _eval, _read_rows = (
    RT["_num"], RT["_sv"], RT["_ops"], RT["_apply"], RT["_eval"], RT["_read_rows"],
)


# ---------------------------------------------------------------- helpers
def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def out_eq(a, b):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if is_number(a) and is_number(b):
        return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))
    if type(a) != type(b):
        return False
    return a == b


def snap(v, digits=10):
    r = float("%.*g" % (digits, v))
    if r.is_integer() and abs(r) < 1e15:
        return int(r)
    return r


def clean_num(v):
    v = float(v)
    if v.is_integer() and abs(v) < 1e15:
        return int(v)
    return v


def load_sample(path, fmt):
    rows = list(_read_rows(path, fmt))
    cols = []
    seen = set()
    if fmt in ("csv", "tsv"):
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            first = f.readline()
        if fmt == "csv":
            import csv
            header = next(csv.reader([first.rstrip("\r\n")]), [])
        else:
            header = first.rstrip("\r\n").split("\t")
        for h in header:
            if h not in seen:
                seen.add(h)
                cols.append(h)
    for r in rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    return cols, rows


# -------------------------------------------------------------- alignment
def dp_align(n, m, score, late=False):
    """Monotonic assignment of m outputs to distinct inputs maximizing score.

    Ties are resolved by matching outputs to the earliest input rows."""
    NEG = -(10 ** 18)
    prev = [0] * (n + 1)  # j = 0
    choice = []  # choice[j][i] True if output j-1 matched input i-1
    for j in range(1, m + 1):
        cur = [NEG] * (n + 1)
        ch = [False] * (n + 1)
        for i in range(1, n + 1):
            skip = cur[i - 1]
            take = prev[i - 1] + score(i - 1, j - 1) if prev[i - 1] > NEG else NEG
            if take > skip or (late and take == skip and take > NEG):
                cur[i] = take
                ch[i] = True
            else:
                cur[i] = skip
        choice.append(ch)
        prev = cur
    res = [0] * m
    i = n
    for j in range(m, 0, -1):
        while not choice[j - 1][i]:
            i -= 1
        res[j - 1] = i - 1
        i -= 1
    return res


def greedy_align(X, Y, score, full):
    res = []
    i = 0
    n = len(X)
    for j in range(len(Y)):
        remaining = len(Y) - j
        best, best_i = -1, i
        k = i
        while k <= n - remaining:
            s = score(k, j)
            if s > best:
                best, best_i = s, k
            if s >= full:
                break
            k += 1
        res.append(best_i)
        i = best_i + 1
    return res


def align(X, Y, score, full, late=False):
    n, m = len(X), len(Y)
    if m >= n:
        return list(range(min(n, m)))
    if m == 0:
        return []
    if n * m > 4_000_000:
        return greedy_align(X, Y, score, full)
    return dp_align(n, m, score, late)


def loose_scorer(X, Y, in_cols, out_cols):
    feats = []
    for row in X:
        exact, norm, nums, strs = set(), set(), set(), []
        for c in in_cols:
            s = _sv(row.get(c))
            if s is None:
                continue
            exact.add(s)
            norm.add(s.strip().lower())
            n = _num(row.get(c))
            if n is not None:
                nums.add(n)
            if len(s) >= 3:
                strs.append(s)
        feats.append((exact, norm, nums, strs))
    ysv = []
    for row in Y:
        vals = []
        for c in out_cols:
            y = row.get(c)
            s = _sv(y)
            vals.append((s, None if s is None else s.strip().lower(), _num(y)))
        ysv.append(vals)

    def score(i, j):
        exact, norm, nums, strs = feats[i]
        tot = 0
        for s, ns, n in ysv[j]:
            if s is None:
                continue
            if s in exact:
                tot += 10
            elif ns in norm:
                tot += 8
            elif n is not None and n in nums:
                tot += 10
            elif len(s) >= 3 and any(s in x or x in s for x in strs):
                tot += 5
        return tot

    return score


def exact_scorer(X, Y, out_cols, transforms):
    applied = [[_apply(t, row) for t in transforms] for row in X]
    ys = [[row.get(c) for c in out_cols] for row in Y]

    def score(i, j):
        a = applied[i]
        y = ys[j]
        return sum(1 for k in range(len(y)) if out_eq(a[k], y[k]))

    return score


# ------------------------------------------------------ column inference
def decimals_of(s):
    s = s.strip()
    if "e" in s.lower():
        return None
    if "." in s:
        return len(s.split(".", 1)[1])
    return 0


def linear_candidates(src, pairs):
    pts = []
    for x, y in pairs:
        nx = _num(x.get(src))
        if nx is None:
            continue
        ny = _num(y)
        if ny is None:
            return []
        pts.append((nx, ny, y))
    if not pts:
        return []
    lo = min(range(len(pts)), key=lambda k: (pts[k][0], k))
    hi = max(range(len(pts)), key=lambda k: (pts[k][0], -k))
    x0, y0 = pts[lo][0], pts[lo][1]
    x1, y1 = pts[hi][0], pts[hi][1]
    if x1 != x0:
        a = (y1 - y0) / (x1 - x0)
        b = y0 - a * x0
    else:
        a, b = 1.0, y0 - x0
    params = []
    for cand in ((snap(a), snap(b)), (snap(a, 6), snap(b, 6)), (snap(a, 17), snap(b, 17))):
        if cand not in params:
            params.append(cand)
    ys = [p[2] for p in pts]
    if all(isinstance(y, str) for y in ys):
        modes = ["str_int", "str_repr"]
        decs = []
        for y in ys:
            d = decimals_of(y)
            if d is not None and d not in decs:
                decs.append(d)
        modes += ["str_fixed:%d" % d for d in sorted(decs)]
    elif all(is_number(y) for y in ys):
        modes = ["num_int"] if all(isinstance(y, int) for y in ys) else ["num_float"]
    else:
        return []
    out = []
    for a_, b_ in params:
        for mode in modes:
            out.append({"t": "linear", "src": src, "a": a_, "b": b_, "fmt": mode})
    return out


def _name_key(s):
    return "".join(ch for ch in s.lower() if ch.isalnum())


def source_order(c, in_cols):
    """Order candidate source columns by name similarity to output column c."""
    nc = _name_key(c)

    def rank(k):
        s = in_cols[k]
        ns = _name_key(s)
        if s == c:
            r = 0
        elif ns == nc and ns:
            r = 1
        elif ns and nc and (ns in nc or nc in ns):
            r = 2
        else:
            r = 3
        return (r, k)

    return [in_cols[k] for k in sorted(range(len(in_cols)), key=rank)]


def linear_complexity(t):
    def digits(v):
        return len(("%r" % v).replace("-", "").replace(".", "").rstrip("0")) if v else 0
    a, b = t["a"], t["b"]
    return ((a != 1) + (b != 0), digits(a) + digits(b))


def infer_column(c, pairs, in_cols):
    """Return the transformation spec for output column c."""
    full = len(pairs)
    sources = source_order(c, in_cols)
    if full == 0:
        return ({"t": "copy", "src": c} if c in in_cols else {"t": "const", "val": None}), 1.0
    ys = [y for _, y in pairs]
    best = [-1, None]

    def consider(t):
        s = 0
        for x, y in pairs:
            if out_eq(_apply(t, x), y):
                s += 1
        if s > best[0]:
            best[0], best[1] = s, t
        return s == full

    def gen():
        for src in sources:
            yield {"t": "copy", "src": src}
        all_same = all(out_eq(y, ys[0]) and type(y) == type(ys[0]) for y in ys)
        if all_same and full >= 2:
            yield {"t": "const", "val": ys[0]}
        str_out = all(y is None or isinstance(y, str) for y in ys)
        if str_out:
            for src in sources:
                for ops in OPS_STR:
                    yield {"t": "str", "src": src, "ops": ops}
        if any(_num(y) is not None for y in ys):
            lin = []
            for rank, src in enumerate(sources):
                for t in linear_candidates(src, pairs):
                    ok = all(out_eq(_apply(t, x), y) for x, y in pairs)
                    lin.append(((0 if ok else 1, linear_complexity(t), rank, len(lin)), t))
            lin.sort(key=lambda e: e[0])
            for _, t in lin:
                yield t
        if str_out:
            # prefix / suffix
            for src in sources:
                for ops in OPS_ALL:
                    for x, y in pairs:
                        v = x.get(src)
                        if v is None or y is None:
                            continue
                        s = _ops(_sv(v), ops)
                        if not s:
                            continue
                        p = y.find(s)
                        while p != -1:
                            yield {"t": "affix", "src": src, "ops": ops,
                                   "pre": y[:p], "suf": y[p + len(s):]}
                            p = y.find(s, p + 1)
                        break
            # split
            for src in sources:
                svals = [_sv(x.get(src)) for x, _ in pairs]
                seps = [sp for sp in SPLIT_SEPS if any(s is not None and sp in s for s in svals)]
                for sep in seps:
                    for ops in OPS_ALL:
                        for (x, y), s in zip(pairs, svals):
                            if s is None or y is None or sep not in s:
                                continue
                            parts = s.split(sep)
                            for k, part in enumerate(parts):
                                if _ops(part, ops) == y:
                                    yield {"t": "split", "src": src, "sep": sep, "idx": k, "ops": ops}
                                    yield {"t": "split", "src": src, "sep": sep,
                                           "idx": k - len(parts), "ops": ops}
                            break
            # combine two columns
            for a in in_cols:
                for b in in_cols:
                    if a == b:
                        continue
                    for ops in OPS_ALL:
                        for x, y in pairs:
                            va, vb = x.get(a), x.get(b)
                            if va is None or vb is None or y is None:
                                continue
                            sa, sb = _ops(_sv(va), ops), _ops(_sv(vb), ops)
                            if (len(y) >= len(sa) + len(sb) and y.startswith(sa)
                                    and y.endswith(sb)):
                                yield {"t": "combine", "srcs": [a, b], "ops": ops,
                                       "sep": y[len(sa):len(y) - len(sb)]}
                            break
        yield {"t": "const", "val": ys[0]}

    for t in gen():
        if consider(t):
            return t, 1.0
    return best[1], best[0] / float(full)


def infer_transforms(X, Y, mapping, in_cols, out_cols, exact=None):
    res = []
    for c in out_cols:
        pairs = [(X[i], Y[j].get(c)) for j, i in enumerate(mapping)]
        t, ok = infer_column(c, pairs, in_cols)
        res.append(t)
        if exact is not None:
            exact.append(ok)
    return res


# --------------------------------------------------------- filter inference
def nice_in(lo, hi):
    """A 'round' number t with lo < t <= hi (either bound may be None)."""
    if lo is None and hi is None:
        return 0
    if lo is None:
        return clean_num(hi)
    if hi is None:
        hi = lo + max(1.0, abs(lo))
    for e in range(15, -11, -1):
        for step in (5 * 10.0 ** e, 10.0 ** e):
            t = (math.floor(lo / step) + 1) * step
            t = float("%.12g" % t)
            if lo < t <= hi:
                return clean_num(t)
    return clean_num(hi)


def roundness(v):
    """Index of the coarsest step (nice_in order) dividing v; lower = rounder."""
    k = 0
    if v == 0:
        return k
    for e in range(15, -11, -1):
        for step in (5 * 10.0 ** e, 10.0 ** e):
            q = v / step
            if abs(q) >= 0.5 and abs(q - round(q)) < 1e-9 * max(1.0, abs(q)):
                return k
            k += 1
    return k


def mid_nice(lo, hi):
    """State-machine thresholds: when the sample leaves a wide gap (lo, hi]
    around a boundary, a round number near the middle of the gap is the
    least committal reading (an edge of the gap merely echoes the nearest
    sample value).  None when the gap is narrow or open."""
    if not LT_ROUND[0] or lo is None or hi is None:
        return None
    w = hi - lo
    if not w > MID_GAP[0]:
        return None
    a, b, m = lo + w / 4.0, hi - w / 4.0, (lo + hi) / 2.0
    for e in range(15, -11, -1):
        for step in (5 * 10.0 ** e, 10.0 ** e):
            k = math.floor(a / step) + 1
            best = None
            while k * step <= b + 1e-12 and k * step <= hi:
                t = float("%.12g" % (k * step))
                if a < t <= b and (best is None or abs(t - m) < abs(best - m)):
                    best = t
                k += 1
            if best is not None:
                return clean_num(best)
    return None


MID_GAP = [15]


def gt_atom(c, lo, hi):
    """'Keep above' atom.  The largest rejected value lo is normally taken as
    the constant of a strict '> lo' comparison; when the smallest accepted
    value hi is itself the roundest threshold of the gap (and rounder than
    lo), the boundary is '>= hi' instead (e.g. 45 rejected, 50 accepted)."""
    mid = mid_nice(lo, hi)
    if mid is not None:
        return {"op": "atom", "col": c, "cmp": ">=", "val": mid, "kind": "num"}
    if lo is not None:
        cand = nice_in(lo, hi)
        if hi is None or cand != clean_num(hi) or roundness(lo) <= roundness(cand):
            return {"op": "atom", "col": c, "cmp": ">", "val": clean_num(lo), "kind": "num"}
        return {"op": "atom", "col": c, "cmp": ">=", "val": cand, "kind": "num"}
    t = nice_in(-hi, None) if hi is not None else 0
    t = clean_num(-t + 0.0) if t != 0 else 0
    return {"op": "atom", "col": c, "cmp": ">=", "val": t, "kind": "num"}


NUM_EQ_COST = [1.5]
# state-machine band rules: a "keep below" boundary sits on the largest kept
# value when that value is strictly rounder than any threshold of the gap
# (e.g. 70 -> mid, 75 -> high reads as "mid <= 70", matching "high > 70")
LT_ROUND = [False]


def lt_val(lo, hi):
    """(cmp, constant) of a 'keep below' atom; lo = largest kept value,
    hi = smallest rejected value."""
    mid = mid_nice(lo, hi)
    if mid is not None:
        return "<", mid
    t = nice_in(lo, hi)
    if LT_ROUND[0] and lo is not None and hi is not None and roundness(lo) < roundness(t):
        return "<=", clean_num(lo)
    return "<", t


def build_atoms(X, in_cols, mult=None):
    atoms = []
    for c in in_cols:
        m = 1.0 if mult is None else mult.get(c, 1.0)
        vals = [r.get(c) for r in X]
        present = [v for v in vals if v is not None and v != ""]
        nums = [_num(v) for v in present]
        numeric = bool(present) and all(n is not None for n in nums)
        if numeric and len(nums) >= max(3, len(vals) - 1) and (
                all(a < b for a, b in zip(nums, nums[1:]))
                or all(a > b for a, b in zip(nums, nums[1:]))):
            # Row-index-like column (strictly monotonic): predicates on it
            # merely memorize row positions, so make them expensive.
            m *= 3.0
        if numeric:
            distinct = sorted(set(nums))
            for lo, hi in zip(distinct, distinct[1:]):
                lc, t = lt_val(lo, hi)
                atoms.append((gt_atom(c, lo, hi), 1.0 * m))
                atoms.append(({"op": "atom", "col": c, "cmp": lc, "val": t, "kind": "num"}, 1.0 * m))
            if len(distinct) <= 20:
                for v in distinct:
                    v = clean_num(v)
                    atoms.append(({"op": "atom", "col": c, "cmp": "==", "val": v, "kind": "num"}, NUM_EQ_COST[0] * m))
                    atoms.append(({"op": "atom", "col": c, "cmp": "!=", "val": v, "kind": "num"}, NUM_EQ_COST[0] * m))
            cats = [v for v in vals if v is None or v == ""]
        else:
            cats = vals
        distinct_c = []
        for v in cats:
            if not any(out_eq(v, d) and type(v) == type(d) for d in distinct_c):
                distinct_c.append(v)
        for v in distinct_c:
            freq = sum(1 for w in vals if RT["_same"](w, v))
            cost = (1.0 if freq >= 2 else 2.0) * m
            atoms.append(({"op": "atom", "col": c, "cmp": "==", "val": v, "kind": "eq"}, cost))
            atoms.append(({"op": "atom", "col": c, "cmp": "!=", "val": v, "kind": "eq"}, cost + 0.1))
    return atoms


def reopt_threshold(atom, X, must_true, must_false):
    """Pick a round threshold satisfying the row constraints."""
    c = atom["col"]
    tv = [_num(X[i].get(c)) for i in must_true]
    fv = [_num(X[i].get(c)) for i in must_false]
    tv = [v for v in tv if v is not None]
    fv = [v for v in fv if v is not None]
    gt = atom["cmp"] in (">=", ">")
    if gt:
        lo = max(fv) if fv else None
        hi = min(tv) if tv else None
    else:
        lo = max(tv) if tv else None
        hi = min(fv) if fv else None
    if lo is not None and hi is not None and not lo < hi:
        return atom
    if gt:
        return gt_atom(c, lo, hi)
    new = dict(atom)
    if new["cmp"] in ("<", "<="):
        new["cmp"], new["val"] = lt_val(lo, hi)
    else:
        new["val"] = nice_in(lo, hi)
    return new


def greedy_cover(cands, universe, covers):
    """cands: list of (item, cost); covers(item) -> set of universe indices."""
    remaining = set(universe)
    chosen = []
    cov = [covers(a) for a, _ in cands]
    while remaining:
        best = None
        for k, (a, cost) in enumerate(cands):
            g = len(cov[k] & remaining)
            if g == 0:
                continue
            key = (-g / cost, cost, k)
            if best is None or key < best[0]:
                best = (key, k)
        if best is None:
            return None
        k = best[1]
        chosen.append(k)
        remaining -= cov[k]
    # prune redundant
    for k in list(reversed(chosen)):
        others = [q for q in chosen if q != k]
        u = set()
        for q in others:
            u |= cov[q]
        if set(universe) <= u:
            chosen = others
    return [(cands[k][0], cands[k][1], cov[k]) for k in sorted(chosen)]


def infer_filter(X, in_cols, kept, mult=None, ret_cost=False):
    n = len(X)
    keep_idx = [i for i in range(n) if kept[i]]
    drop_idx = [i for i in range(n) if not kept[i]]
    if not drop_idx:
        return (None, 0) if ret_cost else None
    if not keep_idx:
        return ({"op": "false"}, 0) if ret_cost else {"op": "false"}
    atoms = build_atoms(X, in_cols, mult)
    truth = [[_eval(a, r) for r in X] for a, _ in atoms]
    keep_set, drop_set = set(keep_idx), set(drop_idx)

    solutions = []
    # AND of atoms true on all kept rows; each excludes some dropped rows.
    cands = [(k, atoms[k][1]) for k in range(len(atoms)) if all(truth[k][i] for i in keep_idx)]
    sol = greedy_cover(cands, drop_idx, lambda k: {i for i in drop_idx if not truth[k][i]})
    if sol is not None:
        args = []
        for k, _, cov in sol:
            a = atoms[k][0]
            if a["kind"] == "num" and a["cmp"] in (">=", ">", "<"):
                others = set()
                for k2, _, cov2 in sol:
                    if k2 != k:
                        others |= cov2
                a = reopt_threshold(a, X, keep_idx, sorted(drop_set - others))
            args.append(a)
        solutions.append((sum(c for _, c, _ in sol), 0, {"op": "and", "args": args}))
    # OR of atoms false on all dropped rows; each covers some kept rows.
    cands = [(k, atoms[k][1]) for k in range(len(atoms)) if not any(truth[k][i] for i in drop_idx)]
    sol = greedy_cover(cands, keep_idx, lambda k: {i for i in keep_idx if truth[k][i]})
    if sol is not None:
        args = []
        for k, _, cov in sol:
            a = atoms[k][0]
            if a["kind"] == "num" and a["cmp"] in (">=", ">", "<"):
                others = set()
                for k2, _, cov2 in sol:
                    if k2 != k:
                        others |= cov2
                a = reopt_threshold(a, X, sorted(keep_set - others), drop_idx)
            args.append(a)
        solutions.append((sum(c for _, c, _ in sol), 1, {"op": "or", "args": args}))

    if not solutions:
        # Two-level forms: DNF (OR of ANDs) and CNF (AND of ORs) over atom pairs.
        nk, nd = float(len(keep_idx)), float(len(drop_idx))
        kt = [sum(1 for i in keep_idx if truth[k][i]) for k in range(len(atoms))]
        dt = [sum(1 for i in drop_idx if truth[k][i]) for k in range(len(atoms))]
        order = sorted(range(len(atoms)), key=lambda k: (-(kt[k] / nk - dt[k] / nd), atoms[k][1], k))
        pos_atoms = order[:80]   # likely "keep" indicators
        neg_atoms = order[::-1][:80]
        neg_atoms = sorted(neg_atoms, key=lambda k: ((kt[k] / nk - dt[k] / nd), atoms[k][1], k))

        def two_level(cand_ids, conj):
            items = []
            for p_ in range(len(cand_ids)):
                for q_ in range(p_, len(cand_ids)):
                    a, b = cand_ids[p_], cand_ids[q_]
                    if conj:
                        tv = [truth[a][i] and truth[b][i] for i in range(n)]
                        if any(tv[i] for i in drop_idx) or not any(tv[i] for i in keep_idx):
                            continue
                    else:
                        tv = [truth[a][i] or truth[b][i] for i in range(n)]
                        if not all(tv[i] for i in keep_idx) or all(tv[i] for i in drop_idx):
                            continue
                    cost = atoms[a][1] if a == b else atoms[a][1] + atoms[b][1]
                    items.append(((a, b, tv), cost))
            return items

        def mk(a, b, op):
            if a == b:
                return atoms[a][0]
            return {"op": op, "args": [atoms[a][0], atoms[b][0]]}

        # DNF terms: conjunctions false on all dropped rows, using keep indicators
        # plus negated drop indicators (high kept coverage atoms).
        dnf_ids = sorted(set(pos_atoms) | set(sorted(range(len(atoms)), key=lambda k: (-kt[k] / nk + dt[k] / nd * 0.5, k))[:40]))
        terms = two_level(dnf_ids, True)
        sol = greedy_cover(terms, keep_idx, lambda t: {i for i in keep_idx if t[2][i]})
        if sol is not None:
            args = [mk(t[0], t[1], "and") for t, _, _ in sol]
            solutions.append((sum(c for _, c, _ in sol), 2, {"op": "or", "args": args}))
        cnf_ids = sorted(set(pos_atoms[:60]) | set(sorted(range(len(atoms)), key=lambda k: (-(nd - dt[k]) / nd + (nk - kt[k]) / nk * 0.5, k))[:40]))
        clauses = two_level(cnf_ids, False)
        sol = greedy_cover(clauses, drop_idx, lambda t: {i for i in drop_idx if not t[2][i]})
        if sol is not None:
            args = [mk(t[0], t[1], "or") for t, _, _ in sol]
            solutions.append((sum(c for _, c, _ in sol), 3, {"op": "and", "args": args}))
    if not solutions:
        return None
    solutions.sort(key=lambda s: (s[0], s[1]))
    pred = solutions[0][2]
    if pred["op"] in ("and", "or") and len(pred["args"]) == 1:
        pred = pred["args"][0]
    if ret_cost:
        return pred, solutions[0][0]
    return pred


# ------------------------------------------------ neighbor / stream features
NEIGHBOR_MULT = {"diff": 1.1, "eqprev": 1.2, "eqnext": 1.2, "prev": 1.5, "next": 1.5, "eq": 1.3,
                 "first": 0.95, "last": 0.95}


def ext_key(kind, col=None):
    if kind in ("first", "last"):
        return "@@" + kind
    if kind == "eq":
        return "@@eq:" + json.dumps(col, ensure_ascii=True)
    return "@@%s:%s" % (kind, col)


def eq_pairs(X, cols):
    res = []
    for ai, a in enumerate(cols):
        for b in cols[ai + 1:]:
            n_eq = sum(1 for r in X if r.get(a) is not None and RT["_same"](r.get(a), r.get(b)))
            if 0 < n_eq < len(X):
                res.append([a, b])
    return res


def set_ext_keys(keys):
    RT["EXT_KEYS"] = [RT["_parse_key"](k) for k in sorted(set(keys))]


def ext_rows(R, cols, ahead, with_prev):
    """Rows extended with neighbor-derived features (and their cost multipliers)."""
    keys = []
    mult = {}

    def add(kind, col=None):
        k = ext_key(kind, col)
        if k not in mult and k not in cols:
            keys.append(k)
            mult[k] = NEIGHBOR_MULT[kind]

    for c in cols:
        add("eqprev", c)
        if ahead:
            add("eqnext", c)
    for p in eq_pairs(R, cols):
        add("eq", p)
    add("first")
    if ahead:
        add("last")
    if with_prev:
        for c in cols:
            add("prev", c)
    if ahead:
        for c in cols:
            add("next", c)
    old = RT["EXT_KEYS"]
    RT["EXT_KEYS"] = [RT["_parse_key"](k) for k in keys]
    n = len(R)
    E = [RT["_ext"](R[k], R[k - 1] if k else None, R[k + 1] if k + 1 < n else None)
         for k in range(n)]
    RT["EXT_KEYS"] = old
    return E, list(cols) + keys, mult


def choose_filter(X, in_cols, kept):
    """Return (predicate, cost); cost is None when no exact predicate exists."""
    if all(kept):
        return None, 0
    own = infer_filter(X, in_cols, kept, ret_cost=True)
    E, cols, mult = ext_rows(X, in_cols, True, True)
    ext = infer_filter(E, cols, kept, mult, ret_cost=True)
    if own is None or own[0] is None:
        return (None, None) if ext is None or ext[0] is None else ext
    if ext is not None and ext[0] is not None and ext[1] < own[1]:
        return ext
    return own


# ----------------------------------------------------- stateful columns
def out_decimals(ys):
    decs = set()
    for y in ys:
        if isinstance(y, str):
            d = decimals_of(y)
        elif isinstance(y, float):
            r = repr(y)
            d = None if "e" in r else decimals_of(r)
        else:
            d = 0
        if d is not None and d <= 10:
            decs.add(d)
    return sorted(decs)


def agg_out(t, s):
    if s is None:
        return None
    v = s if (t["a"] == 1 and t["b"] == 0) else t["a"] * s + t["b"]
    if t["rnd"] is not None:
        v = round(v, t["rnd"])
    return RT["_fmt"](v, t["fmt"], True)


class Fitter(object):
    """Fits out = a * S + b (plus output formatting) against fixed sample outputs."""

    def __init__(self, ys):
        self.ys = ys
        self.yn = [_num(y) for y in ys]
        self.blank = [y is None or y == "" for y in ys]
        yv = [y for y, n in zip(ys, self.yn) if n is not None]
        self.decs = out_decimals(yv)
        if yv and all(isinstance(y, str) for y in yv):
            self.modes = ["str_int", "str_repr"] + ["str_fixed:%d" % d for d in self.decs]
        elif yv and all(is_number(y) for y in yv):
            self.modes = ["num_int"] if all(isinstance(y, int) for y in yv) else ["num_float"]
        else:
            self.modes = []
        self.tol = 0.5001 * 10.0 ** -(max(self.decs) if self.decs else 0)

    def fit(self, S, level=2):
        if not self.modes:
            return None
        pts = []
        for s, y, n, bl in zip(S, self.ys, self.yn, self.blank):
            if s is None:
                if bl:
                    continue
                return None
            if n is None:
                return None
            pts.append((s, n, y))
        if not pts:
            return None
        tol = self.tol
        ab = [(1, 0)]
        if level == 1:
            ab.append((1, snap(pts[0][1] - pts[0][0])))
        elif level >= 2:
            lo = min(range(len(pts)), key=lambda k: (pts[k][0], k))
            hi = max(range(len(pts)), key=lambda k: (pts[k][0], -k))
            x0, y0, x1, y1 = pts[lo][0], pts[lo][1], pts[hi][0], pts[hi][1]
            if x1 != x0:
                a = (y1 - y0) / (x1 - x0)
                b = y0 - a * x0
            else:
                a, b = 1.0, y0 - x0
            for cand in ((snap(a), snap(b)), (snap(a, 6), snap(b, 6)), (snap(a, 17), snap(b, 17))):
                if cand not in ab:
                    ab.append(cand)
        for a, b in ab:
            ok = True
            for s, n, _ in pts:
                v = a * s + b
                if abs(v - n) > tol and abs(v - n) > 1e-9 * max(1.0, abs(v), abs(n)):
                    ok = False
                    break
            if not ok:
                continue
            for rnd in [None] + self.decs:
                for mode in self.modes:
                    t = {"a": a, "b": b, "fmt": mode, "rnd": rnd}
                    if all(out_eq(agg_out(t, s), y) for s, _, y in pts):
                        return t
        return None


def prefix_vals(c, mean):
    s, n, out = 0.0, 0, []
    for v in c:
        if v is not None:
            s += v
            n += 1
        out.append((s / n if n else None) if mean else s)
    return out


def window_vals(c, w, mean):
    out = []
    for k in range(len(c)):
        s, n = 0.0, 0
        for x in c[max(0, k - w + 1):k + 1]:
            if x is not None:
                s += x
                n += 1
        out.append((s / n if n else None) if mean else s)
    return out


def window_counts(c, w):
    out, s = [], 0
    for k in range(len(c)):
        s += c[k]
        if k >= w:
            s -= c[k - w]
        out.append(float(s))
    return out


class Stream(object):
    def __init__(self, name, R, positions, in_cols):
        self.name, self.R, self.positions, self.in_cols = name, R, positions, in_cols
        self._feats = None
        self.num_cols = []
        for c in in_cols:
            vals = [r.get(c) for r in R]
            present = [v for v in vals if v is not None and v != ""]
            if present and all(_num(v) is not None for v in present):
                self.num_cols.append(c)
        self.src_vals = {c: [_num(r.get(c)) for r in R] for c in self.num_cols}

    def feats(self):
        if self._feats is None:
            E, cols, mult = ext_rows(self.R, self.in_cols, False, False)
            atoms = build_atoms(E, cols, mult)
            n = len(self.R)
            feats = [({"f": "pred", "p": {"op": "true"}}, [1] * n)]
            seen = {tuple(feats[0][1])}
            truths = [(a, [bool(_eval(a, e)) for e in E]) for a, _ in atoms]
            for kind in ("pred", "rise", "flip"):
                for a, tv in truths:
                    if kind == "pred":
                        c = tv
                    elif kind == "rise":
                        c = [k > 0 and tv[k] and not tv[k - 1] for k in range(n)]
                    else:
                        c = [k > 0 and tv[k] != tv[k - 1] for k in range(n)]
                    c = [1 if x else 0 for x in c]
                    key = tuple(c)
                    if key in seen:
                        continue
                    seen.add(key)
                    feats.append(({"f": kind, "p": a}, c))
            self._feats = feats
        return self._feats


def agg_spec(stream, kind, src, feat, win, fit):
    t = {"t": "agg", "stream": stream.name, "kind": kind, "src": src, "feat": feat, "win": win}
    t.update(fit)
    return t


def simulate(t, R):
    acc = []
    RT["_collect_cols"](t, acc)
    old = RT["EXT_KEYS"]
    set_ext_keys(acc)
    st = RT["_cinit"](t)
    out = [RT["_cstep"](t, st, R[k], R[k - 1] if k else None) for k in range(len(R))]
    RT["EXT_KEYS"] = old
    return out


def verify(t, stream, ys):
    vals = simulate(t, stream.R)
    return all(out_eq(vals[p], y) for p, y in zip(stream.positions, ys))


def agg_candidates(c, stream):
    """Yield (kind, src, feat, win, values) in preference order."""
    srcs = [s for s in source_order(c, stream.in_cols) if s in stream.num_cols]
    n = len(stream.R)
    for src in srcs:
        yield "sum", src, None, None, prefix_vals(stream.src_vals[src], False)
    for feat, cv in stream.feats():
        yield "count", None, feat, None, prefix_vals(cv, False)
    for src in srcs:
        yield "mean", src, None, None, prefix_vals(stream.src_vals[src], True)
    nf = 400 if n <= 200 else 120
    for w in range(2, min(64, n - 1) + 1):
        for src in srcs:
            yield "sum", src, None, w, window_vals(stream.src_vals[src], w, False)
            yield "mean", src, None, w, window_vals(stream.src_vals[src], w, True)
        for feat, cv in stream.feats()[:nf]:
            yield "count", None, feat, w, window_counts(cv, w)


def pred_size(node):
    if isinstance(node, dict):
        if node.get("op") == "atom":
            return 1
        return sum(pred_size(v) for v in node.values())
    if isinstance(node, list):
        return sum(pred_size(v) for v in node)
    return 0


def uses_cols(node, cols):
    if isinstance(node, dict):
        if node.get("op") == "atom":
            c = str(node.get("col", ""))
            return c in cols or (c.startswith("@@") and c.split(":", 1)[-1] in cols)
        return any(uses_cols(v, cols) for v in node.values())
    if isinstance(node, list):
        return any(uses_cols(v, cols) for v in node)
    return False


def has_num_eq(node):
    if isinstance(node, dict):
        if node.get("op") == "atom":
            return node.get("kind") == "num" and node.get("cmp") in ("==", "!=")
        return any(has_num_eq(v) for v in node.values())
    if isinstance(node, list):
        return any(has_num_eq(v) for v in node)
    return False


def infer_fsm(ys, stream):
    # numeric equality atoms pin a state change to one sample value; for
    # state-machine rules an interval on the same column generalizes better
    old = NUM_EQ_COST[0]
    NUM_EQ_COST[0] = 2.5
    LT_ROUND[0] = True
    try:
        return _infer_fsm(ys, stream)
    finally:
        NUM_EQ_COST[0] = old
        LT_ROUND[0] = False


def _infer_fsm(ys, stream):
    labels = []
    for y in ys:
        if not any(RT["_same"](y, l) for l in labels):
            labels.append(y)
    if len(labels) < 2 or len(labels) > 16 or len(ys) < 2:
        return None
    E, cols, mult = ext_rows(stream.R, stream.in_cols, False, True)
    obs = dict(zip(stream.positions, ys))
    order = sorted(obs)
    same = RT["_same"]
    idlike = set()
    for c in stream.in_cols:
        nums = [_num(r.get(c)) for r in stream.R]
        if len(nums) >= 3 and all(n is not None for n in nums) and (
                all(a < b for a, b in zip(nums, nums[1:]))
                or all(a > b for a, b in zip(nums, nums[1:]))):
            idlike.add(c)
    tmult = dict(mult)
    for c in idlike:
        tmult[c] = 3.0 * tmult.get(c, 1.0)
    cands = []
    rules = []
    for L in labels:
        pos, neg = [], []
        for k in order:
            if not same(obs[k], L):
                neg.append(k)
            elif k - 1 in obs and not same(obs[k - 1], L):
                pos.append(k)
        if not pos:
            continue
        p = infer_filter([E[k] for k in pos + neg], cols,
                         [True] * len(pos) + [False] * len(neg), tmult) if neg else {"op": "true"}
        if p is None:
            rules = None
            break
        if neg:
            # Rows that stay in L constrain the threshold too when a rule of
            # the same complexity also covers them (plain bands); otherwise
            # (hysteresis) only the entry rows are used.
            stay = [k for k in order if same(obs[k], L) and k not in pos]
            if stay:
                allp = pos + stay
                q = infer_filter([E[k] for k in allp + neg], cols,
                                 [True] * len(allp) + [False] * len(neg), tmult)
                # an entry rule pinned to a single value memorizes the
                # sample; a band (interval) covering the stays generalizes
                slack = 1 if has_num_eq(p) and not has_num_eq(q) else 0
                if q is not None and pred_size(q) <= pred_size(p) + slack and not uses_cols(q, idlike):
                    p = q
        rules.append({"p": p, "to": L})
    if rules:
        cands.append({"t": "fsm", "stream": stream.name, "mode": "set", "init": obs[order[0]],
                      "rules": rules, "labels": None, "p": None})
    trans = fsm_trans_rules(labels, obs, order, E, cols, tmult) if len(labels) > 2 else None
    if len(labels) == 2:
        pos = [k for k in order if k - 1 in obs and not same(obs[k], obs[k - 1])]
        neg = [k for k in order if k - 1 in obs and same(obs[k], obs[k - 1])]
        if pos:
            p = infer_filter([E[k] for k in pos + neg], cols,
                             [True] * len(pos) + [False] * len(neg), mult) if neg else {"op": "true"}
            if p is not None:
                first = obs[order[0]]
                init = first
                if order[0] == 0:
                    acc = []
                    RT["_collect_cols"](p, acc)
                    old = RT["EXT_KEYS"]
                    set_ext_keys(acc)
                    if _eval(p, RT["_ext"](stream.R[0], None, None)):
                        init = labels[1] if same(first, labels[0]) else labels[0]
                    RT["EXT_KEYS"] = old
                cands.append({"t": "fsm", "stream": stream.name, "mode": "toggle", "init": init,
                              "rules": None, "labels": labels, "p": p})
    trans_cand = None
    if trans:
        trans_cand = {"t": "fsm", "stream": stream.name, "mode": "set", "init": obs[order[0]],
                      "rules": trans, "labels": None, "p": None}
        cands.append(trans_cand)
    good = [(pred_size(t), k, t) for k, t in enumerate(cands) if verify(t, stream, ys)]
    # reject candidates that merely memorize the sample
    good = [g for g in good
            if g[0] <= max(2 * len(labels), 2 * len(g[2]["rules"] or []), len(ys) // 4)]
    if not good:
        return None

    def wsize(node):
        if isinstance(node, dict):
            if node.get("op") == "atom":
                w = 1.0
                if node.get("col") in idlike:
                    w = 3.0
                elif node.get("kind") == "num" and node.get("cmp") in ("==", "!="):
                    w = 1.5
                elif str(node.get("col", "")).startswith("@@"):
                    w = 1.25
                return w
            return sum(wsize(v) for v in node.values())
        if isinstance(node, list):
            return sum(wsize(v) for v in node)
        return 0

    def cost(e):
        size, k, t = e
        w = wsize(t["p"]) if t["mode"] == "toggle" else wsize(t["rules"])
        if t is not trans_cand:
            return (w, k)
        # state-dependent rules: every rule counts, unconditional ones too
        n_true = sum(1 for r in t["rules"] if r["p"].get("op") == "true")
        return (w + n_true + len(t["rules"]) - max(len(labels) - 1, 0), k)
    good.sort(key=cost)
    return good[0][2]


def fsm_trans_rules(labels, obs, order, E, cols, mult):
    """State-dependent transition rules: for each (current state, next state)
    pair observed in the sample, a predicate separating the rows that move
    from the current state to the next one from all other rows seen while in
    the current state (stays and moves elsewhere)."""
    same = RT["_same"]
    rules = []
    for S in labels:
        # the first row is read in the initial state, taken as its own label
        frm = [k for k in order if (same(obs[k - 1], S) if k - 1 in obs
                                    else (k == order[0] == 0 and same(obs[k], S)))]
        if not frm:
            continue
        for L in labels:
            if same(L, S):
                continue
            pos = [k for k in frm if same(obs[k], L)]
            if not pos:
                continue
            neg = [k for k in frm if not same(obs[k], L)]
            if neg:
                ks = sorted(pos + neg)  # stream order keeps row-index columns recognizable
                pset = set(pos)
                p = infer_filter([E[k] for k in ks], cols, [k in pset for k in ks], mult)
                if p is None:
                    return None
            else:
                p = {"op": "true"}
            rules.append({"from": S, "p": p, "to": L})
    return rules or None


def weak_fit(t, X, Y, mapping, c):
    """A per-row linear fit that only matches thanks to output rounding."""
    if t.get("t") != "linear":
        return False
    for j, i in enumerate(mapping):
        x = _num(X[i].get(t["src"]))
        y = _num(Y[j].get(c))
        if x is None or y is None:
            continue
        v = t["a"] * x + t["b"]
        if abs(v - y) > 1e-6 * max(1.0, abs(v), abs(y)):
            return True
    return False


ROWNUM_WORDS = ("row", "rn", "rownum", "rowno", "num", "number", "idx", "index", "pos", "position",
                "seq", "nth", "ordinal", "no")
NOT_ROWNUM_WORDS = ("count", "cnt", "since", "total", "sum", "cum", "flag", "high", "low")


def rownum_like(c):
    words = name_words(c)
    if any(w in NOT_ROWNUM_WORDS or w.startswith(("count", "cnt")) for w in words):
        return False
    joined = "".join(words)
    return any(w in ROWNUM_WORDS for w in words) or joined.startswith(("rownum", "rownumber", "rowno"))


def trivial_feat(t):
    f = t.get("feat") or {}
    return f.get("f") == "pred" and (f.get("p") or {}).get("op") == "true"


def rownum_override(c, t, ys, streams):
    """A row-number-like column fitted by a conditional/windowed running count
    over the whole stream is usually a coincidence of a small sample; an
    unconditional count per partition (row_number within group) is the more
    natural reading when it explains the sample as well."""
    if t.get("t") != "agg" or t.get("kind") != "count" or not rownum_like(c):
        return None
    if trivial_feat(t) and not t.get("win"):
        return None
    for st in streams:
        alt = win_search(c, ys, st, [])
        if (alt is not None and alt.get("fn") == "count" and alt.get("seg") is None
                and alt.get("L") is None and alt.get("R") == 0 and alt.get("part")):
            return alt
    return None


def infer_stateful(c, ys, streams, seg_pool=None):
    fitter = Fitter(ys)
    found = {}
    for st in streams:
        for kind, src, feat, win, vals in agg_candidates(c, st):
            S = [vals[p] for p in st.positions]
            for level in (0, 1, 2):
                if level in found:
                    continue
                fit = fitter.fit(S, 2 if level == 2 else (1 if kind == "count" and level == 1 else 0))
                if fit is None:
                    continue
                t = agg_spec(st, kind, src, feat, win, fit)
                if not verify(t, st, ys):
                    continue
                if level == 0:
                    alt = rownum_override(c, t, ys, streams)
                    return alt if alt is not None else t
                found[level] = t
    for st in streams:
        t = win_search(c, ys, st, seg_pool if seg_pool is not None else [])
        if t is not None:
            if t.get("seg") is not None and seg_pool is not None:
                seg_pool.append((t["part"], t["seg"]))
            return t
    for level in (1, 2):
        if level in found:
            return found[level]
    for st in streams:
        t = infer_fsm(ys, st)
        if t:
            return t
    return None


# ------------------------------------------------------- window functions
WIN_FNS = ["count", "sum", "avg", "median", "median_avg", "rank", "dense_rank", "min", "max", "seg"]
FN_HINTS = [
    (("dense",), ["dense_rank"]),
    (("rank", "rnk", "place"), ["rank", "dense_rank"]),
    (("med", "median", "p50"), ["median", "median_avg"]),
    (("avg", "mean", "ma", "average"), ["avg"]),
    (("sum", "total", "cum", "tot"), ["sum"]),
    (("min", "low", "lowest"), ["min"]),
    (("max", "high", "highest", "peak"), ["max"]),
    (("seg", "segment", "session", "block", "run", "group", "grp", "sid", "episode", "phase"), ["seg"]),
    (("row", "num", "number", "idx", "index", "pos", "position", "count", "cnt", "seq", "rn",
      "nth", "ordinal", "since", "from", "end", "remaining", "left", "dist", "distance",
      "start", "rows"), ["count"]),
]


def name_words(c):
    s = c.lower()
    return [w for w in "".join(ch if ch.isalnum() else " " for ch in s).split() if w]


def fn_order(c):
    words = name_words(c)
    joined = "".join(words)
    pref = []
    for keys, fns in FN_HINTS:
        if any(w in keys for w in words) or any(len(k) >= 4 and k in joined for k in keys):
            for f in fns:
                if f not in pref:
                    pref.append(f)
    return {f: (pref.index(f) if f in pref else len(pref) + 2 + WIN_FNS.index(f) * 0.5)
            for f in WIN_FNS}


def frames_for(fn):
    unb = [(None, 0), (None, None), (0, None)]
    bounded = []
    for W in range(2, 18):
        opts = [(L, W - 1 - L) for L in range(0, W) if L <= 8 and W - 1 - L <= 8]
        opts.sort(key=lambda lr: (abs(lr[0] - lr[1]), -lr[0]))
        bounded += opts
    if fn == "count":
        return unb
    if fn in ("rank", "dense_rank"):
        return [(None, None), (None, 0), (0, None)] + bounded
    return unb + bounded


def part_ext_rows(R, part, in_cols, num_cols):
    """Rows extended with features relative to the previous row of the same partition."""
    keys, mult = [], {}

    def add(kind, col, m):
        k = ext_key(kind, col)
        if k not in mult:
            keys.append(k)
            mult[k] = m
    for c in in_cols:
        if c in part:
            continue
        add("eqprev", c, 1.2)
    for c in num_cols:
        if c not in part:
            add("diff", c, 0.9)
    for pr in eq_pairs(R, in_cols):
        add("eq", pr, 1.3)
    for c in in_cols:
        if c not in part:
            add("prev", c, 1.5)
    old = RT["EXT_KEYS"]
    RT["EXT_KEYS"] = [RT["_parse_key"](k) for k in keys]
    last = {}
    E = []
    pprev = []
    for r in R:
        key = tuple(_sv(r.get(c)) for c in part)
        pv = last.get(key)
        pprev.append(pv)
        E.append(RT["_ext"](r, pv, None))
        last[key] = r
    RT["EXT_KEYS"] = old
    return E, list(in_cols) + keys, mult, pprev


def eval_with(pred, row, prev):
    acc = []
    RT["_collect_cols"](pred, acc)
    old = RT["EXT_KEYS"]
    set_ext_keys(acc)
    v = _eval(pred, RT["_ext"](row, prev, None))
    RT["EXT_KEYS"] = old
    return v


def build_groups(R, part, seg):
    """Return (ginfo, groups): ginfo[i] = (gid, pos, sid); groups[gid] = row indices."""
    last = {}
    cur = {}
    groups = []
    ginfo = []
    sids = {}
    for i, r in enumerate(R):
        key = tuple(_sv(r.get(c)) for c in part)
        if key not in cur:
            groups.append([])
            cur[key] = len(groups) - 1
            sids[key] = 1
        elif seg is not None and eval_with(seg, r, last[key]):
            groups.append([])
            cur[key] = len(groups) - 1
            sids[key] += 1
        gid = cur[key]
        ginfo.append((gid, len(groups[gid]), sids[key]))
        groups[gid].append(i)
        last[key] = r
    return ginfo, groups


def win_raw(fn, L, R_, desc, vals, ginfo, groups, i):
    gid, p, sid = ginfo[i]
    if fn == "seg":
        return float(sid)
    g = groups[gid]
    n = len(g)
    lo = 0 if L is None else max(0, p - L)
    hi = n - 1 if R_ is None else min(n - 1, p + R_)
    if fn == "count":
        return float(hi - lo + 1)
    xs = [vals[g[q]] for q in range(lo, hi + 1)]
    if fn in ("sum", "avg"):
        s, k = 0.0, 0
        for x in xs:
            if x is not None:
                s += x
                k += 1
        if fn == "sum":
            return s
        return s / k if k else None
    xs = [x for x in xs if x is not None]
    if fn in ("min", "max"):
        return (min(xs) if fn == "min" else max(xs)) if xs else None
    if fn in ("median", "median_avg"):
        if not xs:
            return None
        xs.sort()
        k = len(xs)
        if fn == "median" or k % 2:
            return xs[(k - 1) // 2]
        return (xs[k // 2 - 1] + xs[k // 2]) / 2.0
    cur = vals[i]
    if cur is None:
        return None
    better = [x for x in xs if (x > cur if desc else x < cur)]
    return float(1 + (len(better) if fn == "rank" else len(set(better))))


def derive_seg_rules(ys, stream, part, kind):
    """Infer a segment-start predicate from a segment-id ('seg') or a
    resetting row counter ('count') output, within partitions."""
    if len(stream.positions) != len(stream.R) or len(ys) < 3:
        return None
    yn = [_num(y) for y in ys]
    if any(v is None for v in yn):
        return None
    lastv = {}
    starts, conts = [], []
    first_val = None
    for i, r in enumerate(stream.R):
        key = tuple(_sv(r.get(c)) for c in part)
        y = yn[i]
        if key not in lastv:
            if first_val is None:
                first_val = y
            elif y != first_val:
                return None
        else:
            d = y - lastv[key]
            if d == 1:
                (starts if kind == "seg" else conts).append(i)
            elif kind == "seg" and d == 0:
                conts.append(i)
            elif kind == "count" and y == first_val:
                starts.append(i)
            else:
                return None
        lastv[key] = y
    if not starts or not conts:
        return None
    E, cols, mult, _ = part_ext_rows(stream.R, part, stream.in_cols, stream.num_cols)
    idx = sorted(starts + conts)
    sset = set(starts)
    return infer_filter([E[i] for i in idx], cols, [i in sset for i in idx], mult)


MEASURE_WORDS = ("value", "val", "amount", "amt", "score", "price", "cost", "qty", "quantity", "pts",
                 "points", "temp", "temperature", "total", "sum", "metric", "reading", "rate", "speed",
                 "weight", "balance", "revenue", "sales", "duration")


def measure_pen(stream, c):
    if c not in stream.num_cols:
        return 0.0
    words = name_words(c)
    if any(w in ("id", "key", "user", "group", "grp", "session", "cat", "category", "day", "date",
                 "team", "type", "kind", "part", "bucket") for w in words):
        return 0.0
    vals = [v for v in stream.src_vals[c] if v is not None]
    if any(w in MEASURE_WORDS for w in words):
        return 2.0
    if vals and not all(float(v).is_integer() for v in vals):
        return 2.0
    return 0.0


def part_candidates(stream):
    n = len(stream.R)
    cols = []
    for c in stream.in_cols:
        vals = [_sv(r.get(c)) for r in stream.R]
        d = len(set(vals))
        if 1 < d < n or (d == 1 and n > 1):
            cols.append((d, c))
    singles = [c for _, c in cols]
    # measure-like numeric columns (value, amount, score, ...) are rarely
    # partition keys; a sample coincidence must not beat a real key.
    pen = dict((c, measure_pen(stream, c)) for c in singles)
    res = [([], 0.0)] + [([c], 1.0 + pen[c]) for c in singles]
    low = [c for d, c in cols if d <= max(2, n // 2) or (d < n and pen.get(c, 0) == 0 and c not in stream.num_cols)][:8]
    dcount = dict((c, d) for d, c in cols)
    for a in range(len(low)):
        for b in range(a + 1, len(low)):
            pc = 2.5
            # a constant date-like key in the sample is most likely a partition key
            if any(dcount[x] == 1 and any(w in ("day", "date") for w in name_words(x))
                   for x in (low[a], low[b])) and min(dcount[low[a]], dcount[low[b]]) == 1 and max(dcount[low[a]], dcount[low[b]]) > 1:
                pc = 0.9
            res.append(([low[a], low[b]], pc + pen[low[a]] + pen[low[b]]))
    return res


def win_search(c, ys, stream, seg_pool):
    fitter = Fitter(ys)
    if not fitter.modes:
        return None
    yn = [_num(y) for y in ys]
    nonnull = [v for v in yn if v is not None]
    if not nonnull:
        return None
    integral = all(float(v).is_integer() for v in nonnull)
    order = fn_order(c)
    pos = stream.positions
    srcs = [s for s in source_order(c, stream.in_cols) if s in stream.num_cols]
    rank_srcs = [(s, s in stream.num_cols) for s in source_order(c, stream.in_cols)]
    parts = part_candidates(stream)
    seg_opts = {}
    for part, pc in parts:
        opts = [(None, 0.0)]
        if integral:
            for kind in ("seg", "count"):
                sp = derive_seg_rules(ys, stream, part, kind)
                if sp is not None and all(not RT["_same"](json.dumps(sp, sort_keys=True), json.dumps(o[0], sort_keys=True)) for o in opts):
                    opts.append((sp, 3.0 + 0.3 * pred_size(sp)))
        for pp, sp in seg_pool:
            if pp == part and all(json.dumps(sp, sort_keys=True) != json.dumps(o[0], sort_keys=True) for o in opts):
                opts.append((sp, -0.5 + 0.1 * pred_size(sp)))
        seg_opts[tuple(part)] = opts
    import re as _re
    wnums = [int(m) for m in _re.findall(r"(?<![0-9])([0-9]{1,2})(?![0-9])", c)]
    wnums = [k for k in wnums if 2 <= k <= 17]
    cands = []
    for fn in WIN_FNS:
        if fn in ("count", "rank", "dense_rank", "seg") and not integral:
            continue
        fc = order[fn]
        if fn == "seg":
            fsrc = [(None, True, False)]
            frames = [(None, 0)]
        elif fn == "count":
            fsrc = [(None, True, False)]
            frames = frames_for(fn)
        elif fn in ("rank", "dense_rank"):
            fsrc = [(s, isnum, d) for s, isnum in rank_srcs for d in (True, False)]
            frames = frames_for(fn)
        else:
            fsrc = [(s, True, False) for s in srcs]
            frames = frames_for(fn)
        for si, (src, isnum, desc) in enumerate(fsrc):
            for fi, (L, R_) in enumerate(frames):
                frc = 0.0 if (L is None or R_ is None) else 1.0 + 0.02 * fi
                if L is not None and R_ is not None and L + R_ + 1 in wnums:
                    frc = -0.5 + 0.02 * fi
                for part, pc in parts:
                    for seg, sc in seg_opts[tuple(part)]:
                        if fn == "seg" and seg is None:
                            continue
                        cost = fc * 1.0 + pc + sc + frc + 0.05 * si
                        cands.append((cost, len(cands), fn, src, isnum, desc, L, R_, part, seg))
    cands.sort(key=lambda e: (e[0], e[1]))
    ginfo_cache = {}
    val_cache = {}
    tol = fitter.tol
    for level in (0, 1):
        for cost, _, fn, src, isnum, desc, L, R_, part, seg in cands:
            if level == 1 and fn not in ("count", "rank", "dense_rank", "seg"):
                continue
            gk = (tuple(part), json.dumps(seg, sort_keys=True))
            if gk not in ginfo_cache:
                ginfo_cache[gk] = build_groups(stream.R, part, seg)
            ginfo, groups = ginfo_cache[gk]
            vk = (src, isnum)
            if vk not in val_cache:
                if src is None:
                    val_cache[vk] = [None] * len(stream.R)
                elif isnum:
                    val_cache[vk] = stream.src_vals[src]
                else:
                    val_cache[vk] = [_sv(r.get(src)) for r in stream.R]
            vals = val_cache[vk]
            off = None
            ok = True
            S = []
            for j, i in enumerate(pos):
                s = win_raw(fn, L, R_, desc, vals, ginfo, groups, i)
                y = yn[j]
                if s is None or y is None:
                    if not (s is None and fitter.blank[j]):
                        ok = False
                        break
                    S.append(s)
                    continue
                if level == 1 and off is None:
                    off = y - s
                    if off == 0:
                        ok = False
                        break
                b = off if level == 1 else 0.0
                if abs(s + b - y) > tol:
                    ok = False
                    break
                S.append(s)
            if not ok:
                continue
            fit = fitter.fit(S, level)
            if fit is None:
                continue
            t = {"t": "win", "stream": stream.name, "part": list(part), "seg": seg, "fn": fn,
                 "src": src, "num": isnum, "desc": desc, "L": L, "R": R_}
            t.update(fit)
            if verify_win(t, stream, ys):
                return t
    return None


def simulate_win(t, R):
    acc = []
    RT["_collect_cols"](t, acc)
    old_keys, old_spec = RT["EXT_KEYS"], RT["SPEC"]
    set_ext_keys(acc)
    RT["SPEC"] = {"transforms": [t]}
    try:
        st = RT["_stage_new"]([0])
        out = []
        for r in R:
            RT["_stage_push"](st, [0], [r], out)
        RT["_stage_finish"](st, [0], out)
    finally:
        RT["EXT_KEYS"], RT["SPEC"] = old_keys, old_spec
    return [vals["0"] for _, vals in out]


def verify_win(t, stream, ys):
    vals = simulate_win(t, stream.R)
    return len(vals) == len(stream.R) and all(out_eq(vals[p], y) for p, y in zip(stream.positions, ys))


COUNTER_WORDS = ("row", "num", "count", "cnt", "idx", "index", "seq", "rank", "position",
                 "pos", "cum", "running", "line", "ordinal", "nth", "no")


def counter_name(c):
    s = c.lower()
    words = [w for w in "".join(ch if ch.isalnum() else " " for ch in s).split() if w]
    if s in ("n", "i", "k"):
        return True
    return any(w in COUNTER_WORDS or w.startswith(("count", "row", "cum", "index")) for w in words)


def count_candidate(c, ys, streams):
    """Unconditional running row count (a * count + b) matching ys, if any."""
    fitter = Fitter(ys)
    feat = {"f": "pred", "p": {"op": "true"}}
    for st in streams:
        S = [float(p + 1) for p in st.positions]
        for level in (0, 1):
            fit = fitter.fit(S, level)
            if fit is None:
                continue
            t = agg_spec(st, "count", None, feat, None, fit)
            if verify(t, st, ys):
                return t
    return None


# ------------------------------------------------------------------ main
def map_and_transform(X, Y, in_cols, out_cols, late):
    full = len(out_cols)
    mapping = align(X, Y, loose_scorer(X, Y, in_cols, out_cols), full * 10, late)
    exact = []
    transforms = infer_transforms(X, Y, mapping, in_cols, out_cols, exact)
    if len(Y) < len(X):
        for _ in range(4):
            good = [k for k in range(full) if exact[k] >= 0.8] or list(range(full))
            new = align(X, Y, exact_scorer(X, Y, [out_cols[k] for k in good],
                                           [transforms[k] for k in good]), len(good), late)
            if new == mapping:
                break
            mapping = new
            exact = []
            transforms = infer_transforms(X, Y, mapping, in_cols, out_cols, exact)
    return mapping, transforms, exact


def infer_spec(in_path, out_path, fmt):
    in_cols, X = load_sample(in_path, fmt)
    out_cols, Y = load_sample(out_path, fmt)
    nY = len(Y)
    if nY > len(X):
        Y = Y[: len(X)]
    best = None
    for late in ((False, True) if len(Y) < len(X) else (False,)):
        mapping, transforms, exact = map_and_transform(X, Y, in_cols, out_cols, late)
        kept = [False] * len(X)
        for i in mapping:
            kept[i] = True
        pred, cost = choose_filter(X, in_cols, kept)
        key = (cost is None, cost or 0, -sum(exact))
        if best is None or key < best[0]:
            best = (key, mapping, transforms, exact, pred)
    _, mapping, transforms, exact, pred = best
    streams = None
    seg_pool = []
    retry = []
    col_order = sorted(range(len(out_cols)), key=lambda k: (fn_order(out_cols[k])["seg"] != 0, k))
    for ci in col_order:
        c = out_cols[ci]
        if (exact[ci] == 1.0 and not weak_fit(transforms[ci], X, Y, mapping, c)) or not mapping:
            continue
        if streams is None:
            streams = [Stream("all", X, list(mapping), in_cols)]
            if len(mapping) < len(X):
                streams.append(Stream("kept", [X[i] for i in mapping],
                                      list(range(len(mapping))), in_cols))
        ys = [Y[j].get(c) for j in range(len(mapping))]
        t = infer_stateful(c, ys, streams, seg_pool)
        if t is not None:
            transforms[ci] = t
        else:
            retry.append((ci, ys))
    for ci, ys in retry:
        if seg_pool:
            for st in streams:
                t = win_search(out_cols[ci], ys, st, seg_pool)
                if t is not None:
                    transforms[ci] = t
                    break
    # A row counter that coincides with an index-like input column in the
    # sample (e.g. row_num == id == 1..N) is ambiguous; prefer the running
    # count when the column looks like a counter.
    for ci, c in enumerate(out_cols):
        t0 = transforms[ci]
        if not mapping or len(mapping) < 2 or t0.get("t") not in ("copy", "linear") or c in in_cols:
            continue
        src = t0["src"]
        sv = [_num(X[i].get(src)) for i in mapping]
        if any(v is None for v in sv) or not all(a < b for a, b in zip(sv, sv[1:])):
            continue
        dup = any(k != ci and transforms[k].get("t") in ("copy", "linear")
                  and transforms[k].get("src") == src for k in range(len(out_cols)))
        if not (dup or counter_name(c)):
            continue
        if streams is None:
            streams = [Stream("all", X, list(mapping), in_cols)]
            if len(mapping) < len(X):
                streams.append(Stream("kept", [X[i] for i in mapping],
                                      list(range(len(mapping))), in_cols))
        ys = [Y[j].get(c) for j in range(len(mapping))]
        t = count_candidate(c, ys, streams)
        if t is not None:
            transforms[ci] = t
    return {
        "format": fmt,
        "columns": out_cols,
        "transforms": transforms,
        "filter": pred,
    }


def find_sample(sample_dir):
    for ext in EXTS:
        ip = os.path.join(sample_dir, "input." + ext)
        op = os.path.join(sample_dir, "output." + ext)
        if os.path.isfile(ip) and os.path.isfile(op):
            return ip, op, ext
    raise SystemExit("error: sample directory must contain input.{ext} and output.{ext}")


def render_python(spec):
    spec_json = json.dumps(spec, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    h = hashlib.sha256(spec_json.encode("utf-8")).hexdigest()
    return RUNTIME_PY.replace("__SPEC_REPR__", repr(spec_json)).replace("__HASH_REPR__", repr(h))


def render_js(spec):
    spec_json = json.dumps(spec, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    h = hashlib.sha256(spec_json.encode("utf-8")).hexdigest()
    return RUNTIME_JS.replace("__SPEC_JSON__", spec_json).replace("__HASH_JSON__", json.dumps(h))


def spec_payload(spec):
    spec_json = json.dumps(spec, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return spec_json, hashlib.sha256(spec_json.encode("utf-8")).hexdigest()


CPP_HEADER = """// Generated by dynamic_buffer.py -- do not edit by hand.
#pragma once
#include <cstddef>
#include <map>
#include <memory>
#include <optional>
#include <string>

namespace __NS__ {

enum class ValueType {
    Null,
    Bool,
    Int,
    Double,
    String
};

struct Value {
    ValueType type = ValueType::Null;
    bool bool_value = false;
    long long int_value = 0;
    double double_value = 0.0;
    std::string string_value;
};

using Row = std::map<std::string, Value>;

class DynamicPreprocessor {
public:
    // No caching
    explicit DynamicPreprocessor(std::size_t buffer);

    // With caching
    DynamicPreprocessor(std::size_t buffer, const std::string& cache_dir);

    ~DynamicPreprocessor();
    DynamicPreprocessor(DynamicPreprocessor&&) noexcept;
    DynamicPreprocessor& operator=(DynamicPreprocessor&&) noexcept;
    DynamicPreprocessor(const DynamicPreprocessor&) = delete;
    DynamicPreprocessor& operator=(const DynamicPreprocessor&) = delete;

    // Open a data file (same format/schema as the sample input)
    // Resets the stream/state to the start of this file (resuming from
    // cache_dir when a previous run left a snapshot).
    void open(const std::string& path);

    // Get next transformed row.
    // Returns true and writes into 'out' if a row is available.
    // Returns false when the stream is exhausted.
    bool next(Row& out);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace __NS__
"""


def c_escape(s):
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("?", "\\?")


def render_cpp(spec, name):
    spec_json, h = spec_payload(spec)
    header = CPP_HEADER.replace("__NS__", name)
    src = (RUNTIME_CPP.replace("__NS__", name).replace("__HASH__", h)
           .replace('"__SPEC__"', '"' + c_escape(spec_json) + '"'))
    return header, src


def rs_escape(s):
    return s.replace("\\", "\\\\").replace('"', '\\"')


def render_rust(spec, name):
    spec_json, h = spec_payload(spec)
    cargo = (
        "[package]\n"
        'name = "%s"\n'
        'version = "0.1.0"\n'
        'edition = "2018"\n'
        "\n"
        "[lib]\n"
        'name = "%s"\n'
        'path = "src/lib.rs"\n'
        "\n"
        "[dependencies]\n"
        "\n"
        "[workspace]\n" % (name, name)
    )
    src = RUNTIME_RS.replace("__HASH__", h).replace('"__SPEC__"', '"' + rs_escape(spec_json) + '"')
    return cargo, src


def write_file(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("module_name")
    ap.add_argument("--output", required=True)
    ap.add_argument("--sample", required=True)
    lang = ap.add_mutually_exclusive_group(required=True)
    lang.add_argument("--python", action="store_true")
    lang.add_argument("--javascript", action="store_true")
    lang.add_argument("--cpp", action="store_true")
    lang.add_argument("--rust", action="store_true")
    args = ap.parse_args(argv)

    ip, op, fmt = find_sample(args.sample)
    spec = infer_spec(ip, op, fmt)
    name = args.module_name
    if args.python:
        write_file(os.path.join(args.output, name, "__init__.py"), render_python(spec))
    elif args.cpp:
        header, src = render_cpp(spec, name)
        write_file(os.path.join(args.output, name, "dynamic_preprocessor.h"), header)
        write_file(os.path.join(args.output, name, "dynamic_preprocessor.cpp"), src)
    elif args.rust:
        cargo, src = render_rust(spec, name)
        write_file(os.path.join(args.output, name, "Cargo.toml"), cargo)
        write_file(os.path.join(args.output, name, "src", "lib.rs"), src)
    else:
        code = render_js(spec)
        write_file(os.path.join(args.output, name, "index.js"), code)
        write_file(os.path.join(args.output, name + ".js"), code)
    return 0


if __name__ == "__main__":
    sys.exit(main())
