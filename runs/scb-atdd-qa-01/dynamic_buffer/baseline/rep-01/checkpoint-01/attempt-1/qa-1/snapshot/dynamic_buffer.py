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
def dp_align(n, m, score):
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
            if take > skip:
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


def align(X, Y, score, full):
    n, m = len(X), len(Y)
    if m >= n:
        return list(range(min(n, m)))
    if m == 0:
        return []
    if n * m > 4_000_000:
        return greedy_align(X, Y, score, full)
    return dp_align(n, m, score)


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
        return {"t": "copy", "src": c} if c in in_cols else {"t": "const", "val": None}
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
            return t
    return best[1]


def infer_transforms(X, Y, mapping, in_cols, out_cols):
    res = []
    for c in out_cols:
        pairs = [(X[i], Y[j].get(c)) for j, i in enumerate(mapping)]
        res.append(infer_column(c, pairs, in_cols))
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
    for e in range(15, -11, -1):
        for step in (5 * 10.0 ** e, 10.0 ** e):
            q = v / step
            if abs(q - round(q)) < 1e-9:
                return k
            k += 1
    return k


def gt_atom(c, lo, hi):
    """'Keep above' atom.  When the largest rejected value lo is at least as
    round as any threshold inside the gap, it is taken as the constant of a
    strict '> lo' comparison; otherwise a round '>=' threshold is used."""
    if lo is not None:
        cand = nice_in(lo, hi)
        if hi is None or roundness(lo) <= roundness(cand):
            return {"op": "atom", "col": c, "cmp": ">", "val": clean_num(lo), "kind": "num"}
        return {"op": "atom", "col": c, "cmp": ">=", "val": cand, "kind": "num"}
    t = nice_in(-hi, None) if hi is not None else 0
    t = clean_num(-t + 0.0) if t != 0 else 0
    return {"op": "atom", "col": c, "cmp": ">=", "val": t, "kind": "num"}


def build_atoms(X, in_cols):
    atoms = []
    for c in in_cols:
        vals = [r.get(c) for r in X]
        present = [v for v in vals if v is not None and v != ""]
        nums = [_num(v) for v in present]
        numeric = bool(present) and all(n is not None for n in nums)
        if numeric:
            distinct = sorted(set(nums))
            for lo, hi in zip(distinct, distinct[1:]):
                t = nice_in(lo, hi)
                atoms.append((gt_atom(c, lo, hi), 1.0))
                atoms.append(({"op": "atom", "col": c, "cmp": "<", "val": t, "kind": "num"}, 1.0))
            if len(distinct) <= 20:
                for v in distinct:
                    v = clean_num(v)
                    atoms.append(({"op": "atom", "col": c, "cmp": "==", "val": v, "kind": "num"}, 1.5))
                    atoms.append(({"op": "atom", "col": c, "cmp": "!=", "val": v, "kind": "num"}, 1.5))
            cats = [v for v in vals if v is None or v == ""]
        else:
            cats = vals
        distinct_c = []
        for v in cats:
            if not any(out_eq(v, d) and type(v) == type(d) for d in distinct_c):
                distinct_c.append(v)
        for v in distinct_c:
            freq = sum(1 for w in vals if RT["_same"](w, v))
            cost = 1.0 if freq >= 2 else 2.0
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


def infer_filter(X, in_cols, kept):
    n = len(X)
    keep_idx = [i for i in range(n) if kept[i]]
    drop_idx = [i for i in range(n) if not kept[i]]
    if not drop_idx:
        return None
    if not keep_idx:
        return {"op": "false"}
    atoms = build_atoms(X, in_cols)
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
    return pred


# ------------------------------------------------------------------ main
def infer_spec(in_path, out_path, fmt):
    in_cols, X = load_sample(in_path, fmt)
    out_cols, Y = load_sample(out_path, fmt)
    nY = len(Y)
    if nY > len(X):
        Y = Y[: len(X)]
    full = len(out_cols)
    mapping = align(X, Y, loose_scorer(X, Y, in_cols, out_cols), full * 10)
    transforms = infer_transforms(X, Y, mapping, in_cols, out_cols)
    if len(Y) < len(X):
        for _ in range(4):
            new = align(X, Y, exact_scorer(X, Y, out_cols, transforms), full)
            if new == mapping:
                break
            mapping = new
            transforms = infer_transforms(X, Y, mapping, in_cols, out_cols)
    kept = [False] * len(X)
    for i in mapping:
        kept[i] = True
    pred = infer_filter(X, in_cols, kept)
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
    args = ap.parse_args(argv)

    ip, op, fmt = find_sample(args.sample)
    spec = infer_spec(ip, op, fmt)
    name = args.module_name
    if args.python:
        write_file(os.path.join(args.output, name, "__init__.py"), render_python(spec))
    else:
        code = render_js(spec)
        write_file(os.path.join(args.output, name, "index.js"), code)
        write_file(os.path.join(args.output, name + ".js"), code)
    return 0


if __name__ == "__main__":
    sys.exit(main())
