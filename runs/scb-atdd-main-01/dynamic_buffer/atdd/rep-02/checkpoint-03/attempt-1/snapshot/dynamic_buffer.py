#!/usr/bin/env python3
"""Code generator: infer a row-wise transformation from a sample input/output
pair and emit a streaming ``DynamicPreprocessor`` module (Python or JS)."""

import argparse
import csv
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.path.join(HERE, "dynbuf_templates")
EXTS = ("csv", "tsv", "jsonl", "json")

NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
STR_OPS = ["id", "strip", "lower", "upper", "strip_lower", "strip_upper"]
AFFIX_OPS = ["id", "strip", "lower", "upper"]
SPLIT_SEPS = [" ", ",", ";", "|", "-", "_", "/", ":", ".", "\t", "@"]


# ---------------------------------------------------------------------------
# Value helpers (must mirror the runtime semantics)
# ---------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def to_num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        s = v.strip()
        if NUM_RE.match(s):
            f = float(s)
            return f
    return None


def same(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if a is None or b is None:
        return a is None and b is None
    if is_num(a) and is_num(b):
        return a == b
    return type(a) is type(b) and a == b


def apply_op(op, v):
    if not isinstance(v, str) or op == "id":
        return v
    if op.startswith("strip"):
        v = v.strip()
    if op.endswith("lower"):
        v = v.lower()
    elif op.endswith("upper"):
        v = v.upper()
    return v


def clean_number(v):
    r = round(v, 9)
    if r == int(r) and abs(r) < 1e15:
        return int(r)
    return r


def stringish(v):
    """Return a string form for str/int values, None otherwise."""
    if isinstance(v, str):
        return v
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    return None


# ---------------------------------------------------------------------------
# Sample loading
# ---------------------------------------------------------------------------

def load_rows(path, fmt):
    rows = []
    cols = []
    if fmt in ("csv", "tsv"):
        with open(path, encoding="utf-8-sig", newline="") as f:
            if fmt == "csv":
                reader = csv.reader(f)
            else:
                reader = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
            header = None
            for rec in reader:
                if not rec or rec == [""]:
                    continue
                if header is None:
                    header = rec
                    cols = list(header)
                    continue
                rows.append({h: (rec[k] if k < len(rec) else "")
                             for k, h in enumerate(header)})
        return cols, rows
    with open(path, encoding="utf-8-sig") as f:
        if fmt == "jsonl":
            for line in f:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        else:
            text = f.read().strip()
            rows = json.loads(text) if text else []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    return cols, rows


# ---------------------------------------------------------------------------
# Column transform fitting
# ---------------------------------------------------------------------------

def fit_col(c, op, pairs):
    for row, y in pairs:
        x = row.get(c)
        if op != "id" and not isinstance(x, str):
            return None
        if c not in row or not same(apply_op(op, x), y):
            return None
    return {"kind": "col", "col": c, "op": op}


def fit_linear(c, pairs, single=False):
    pts = []
    str_mode = None
    for row, y in pairs:
        x = row.get(c)
        if is_num(x) and is_num(y):
            mode = False
        elif isinstance(x, str) and isinstance(y, str) and to_num(x) is not None \
                and to_num(y) is not None:
            mode = True
        else:
            return None
        if str_mode is None:
            str_mode = mode
        elif str_mode != mode:
            return None
        pts.append((to_num(x), to_num(y)))
    if not pts:
        return None
    if single:
        return {"kind": "linear"}
    x1, y1 = pts[0]
    other = None
    for x, y in pts[1:]:
        if x != x1:
            other = (x, y)
            break
    if other is None:
        return None
    x2, y2 = other
    a = (y2 - y1) / (x2 - x1)
    b = y1 - a * x1
    a, b = clean_number(a), clean_number(b)
    if a == 1 and b == 0:
        return None
    for x, y in pts:
        pred = a * x + b
        if abs(pred - y) > 1e-7 * max(1.0, abs(y)):
            return None
    return {"kind": "linear", "col": c, "a": a, "b": b, "str": bool(str_mode)}


def fit_affix(c, op, pairs):
    first = True
    cands = []
    for row, y in pairs:
        x = stringish(row.get(c))
        if x is None or not isinstance(y, str):
            return None
        s = apply_op(op, x)
        if first:
            first = False
            if not s:
                return None
            pos = y.find(s)
            while pos >= 0:
                cands.append((y[:pos], y[pos + len(s):]))
                pos = y.find(s, pos + 1)
            cands = [p for p in cands if p[0] or p[1]]
        else:
            cands = [p for p in cands if p[0] + s + p[1] == y]
        if not cands:
            return None
    if not cands:
        return None
    p, s = cands[0]
    return {"kind": "affix", "col": c, "op": op, "prefix": p, "suffix": s}


def fit_split(c, pairs):
    xs = []
    for row, y in pairs:
        x = row.get(c)
        if not isinstance(x, str) or not isinstance(y, str):
            return None
        xs.append((x, y))
    if not xs:
        return None
    for sep in SPLIT_SEPS:
        if not any(sep in x for x, _ in xs):
            continue
        nparts = len(xs[0][0].split(sep))
        for idx in list(range(nparts)) + [-1]:
            ok = True
            for x, y in xs:
                parts = x.split(sep)
                try:
                    v = parts[idx]
                except IndexError:
                    v = ""
                if v != y:
                    ok = False
                    break
            if ok:
                return {"kind": "split", "col": c, "sep": sep, "index": idx}
    return None


def fit_combine(c1, c2, pairs):
    sep = None
    for row, y in pairs:
        s1, s2 = stringish(row.get(c1)), stringish(row.get(c2))
        if s1 is None or s2 is None or not isinstance(y, str):
            return None
        if sep is None:
            if len(y) < len(s1) + len(s2) or not y.startswith(s1) \
                    or not y.endswith(s2):
                return None
            sep = y[len(s1):len(y) - len(s2)]
        elif s1 + sep + s2 != y:
            return None
    if sep is None:
        return None
    return {"kind": "combine", "cols": [c1, c2], "sep": sep}


def fit_const(pairs):
    if not pairs:
        return None
    v = pairs[0][1]
    for _, y in pairs:
        if not same(v, y) or type(v) is not type(y):
            return None
    return {"kind": "const", "value": v}


def ordered_cols(oc, cols):
    return ([oc] if oc in cols else []) + [c for c in cols if c != oc]


def candidate_fits(oc, cols, pairs, single=False):
    """Yield (strength, fit) in priority order."""
    order = ordered_cols(oc, cols)
    for c in order:
        f = fit_col(c, "id", pairs)
        if f:
            yield 4, f
    for op in STR_OPS[1:]:
        for c in order:
            f = fit_col(c, op, pairs)
            if f:
                yield 3, f
    for c in order:
        f = fit_linear(c, pairs, single=single)
        if f:
            yield 1, f
    for op in AFFIX_OPS:
        for c in order:
            f = fit_affix(c, op, pairs)
            if f:
                yield 2, f
    for c in order:
        f = fit_split(c, pairs)
        if f:
            yield 2, f
    for c1 in cols:
        for c2 in cols:
            if c1 != c2:
                f = fit_combine(c1, c2, pairs)
                if f:
                    yield 2, f
    f = fit_const(pairs)
    if f:
        yield 0, f


def pair_score(in_row, out_row, out_cols, in_cols):
    score = 0
    for oc in out_cols:
        if oc not in out_row:
            continue
        pairs = [(in_row, out_row[oc])]
        best = 0
        for strength, _ in candidate_fits(oc, in_cols, pairs, single=True):
            best = strength
            break
        score += best
    return score


def align(in_rows, out_rows, in_cols, out_cols):
    n, m = len(in_rows), len(out_rows)
    if m == n:
        return list(range(n))
    if m > n:
        raise SystemExit("output sample has more rows than input sample")
    if m == 0:
        return []
    NEG = float("-inf")
    scores = {}

    def sc(j, i):
        key = (j, i)
        if key not in scores:
            scores[key] = pair_score(in_rows[i], out_rows[j], out_cols, in_cols)
        return scores[key]

    # dp[j][i]: best score matching first j outputs using first i inputs
    dp = [[NEG] * (n + 1) for _ in range(m + 1)]
    for i in range(n + 1):
        dp[0][i] = 0
    for j in range(1, m + 1):
        for i in range(j, n + 1):
            best = dp[j][i - 1]
            if dp[j - 1][i - 1] != NEG:
                cand = dp[j - 1][i - 1] + sc(j - 1, i - 1)
                if cand > best:
                    best = cand
            dp[j][i] = best
    # backtrack
    res = [0] * m
    j, i = m, n
    while j > 0:
        if dp[j][i] == dp[j][i - 1] and i - 1 >= j:
            i -= 1
            continue
        res[j - 1] = i - 1
        j -= 1
        i -= 1
    return res


def infer_columns(in_rows, out_rows, in_cols, out_cols, mapping):
    specs = []
    for oc in out_cols:
        pairs = [(in_rows[i], out_rows[j][oc])
                 for j, i in enumerate(mapping) if oc in out_rows[j]]
        fit = None
        const = None
        for strength, f in candidate_fits(oc, in_cols, pairs):
            if strength == 0:
                const = f
                break
            fit = f
            break
        if fit is None and len(pairs) == len(mapping):
            ys = [out_rows[j][oc] for j in range(len(mapping))]
            fit = fit_stateful(oc, in_rows, in_cols, mapping, ys)
        if fit is None:
            fit = const
        if fit is None:
            if oc in in_cols:
                fit = {"kind": "col", "col": oc, "op": "id"}
            else:
                fit = {"kind": "const", "value": pairs[0][1] if pairs else None}
        specs.append({"name": oc, "fn": fit})
    return specs


# ---------------------------------------------------------------------------
# Stateful column inference (simulated with the runtime's own step functions)
# ---------------------------------------------------------------------------

_RT = None


def runtime():
    global _RT
    if _RT is None:
        ns = {"SPEC": {"format": "csv", "filter": None, "columns": []},
              "_json": json, "__name__": "dynbuf_runtime"}
        exec(compile(read_template("runtime.py"), "runtime.py", "exec"), ns)
        _RT = ns
    return _RT


def simulate(fn, rows):
    rt = runtime()
    st = rt["_init_state"](fn)
    return [rt["_step"](fn, st, r) for r in rows]


def out_equal(a, b):
    if same(a, b) and type(a) is type(b):
        return True
    if isinstance(a, bool) or isinstance(b, bool):
        return False
    if isinstance(a, str) != isinstance(b, str):
        return False
    x, y = to_num(a), to_num(b)
    if x is None or y is None:
        return False
    return abs(x - y) <= 1e-6 * max(1.0, abs(y))


def scopes(in_rows, mapping):
    res = [("all", in_rows, list(mapping))]
    if len(mapping) != len(in_rows):
        res.append(("kept", [in_rows[i] for i in mapping],
                    list(range(len(mapping)))))
    return res


def verify(fn, rows, idxs, ys):
    vals = simulate(fn, rows)
    return all(out_equal(vals[i], y) for i, y in zip(idxs, ys))


def column_kinds(rows, cols):
    """Return (unique, monotonic) flags per column."""
    info = {}
    for c in cols:
        vals = [r.get(c) for r in rows]
        seen = []
        for v in vals:
            if not any(same(v, x) and type(v) is type(x) for x in seen):
                seen.append(v)
        unique = len(seen) == len(vals) and len(vals) > 2
        nums = [to_num(v) for v in vals]
        mono = unique and all(x is not None for x in nums) and (
            all(a < b for a, b in zip(nums, nums[1:]))
            or all(a > b for a, b in zip(nums, nums[1:])))
        info[c] = (unique, mono)
    return info


def state_atoms(rows, cols):
    """Predicate atoms suitable for stateful decisions (no identifier keys)."""
    info = column_kinds(rows, cols)
    res = []
    for a, pen in gen_atoms(rows, cols):
        unique, mono = info[a["col"]]
        if a["num"]:
            if mono:
                continue
        elif unique:
            continue
        res.append(a)
    return res


def numeric_out_mode(ys):
    if all(isinstance(y, str) for y in ys):
        return "str" if all(to_num(y) is not None for y in ys) else None
    if all(is_num(y) for y in ys):
        return "int" if all(isinstance(y, int) for y in ys) else "float"
    return None


def fit_agg(in_rows, in_cols, mapping, ys, mode):
    yn = [to_num(y) for y in ys]
    srcs = [{"one": True}]
    for c in in_cols:
        if all(to_num(r.get(c)) is not None for r in in_rows):
            srcs.append({"col": c})
    for a in state_atoms(in_rows, in_cols):
        srcs.append({"atom": a})
    rt = runtime()
    for scope, rows, idxs in scopes(in_rows, mapping):
        n = len(rows)
        windows = [None] + list(range(1, min(64, n - 1) + 1))
        series = []
        for src in srcs:
            xs = [rt["_src_val"](src, r) for r in rows]
            pre = [0]
            for x in xs:
                pre.append(pre[-1] + x)
            series.append((src, pre))
        for w in windows:
            for src, pre in series:
                for mean in (False, True):
                    if mean and "one" in src:
                        continue
                    pts = []
                    for i, y in zip(idxs, yn):
                        lo = 0 if w is None else max(0, i + 1 - w)
                        v = pre[i + 1] - pre[lo]
                        if mean:
                            v = v / (i + 1 - lo)
                        pts.append((v, y))
                    x1, y1 = pts[0]
                    other = next(((x, y) for x, y in pts[1:]
                                  if abs(x - x1) > 1e-12), None)
                    if other is None:
                        continue
                    x2, y2 = other
                    a = clean_number((y2 - y1) / (x2 - x1))
                    b = clean_number(y1 - a * x1)
                    if a == 0:
                        continue
                    ok = all(abs(a * x + b - y) <= 1e-6 * max(1.0, abs(y))
                             for x, y in pts)
                    if not ok:
                        continue
                    fn = {"kind": "agg", "src": src, "window": w, "mean": mean,
                          "a": a, "b": b, "out": mode, "scope": scope}
                    if verify(fn, rows, idxs, ys):
                        return fn
    return None


def fit_counter(in_rows, in_cols, mapping, ys, mode):
    yn = [to_num(y) for y in ys]
    diffs = [b - a for a, b in zip(yn, yn[1:])]
    steps = sorted(set(clean_number(d) for d in diffs if abs(d) > 1e-12))
    if len(steps) != 1:
        return None
    step = steps[0]
    conds = [{"t": "change", "col": c} for c in in_cols]
    atoms = state_atoms(in_rows, in_cols)
    for t in ("flip", "rise", "when"):
        conds += [{"t": t, "atom": a} for a in atoms]
    for scope, rows, idxs in scopes(in_rows, mapping):
        for cond in conds:
            base = {"kind": "counter", "cond": cond, "start": 0, "step": step,
                    "out": "num", "scope": scope}
            vals = simulate(base, rows)
            off = clean_number(yn[0] - vals[idxs[0]])
            fn = dict(base, start=off, out=mode)
            if verify(fn, rows, idxs, ys):
                return fn
    return None


def fit_fsm(in_rows, in_cols, mapping, ys):
    labels = []
    for y in ys:
        if isinstance(y, (dict, list)) or y is None:
            return None
        if not any(same(y, l) and type(y) is type(l) for l in labels):
            labels.append(y)
    if not 2 <= len(labels) <= 16:
        return None
    seq = [in_rows[i] for i in mapping]
    atoms = state_atoms(in_rows, in_cols)
    rt = runtime()
    rules = []
    for lab in labels:
        to = [k for k in range(1, len(ys)) if same(ys[k], lab)
              and not same(ys[k - 1], lab)]
        if not to:
            continue
        others = [k for k in range(len(ys)) if not same(ys[k], lab)]
        found = None
        for a in atoms:
            if all(rt["_atom"](a, seq[k]) for k in to) and \
                    not any(rt["_atom"](a, seq[k]) for k in others):
                found = a
                break
        if found is None:
            return None
        rules.append([found, lab])
    for scope, rows, idxs in scopes(in_rows, mapping):
        fn = {"kind": "fsm", "rules": rules, "init": ys[0], "scope": scope}
        if verify(fn, rows, idxs, ys):
            return fn
    return None


def fit_stateful(oc, in_rows, in_cols, mapping, ys):
    if len(ys) < 2:
        return None
    mode = numeric_out_mode(ys)
    if mode is not None:
        fn = fit_agg(in_rows, in_cols, mapping, ys, mode)
        if fn is None:
            fn = fit_counter(in_rows, in_cols, mapping, ys, mode)
        if fn is not None:
            return fn
    return fit_fsm(in_rows, in_cols, mapping, ys)


# ---------------------------------------------------------------------------
# Filter inference
# ---------------------------------------------------------------------------

def eval_atom(atom, row):
    v = row.get(atom["col"])
    op, t = atom["op"], atom["value"]
    if atom["num"]:
        x = to_num(v)
        if x is None:
            return False
        if op == ">=":
            return x >= t
        if op == "<=":
            return x <= t
        if op == ">":
            return x > t
        if op == "<":
            return x < t
        if op == "==":
            return x == t
        return x != t
    eq = same(v, t)
    return eq if op == "==" else not eq


def gen_atoms(in_rows, in_cols):
    atoms = []
    for c in in_cols:
        vals = [r.get(c) for r in in_rows]
        seen = []
        for v in vals:
            if not any(same(v, s) and type(v) is type(s) for s in seen):
                seen.append(v)
        unique = len(seen) == len(vals) and len(vals) > 2
        nums_all = [to_num(v) for v in vals]
        monotonic = unique and all(x is not None for x in nums_all) and (
            all(a < b for a, b in zip(nums_all, nums_all[1:]))
            or all(a > b for a, b in zip(nums_all, nums_all[1:])))
        # identifier-like columns (unique, monotonic) are poor filter keys
        pen = 3 if monotonic else (1 if unique else 0)
        num_pen = pen if monotonic else 0
        for v in seen:
            atoms.append(({"col": c, "op": "==", "value": v, "num": False}, pen))
        nums = []
        numeric = True
        for v in vals:
            if v is None or v == "":
                continue
            x = to_num(v)
            if x is None:
                numeric = False
                break
            nums.append(clean_number(x) if isinstance(x, float) else x)
        if numeric and nums:
            ts = sorted(set(nums))
            for op in (">=", "<="):
                for t in ts:
                    atoms.append(({"col": c, "op": op, "value": t, "num": True},
                                  num_pen))
            for op in (">", "<"):
                for t in ts:
                    atoms.append(({"col": c, "op": op, "value": t, "num": True},
                                  num_pen + 1))
        for v in seen:
            atoms.append(({"col": c, "op": "!=", "value": v, "num": False}, pen + 2))
    return atoms


def build_conjunction(atoms, truth, kept, dropped, seed_rows):
    """Greedy conjunction true on all seed_rows, false on all dropped."""
    remaining = set(dropped)
    chosen = []
    usable = [k for k in range(len(atoms))
              if all(truth[k][r] for r in seed_rows)]
    while remaining:
        best = None
        for k in usable:
            elim = sum(1 for r in remaining if not truth[k][r])
            if elim == 0:
                continue
            cover = sum(1 for r in kept if truth[k][r])
            key = (-elim, atoms[k][1], -cover, k)
            if best is None or key < best[0]:
                best = (key, k)
        if best is None:
            return None
        k = best[1]
        chosen.append(k)
        remaining = {r for r in remaining if truth[k][r]}
    return chosen


def neighbor_atoms(in_rows, in_cols):
    atoms = []
    for c in in_cols:
        for rel in ("ne_prev", "eq_prev", "ne_next", "eq_next"):
            atoms.append(({"rel": rel, "col": c}, 2))
    atoms.append(({"rel": "has_prev"}, 3))
    atoms.append(({"rel": "has_next"}, 3))
    for a, pen in gen_atoms(in_rows, in_cols):
        if a["num"]:
            continue
        for rel in ("next", "prev"):
            atoms.append(({"rel": rel, "atom": a}, pen + 3))
    return atoms


def infer_filter(in_rows, in_cols, mapping):
    kept = sorted(set(mapping))
    dropped = [i for i in range(len(in_rows)) if i not in set(kept)]
    if not dropped:
        return None
    rt = runtime()
    n = len(in_rows)

    def truth_of(atoms):
        return [[rt["_cond"](a, in_rows[i - 1] if i > 0 else None, in_rows[i],
                             in_rows[i + 1] if i + 1 < n else None)
                 for i in range(n)] for a, _ in atoms]

    def cost(atoms, term_lists):
        return sum(1 + atoms[k][1] for t in term_lists for k in t)

    row_atoms = gen_atoms(in_rows, in_cols)
    row_truth = truth_of(row_atoms)
    all_atoms = row_atoms + neighbor_atoms(in_rows, in_cols)
    all_truth = row_truth + truth_of(all_atoms[len(row_atoms):])

    cands = []
    conj = build_conjunction(row_atoms, row_truth, kept, dropped, kept)
    if conj is not None:
        cands.append((cost(row_atoms, [conj]), 0, row_atoms, [conj]))
    dnf = infer_dnf(row_atoms, row_truth, kept, dropped)
    if dnf:
        cands.append((cost(row_atoms, dnf), 1, row_atoms, dnf))
    conj = build_conjunction(all_atoms, all_truth, kept, dropped, kept)
    if conj is not None:
        cands.append((cost(all_atoms, [conj]), 2, all_atoms, [conj]))
    if not cands:
        return None
    _, _, atoms, terms = min(cands, key=lambda c: (c[0], c[1]))
    return [[atoms[k][0] for k in t] for t in terms]


def infer_dnf(atoms, truth, kept, dropped):
    terms = []
    uncovered = list(kept)
    while uncovered:
        seed = uncovered[0]
        conj = build_conjunction(atoms, truth, uncovered, dropped, [seed])
        if conj is None:
            uncovered = uncovered[1:]
            continue
        terms.append(conj)
        uncovered = [r for r in uncovered
                     if not all(truth[k][r] for k in conj)]
    return terms or None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def find_sample(sample_dir):
    for ext in EXTS:
        ip = os.path.join(sample_dir, "input." + ext)
        op = os.path.join(sample_dir, "output." + ext)
        if os.path.isfile(ip) and os.path.isfile(op):
            return ext, ip, op
    raise SystemExit("sample directory must contain input.{ext} and output.{ext}")


def infer_spec(sample_dir):
    fmt, ip, op = find_sample(sample_dir)
    in_cols, in_rows = load_rows(ip, fmt)
    out_cols, out_rows = load_rows(op, fmt)
    mapping = align(in_rows, out_rows, in_cols, out_cols)
    columns = infer_columns(in_rows, out_rows, in_cols, out_cols, mapping)
    filt = infer_filter(in_rows, in_cols, mapping)
    return {"format": fmt, "input_columns": in_cols, "filter": filt,
            "columns": columns}


def read_template(name):
    with open(os.path.join(TEMPLATES, name), encoding="utf-8") as f:
        return f.read()


def write_file(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def c_string_body(text):
    """Escape an ASCII string for use inside a C++/Rust double-quoted literal."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def write_cpp(outdir, module, spec_json):
    base = os.path.join(outdir, module)
    write_file(os.path.join(base, "dynamic_preprocessor.h"),
               read_template("runtime.h").replace("@MODULE@", module))
    src = read_template("runtime.cpp").replace("@MODULE@", module)
    src = src.replace("@SPEC@", c_string_body(spec_json))
    write_file(os.path.join(base, "dynamic_preprocessor.cpp"),
               "// Generated by dynamic_buffer.py -- do not edit.\n" + src)


def write_rust(outdir, module, spec_json):
    base = os.path.join(outdir, module)
    write_file(os.path.join(base, "Cargo.toml"),
               "[package]\nname = \"%s\"\nversion = \"0.1.0\"\n"
               "edition = \"2021\"\n\n[lib]\nname = \"%s\"\npath = \"src/lib.rs\"\n\n"
               "[dependencies]\n\n[workspace]\n" % (module, module))
    src = read_template("runtime.rs").replace("@SPEC@", c_string_body(spec_json))
    write_file(os.path.join(base, "src", "lib.rs"),
               "// Generated by dynamic_buffer.py -- do not edit.\n" + src)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("module")
    p.add_argument("--output", required=True)
    p.add_argument("--sample", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--python", action="store_true")
    g.add_argument("--javascript", action="store_true")
    g.add_argument("--cpp", action="store_true")
    g.add_argument("--rust", action="store_true")
    args = p.parse_args(argv)
    if (args.cpp or args.rust) and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$",
                                                 args.module):
        p.error("module name must be a valid C++/Rust identifier")

    spec = infer_spec(args.sample)
    spec_json = json.dumps(spec, sort_keys=True, ensure_ascii=True)
    if args.cpp:
        write_cpp(args.output, args.module, spec_json)
    elif args.rust:
        write_rust(args.output, args.module, spec_json)
    elif args.python:
        code = ("# Generated by dynamic_buffer.py -- do not edit.\n"
                "import json as _json\n\n"
                "SPEC = _json.loads(%r)\n\n" % spec_json) + read_template("runtime.py")
        write_file(os.path.join(args.output, args.module, "__init__.py"), code)
    else:
        code = ("// Generated by dynamic_buffer.py -- do not edit.\n"
                "\"use strict\";\n"
                "const SPEC = %s;\n\n" % spec_json) + read_template("runtime.js")
        write_file(os.path.join(args.output, args.module, "index.js"), code)
        write_file(os.path.join(args.output, args.module + ".js"),
                   "\"use strict\";\nmodule.exports = require(\"./%s/index.js\");\n"
                   % args.module)
    return 0


if __name__ == "__main__":
    sys.exit(main())
