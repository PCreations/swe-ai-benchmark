#!/usr/bin/env python3
"""Code generator: infer a row-wise transformation from a sample input/output
pair and emit a streaming ``DynamicPreprocessor`` module (Python, JavaScript, C++ or Rust)."""
import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FORMATS = ("csv", "tsv", "jsonl", "json")
STR_OP_CHOICES = [[], ["strip"], ["lower"], ["upper"], ["strip", "lower"], ["strip", "upper"]]
SPLIT_SEPS = [" ", ",", ";", "|", "-", "_", "/", ":", ".", "\t", "@", "#", "=", "+"]

_NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
_INT_RE = re.compile(r"^[+-]?\d+$")


# ---------------------------------------------------------------------------
# value helpers (must mirror the runtime semantics)
# ---------------------------------------------------------------------------
def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return v
    if isinstance(v, str):
        s = v.strip()
        if _NUM_RE.match(s):
            return int(s) if _INT_RE.match(s) else float(s)
    return None


def to_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def same(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if a is None or b is None:
        return a is None and b is None
    if is_num(a) and is_num(b):
        return a == b
    return type(a) is type(b) and a == b


def str_ops(s, ops):
    for op in ops:
        if op == "strip":
            s = s.strip()
        elif op == "lower":
            s = s.lower()
        elif op == "upper":
            s = s.upper()
    return s


def vkey(v):
    """Hashable, type-aware key for a primitive value."""
    if v is None:
        return ("n",)
    if isinstance(v, bool):
        return ("b", v)
    if is_num(v):
        return ("f", float(v))
    return ("s", str(v))


# ---------------------------------------------------------------------------
# reading samples
# ---------------------------------------------------------------------------
def parse_delim(line, sep):
    out = []
    i, n = 0, len(line)
    while True:
        if i < n and line[i] == '"':
            i += 1
            buf = []
            while i < n:
                ch = line[i]
                if ch == '"':
                    if i + 1 < n and line[i + 1] == '"':
                        buf.append('"')
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(ch)
                i += 1
            while i < n and line[i] != sep:
                buf.append(line[i])
                i += 1
            out.append("".join(buf))
        else:
            j = line.find(sep, i)
            if j < 0:
                j = n
            out.append(line[i:j])
            i = j
        if i >= n:
            break
        i += 1
        if i == n:
            out.append("")
            break
    return out


def load(path, fmt):
    text = Path(path).read_text(encoding="utf-8-sig")
    if fmt in ("csv", "tsv"):
        sep = "," if fmt == "csv" else "\t"
        lines = [ln.rstrip("\r") for ln in text.split("\n")]
        header = None
        rows = []
        for ln in lines:
            if header is None:
                if not ln.strip():
                    continue
                header = parse_delim(ln, sep)
                continue
            if not ln.strip():
                continue
            vals = parse_delim(ln, sep)
            rows.append({h: (vals[i] if i < len(vals) else "") for i, h in enumerate(header)})
        return (header or []), rows
    if fmt == "jsonl":
        rows = [json.loads(ln) for ln in text.split("\n") if ln.strip()]
    else:
        data = json.loads(text) if text.strip() else []
        rows = data if isinstance(data, list) else [data]
    rows = [r for r in rows if isinstance(r, dict)]
    cols = {}
    for r in rows:
        for k in r:
            cols.setdefault(k, None)
    return list(cols), rows


# ---------------------------------------------------------------------------
# alignment of output rows to input rows (output is a subsequence)
# ---------------------------------------------------------------------------
def norm(v):
    return to_str(v).strip().lower()


def pair_score(inrow_vals, outrow, out_cols):
    total = 0
    for c in out_cols:
        v = outrow.get(c)
        nv = norm(v)
        best = 0
        for iv, inv in inrow_vals:
            if same(iv, v):
                best = 3
                break
            if inv == nv:
                best = max(best, 2)
            elif len(nv) >= 2 and len(inv) >= 2 and (inv in nv or nv in inv):
                best = max(best, 1)
        total += best
    return total


def align(inp, out, in_cols, out_cols):
    n, m = len(inp), len(out)
    if m == n:
        return list(range(n))
    if m > n or m == 0:
        return list(range(min(m, n)))
    vals = [[(r.get(c), norm(r.get(c))) for c in in_cols] for r in inp]
    slack = n - m
    NEG = float("-inf")
    # dp[j][i]: best score matching first j outputs within first i inputs
    dp = [[NEG] * (n + 1) for _ in range(m + 1)]
    for i in range(n + 1):
        dp[0][i] = 0
    for j in range(1, m + 1):
        for i in range(j, min(n, j + slack) + 1):
            skip = dp[j][i - 1] if i - 1 >= j else NEG
            take = dp[j - 1][i - 1] + pair_score(vals[i - 1], out[j - 1], out_cols)
            dp[j][i] = take if take >= skip else skip
    res = [0] * m
    j, i = m, n
    while j > 0:
        if i - 1 >= j and dp[j][i] == dp[j][i - 1]:
            i -= 1
            continue
        res[j - 1] = i - 1
        j -= 1
        i -= 1
    return res


# ---------------------------------------------------------------------------
# column transformation inference
# ---------------------------------------------------------------------------
def clean_num(v):
    r = round(v, 10)
    if abs(r - round(r)) < 1e-9:
        return int(round(r))
    return r


def infer_linear(xs, ys):
    pts = [(to_num(x), to_num(y)) for x, y in zip(xs, ys)]
    if any(x is None or y is None for x, y in pts):
        return None
    lo = min(pts, key=lambda p: p[0])
    hi = max(pts, key=lambda p: p[0])
    if hi[0] == lo[0]:
        return None
    a = (hi[1] - lo[1]) / (hi[0] - lo[0])
    b = lo[1] - a * lo[0]
    a, b = clean_num(a), clean_num(b)
    if a == 0:
        return None
    for x, y in pts:
        if abs(a * x + b - y) > 1e-6 * max(1.0, abs(y)):
            return None
    return a, b


def infer_column(name, pairs, in_cols, fmt):
    """pairs: list of (input_row, output_value). Returns a transform spec."""
    as_str = fmt in ("csv", "tsv")
    outs = [o for _, o in pairs]
    order = ([name] if name in in_cols else []) + [c for c in in_cols if c != name]

    def col_vals(c):
        return [r.get(c) for r, _ in pairs]

    if not pairs:
        if name in in_cols:
            return {"kind": "copy", "src": name}
        return {"kind": "const", "value": None}
    res = _infer_column(name, pairs, in_cols, fmt, outs, order, col_vals, as_str)
    return res


def infer_column_exact(name, pairs, in_cols, fmt):
    """Like infer_column but returns (spec, exact) where exact tells whether
    the spec reproduces every sample value."""
    spec = infer_column(name, pairs, in_cols, fmt)
    return spec, bool(pairs) and not spec.pop("_inexact", False)


def _infer_column(name, pairs, in_cols, fmt, outs, order, col_vals, as_str):

    # 1. identity / rename / copy
    for c in order:
        if all(same(a, b) for a, b in zip(col_vals(c), outs)):
            return {"kind": "copy", "src": c}
    # 2. string cleanup
    if all(isinstance(o, str) for o in outs):
        for c in order:
            xs = col_vals(c)
            if not all(isinstance(x, str) for x in xs):
                continue
            for ops in STR_OP_CHOICES[1:]:
                if all(str_ops(x, ops) == o for x, o in zip(xs, outs)):
                    return {"kind": "str", "src": c, "ops": ops, "prefix": "", "suffix": ""}
    # 3. numeric linear transform
    if all(to_num(o) is not None for o in outs) and (as_str or all(is_num(o) for o in outs)):
        for c in order:
            xs = col_vals(c)
            if not as_str and not all(is_num(x) for x in xs):
                continue
            fit = infer_linear(xs, outs)
            if fit:
                if as_str:
                    int_out = all(_INT_RE.match(o.strip()) for o in outs)
                else:
                    int_out = all(isinstance(o, int) and not isinstance(o, bool) for o in outs)
                return {"kind": "linear", "src": c, "a": fit[0], "b": fit[1],
                        "int_out": bool(int_out), "as_str": as_str}
    # 4. constant column
    first = outs[0]
    if all(same(first, o) for o in outs) and (len(outs) > 1 or name not in in_cols):
        return {"kind": "const", "value": first}
    if all(isinstance(o, str) for o in outs):
        # 5. prefix / suffix
        for c in order:
            xs = [to_str(x) for x in col_vals(c)]
            for ops in STR_OP_CHOICES:
                fx = [str_ops(x, ops) for x in xs]
                if not any(fx):
                    continue
                f0, o0 = fx[0], outs[0]
                cands = []
                if f0:
                    start = o0.find(f0)
                    while start >= 0:
                        cands.append((o0[:start], o0[start + len(f0):]))
                        start = o0.find(f0, start + 1)
                else:
                    cands = [(o0[:k], o0[k:]) for k in range(len(o0) + 1)]
                for p, s in cands:
                    if all(p + f + s == o for f, o in zip(fx, outs)):
                        return {"kind": "str", "src": c, "ops": ops, "prefix": p, "suffix": s}
        # 6. split
        for c in order:
            xs = [to_str(x) for x in col_vals(c)]
            for sep in SPLIT_SEPS:
                if not all(sep in x for x in xs):
                    continue
                parts = [x.split(sep) for x in xs]
                maxn = max(len(p) for p in parts)
                for ops in ([], ["strip"]):
                    for idx in list(range(maxn)) + [-k for k in range(1, maxn + 1)]:
                        ok = True
                        for p, o in zip(parts, outs):
                            ii = idx + len(p) if idx < 0 else idx
                            if not (0 <= ii < len(p)) or str_ops(p[ii], ops) != o:
                                ok = False
                                break
                        if ok:
                            return {"kind": "split", "src": c, "sep": sep, "index": idx, "ops": ops}
        # 7. combine two columns
        for a in in_cols:
            for b in in_cols:
                if a == b:
                    continue
                av = [to_str(x) for x in col_vals(a)]
                bv = [to_str(x) for x in col_vals(b)]
                sep = None
                ok = True
                for x, y, o in zip(av, bv, outs):
                    if not (o.startswith(x) and o.endswith(y) and len(o) >= len(x) + len(y)):
                        ok = False
                        break
                    s = o[len(x):len(o) - len(y)]
                    if sep is None:
                        sep = s
                    elif s != sep:
                        ok = False
                        break
                if ok and sep is not None and any(av) and any(bv):
                    return {"kind": "concat", "srcs": [a, b], "sep": sep}
    if all(same(first, o) for o in outs):
        return {"kind": "const", "value": first}
    if name in in_cols:
        return {"kind": "copy", "src": name, "_inexact": True}
    return {"kind": "const", "value": first, "_inexact": True}


# ---------------------------------------------------------------------------
# filter inference
# ---------------------------------------------------------------------------
def sig_digits(v):
    s = repr(float(v)) if isinstance(v, float) else str(abs(int(v)))
    s = s.lstrip("-")
    if "e" in s or "E" in s:
        return 20
    s = s.replace(".", "").lstrip("0").rstrip("0")
    return len(s)


def eval_atom(a, row, fmt):
    v = row.get(a["col"])
    cmp = a["cmp"]
    if a["num"]:
        x = to_num(v) if fmt in ("csv", "tsv") else (v if is_num(v) else None)
        if x is None:
            return False
        c = a["value"]
        return {"<": x < c, "<=": x <= c, ">": x > c, ">=": x >= c,
                "==": x == c, "!=": x != c}[cmp]
    eq = same(v, a["value"])
    return eq if cmp == "==" else not eq


def build_atoms(inp, in_cols, fmt):
    atoms = []
    for ci, c in enumerate(in_cols):
        vals = [r.get(c) for r in inp]
        counts = {}
        firsts = {}
        for v in vals:
            k = vkey(v)
            counts[k] = counts.get(k, 0) + 1
            firsts.setdefault(k, v)
        if fmt in ("csv", "tsv"):
            nonempty = [v for v in vals if isinstance(v, str) and v.strip()]
            numeric = bool(nonempty) and all(to_num(v) is not None for v in nonempty)
            nums = [to_num(v) for v in nonempty] if numeric else []
        else:
            nn = [v for v in vals if v is not None]
            numeric = bool(nn) and all(is_num(v) for v in nn)
            nums = nn if numeric else []
        distinct = len(counts)
        for k, v in firsts.items():
            if numeric and v is not None and not (isinstance(v, str) and not v.strip()):
                continue  # numeric values handled below
            once = counts[k] == 1 and distinct > 2
            base = 0
            if isinstance(v, str):
                base = 4 if once else 0
            elif v is None:
                base = 1
            for cmp, extra in (("==", 0), ("!=", 1)):
                atoms.append({"op": "atom", "col": c, "cmp": cmp, "value": v, "num": False,
                              "_pen": (base + extra, 0, ci, 0)})
        if numeric:
            uniq = sorted({float(x): x for x in nums}.items())
            for _, x in uniq:
                x = clean_num(x) if isinstance(x, float) else x
                rd = sig_digits(x)
                for oi, cmp in enumerate(("<", "<=", ">", ">=")):
                    atoms.append({"op": "atom", "col": c, "cmp": cmp, "value": x, "num": True,
                                  "_pen": (0, rd, ci, oi)})
                cnt = sum(1 for y in nums if y == x)
                for cmp, p in (("==", 3), ("!=", 4)):
                    atoms.append({"op": "atom", "col": c, "cmp": cmp, "value": x, "num": True,
                                  "_pen": (p + (2 if cnt == 1 else 0), rd, ci, 4)})
    return atoms


NEIGHBOR_PEN = 3


def neighbor_atoms(inp, in_cols, fmt):
    """Atoms looking at the previous / next input row (one-step neighbors)."""
    own = build_atoms(inp, in_cols, fmt)
    atoms = []
    for ci, c in enumerate(in_cols):
        for at in (-1, 1):
            for cmp, extra in (("!=", 0), ("==", 0)):
                atoms.append({"op": "samecol", "col": c, "at": at, "cmp": cmp,
                              "_pen": (1 + extra, 0, ci, 0)})
    for at in (-1, 1):
        for a in own:
            b = dict(a)
            b["at"] = at
            p = a["_pen"]
            b["_pen"] = (p[0] + NEIGHBOR_PEN,) + tuple(p[1:])
            atoms.append(b)
    return atoms


def eval_ctx(a, rows, i, fmt):
    """Evaluate an atom for row i, possibly looking at a neighbor row."""
    at = a.get("at", 0)
    j = i + at
    has = 0 <= j < len(rows)
    if a["op"] == "samecol":
        eq = has and same(rows[i].get(a["col"]), rows[j].get(a["col"]))
        return eq if a["cmp"] == "==" else not eq
    return eval_atom(a, rows[j] if has else {}, fmt)


def popcount(x):
    return bin(x).count("1")


def greedy_cover(cands, target):
    """Pick atoms (mask, pen, atom) covering bits in target."""
    chosen = []
    remaining = target
    while remaining:
        best = None
        for mask, pen, a in cands:
            gain = popcount(mask & remaining)
            if gain == 0:
                continue
            key = (-gain, pen)
            if best is None or key < best[0]:
                best = (key, mask, a)
        if best is None:
            return None
        chosen.append(best[2])
        remaining &= ~best[1]
    return chosen


def strip_atom(a):
    return {k: v for k, v in a.items() if not k.startswith("_")}


def infer_filter(inp, kept_idx, in_cols, fmt):
    n = len(inp)
    full = (1 << n) - 1
    keep = 0
    for i in kept_idx:
        keep |= 1 << i
    drop = full & ~keep
    if drop == 0:
        return {"op": "true"}
    if keep == 0:
        return {"op": "false"}
    uniq = {}
    for a in build_atoms(inp, in_cols, fmt) + neighbor_atoms(inp, in_cols, fmt):
        mask = 0
        for i in range(n):
            if eval_ctx(a, inp, i, fmt):
                mask |= 1 << i
        if mask in (0, full):
            continue
        prev = uniq.get(mask)
        if prev is None or a["_pen"] < prev["_pen"]:
            uniq[mask] = a
    items = sorted(((m, a["_pen"], a) for m, a in uniq.items()), key=lambda t: (t[1], t[0]))
    if keep in uniq:
        return strip_atom(uniq[keep])
    options = []
    # conjunction: atoms true on all kept rows, cover the dropped rows (by falsity)
    and_c = [(full & ~m, p, a) for m, p, a in items if m & keep == keep]
    chosen = greedy_cover(and_c, drop)
    if chosen:
        options.append((len(chosen), sum(a["_pen"][0] for a in chosen), 0,
                        {"op": "and", "args": [strip_atom(a) for a in chosen]}))
    # disjunction: atoms false on all dropped rows, cover kept rows
    or_c = [(m, p, a) for m, p, a in items if m & drop == 0]
    chosen = greedy_cover(or_c, keep)
    if chosen:
        options.append((len(chosen), sum(a["_pen"][0] for a in chosen), 1,
                        {"op": "or", "args": [strip_atom(a) for a in chosen]}))
    # DNF via sequential covering
    dnf = sequential_cover(items, keep, drop, full)
    if dnf:
        cnt = sum(len(t) for t in dnf)
        options.append((cnt, sum(a["_pen"][0] for t in dnf for a in t), 2,
                        {"op": "or", "args": [{"op": "and", "args": [strip_atom(a) for a in t]}
                                              for t in dnf]}))
    if not options:
        return {"op": "true"}
    options.sort(key=lambda o: o[:3])
    return options[0][3]


def sequential_cover(items, keep, drop, full):
    terms = []
    uncovered = keep
    for _ in range(64):
        if not uncovered:
            return terms
        cur = full
        term = []
        while cur & drop:
            best = None
            for m, p, a in items:
                nxt = cur & m
                if not (nxt & uncovered) or nxt == cur:
                    continue
                key = (popcount(nxt & drop) - popcount(nxt & uncovered), p)
                if best is None or key < best[0]:
                    best = (key, nxt, a)
            if best is None:
                return None
            cur = best[1]
            term.append(best[2])
            if len(term) > 16:
                return None
        terms.append(term)
        uncovered &= ~cur
    return None


# ---------------------------------------------------------------------------
# stateful (sequence-dependent) column inference
# ---------------------------------------------------------------------------
MAX_WINDOW = 64
MAX_STATES = 16


def _uniq_atoms(rows, in_cols, fmt):
    """Own-row atoms evaluated on rows, deduplicated by truth vector."""
    res = []
    seen = set()
    atoms = sorted(build_atoms(rows, in_cols, fmt), key=lambda a: a["_pen"])
    for a in atoms:
        vec = tuple(bool(eval_atom(a, r, fmt)) for r in rows)
        if all(vec) or not any(vec) or vec in seen:
            continue
        seen.add(vec)
        res.append((a, vec))
    return res


def source_seqs(rows, in_cols, fmt, atoms):
    """Candidate per-row numeric sources (spec, sequence) in preference order."""
    out = []
    seen = set()

    def add(spec, seq, ind):
        key = tuple(float(x) for x in seq)
        if key in seen:
            return
        seen.add(key)
        out.append((spec, list(seq), ind))

    n = len(rows)
    for c in in_cols:
        vals = [r.get(c) for r in rows]
        if fmt in ("csv", "tsv"):
            nums = [to_num(v) for v in vals]
        else:
            nums = [v if is_num(v) else None for v in vals]
        if all(x is not None for x in nums):
            add({"k": "col", "col": c}, nums, False)
    add({"k": "one"}, [1] * n, True)
    for a, vec in atoms:
        add({"k": "pred", "pred": strip_atom(a)}, [int(t) for t in vec], True)
    for c in in_cols:
        seq = [1] + [int(not same(rows[i].get(c), rows[i - 1].get(c))) for i in range(1, n)]
        add({"k": "change", "col": c}, seq, True)
    for a, vec in atoms:
        seq = [1] + [int(vec[i] != vec[i - 1]) for i in range(1, n)]
        add({"k": "pchange", "pred": strip_atom(a)}, seq, True)
    for a, vec in atoms:
        seq = [int(vec[0])] + [int(vec[i] and not vec[i - 1]) for i in range(1, n)]
        add({"k": "rise", "pred": strip_atom(a)}, seq, True)
    return out


def agg_seq(xs, agg, w):
    res = []
    if w == 0:
        s = 0
        for i, x in enumerate(xs):
            s += x
            res.append(s if agg == "sum" else s / (i + 1))
        return res
    pre = [0]
    for x in xs:
        pre.append(pre[-1] + x)
    for i in range(len(xs)):
        lo = max(0, i - w + 1)
        s = pre[i + 1] - pre[lo]
        res.append(s if agg == "sum" else s / (i + 1 - lo))
    return res


def fit_affine(xs, ys):
    """Fit ys = a*xs + b (a may be any nonzero constant)."""
    if len(set(xs)) < 2:
        return None
    return infer_linear(xs, ys)


def infer_agg(outs, rows, idx, in_cols, fmt, atoms):
    as_str = fmt in ("csv", "tsv")
    if not outs or not all(to_num(o) is not None for o in outs):
        return None
    if not as_str and not all(is_num(o) for o in outs):
        return None
    ys = [to_num(o) for o in outs]
    if as_str:
        int_out = all(_INT_RE.match(o.strip()) for o in outs)
    else:
        int_out = all(isinstance(o, int) and not isinstance(o, bool) for o in outs)
    srcs = source_seqs(rows, in_cols, fmt, atoms)
    n = len(rows)
    aggs = [("sum", 0), ("mean", 0)]
    for w in range(2, min(MAX_WINDOW, n - 1) + 1):
        aggs += [("sum", w), ("mean", w)]
    groups = [[t for t in srcs if not t[2]], [t for t in srcs if t[2]]]
    for group in groups:
        for agg, w in aggs:
            for spec, seq, _ind in group:
                full = agg_seq(seq, agg, w)
                fit = fit_affine([full[i] for i in idx], ys)
                if fit:
                    return {"kind": "agg", "agg": agg, "window": w, "source": spec,
                            "a": fit[0], "b": fit[1], "int_out": bool(int_out),
                            "as_str": as_str}
    return None


def find_pred(atoms, must_true, must_false):
    """Single atom (or small conjunction) true on must_true, false on must_false;
    prefers the predicate firing on the fewest rows."""
    best = None
    for a, vec in atoms:
        if all(vec[i] for i in must_true) and not any(vec[i] for i in must_false):
            key = (sum(vec), a["_pen"])
            if best is None or key < best[0]:
                best = (key, a)
    if best:
        return strip_atom(best[1])
    # conjunction: atoms true on must_true, greedily falsify must_false
    cands = [(a, vec) for a, vec in atoms if all(vec[i] for i in must_true)]
    remaining = set(must_false)
    chosen = []
    while remaining:
        pick = None
        for a, vec in cands:
            gain = sum(1 for i in remaining if not vec[i])
            if gain and (pick is None or (-gain, a["_pen"]) < pick[0]):
                pick = ((-gain, a["_pen"]), a, vec)
        if pick is None or len(chosen) >= 4:
            return None
        chosen.append(strip_atom(pick[1]))
        remaining = {i for i in remaining if pick[2][i]}
    return {"op": "and", "args": chosen}


def infer_fsm(outs, rows, in_cols, fmt, atoms):
    labels = []
    for o in outs:
        if not any(same(o, l) for l in labels):
            labels.append(o)
    if len(labels) < 2 or len(labels) > MAX_STATES or len(outs) != len(rows):
        return None
    rules = []
    for lab in labels:
        enter = [i for i in range(1, len(outs)) if same(outs[i], lab) and not same(outs[i - 1], lab)]
        other = [i for i in range(len(outs)) if not same(outs[i], lab)]
        if not enter:
            continue
        p = find_pred(atoms, enter, other)
        if p is None:
            return None
        rules.append([p, lab])
    return {"kind": "fsm", "init": outs[0], "rules": rules}


# ---------------------------------------------------------------------------
# window / partition / ranking inference ("win" columns)
# ---------------------------------------------------------------------------
UNB = -1
WIN_MAX_LR = 8
MAX_RESET_ATOMS = 4


def reset_hit(resets, row, last, fmt):
    """Mirror of the runtime reset evaluation (last = previous row of partition)."""
    for r in resets:
        k = r["t"]
        if k == "pred":
            if eval_atom(r["p"], row, fmt):
                return True
        elif k == "change":
            if any(not same(row.get(c), last.get(c)) for c in r["cols"]):
                return True
        elif k == "gap":
            a, b = to_num(row.get(r["col"])), to_num(last.get(r["col"]))
            if a is None or b is None:
                continue
            d = a - b
            if r["abs"]:
                d = abs(d)
            if (d >= r["value"]) if r["cmp"] == ">=" else (d > r["value"]):
                return True
    return False


def segment(rows, part, resets, fmt):
    """Split rows into segments (per partition, cut at resets).
    Returns (segs, info) with info[i] = (segment index, position, segment number)."""
    parts = {}
    segs, info = [], []
    for i, r in enumerate(rows):
        k = tuple(vkey(r.get(c)) for c in part)
        st = parts.get(k)
        if st is None or reset_hit(resets, r, st[1], fmt):
            segs.append([])
            st = [1 if st is None else st[0] + 1, r, len(segs) - 1]
            parts[k] = st
        else:
            st[1] = r
        seg = segs[st[2]]
        info.append((st[2], len(seg), st[0]))
        seg.append(i)
    return segs, info


def win_eval(fn, L, R, desc, xs, segs, info, i):
    si, p, sid = info[i]
    if fn == "segid":
        return sid
    seg = segs[si]
    m = len(seg)
    lo = 0 if L < 0 else max(0, p - L)
    hi = m - 1 if R < 0 else min(m - 1, p + R)
    if fn == "count":
        return hi - lo + 1
    vals = [xs[seg[j]] for j in range(lo, hi + 1)]
    if fn == "sum":
        return sum(vals)
    if fn == "mean":
        return sum(vals) / len(vals)
    if fn == "median":
        return sorted(vals)[(len(vals) - 1) // 2]
    xi = xs[seg[p]]
    if fn == "rank":
        return 1 + sum(1 for v in vals if (v > xi if desc else v < xi))
    return 1 + len({v for v in vals if (v > xi if desc else v < xi)})  # dense


def key_columns(rows, in_cols, fmt):
    n = len(rows)
    res = []
    for c in in_cols:
        vals = [r.get(c) for r in rows]
        if fmt not in ("csv", "tsv") and any(isinstance(v, float) for v in vals):
            continue
        d = len({vkey(v) for v in vals})
        if 2 <= d <= max(2, (2 * n) // 3):
            res.append(c)
    return res


def prev_in_part(rows, part):
    """prev[i] = index of previous row of the same partition (or None)."""
    last, prev = {}, []
    for i, r in enumerate(rows):
        k = tuple(vkey(r.get(c)) for c in part)
        prev.append(last.get(k))
        last[k] = i
    return prev


def derive_resets(rows, part, ys, in_cols, fmt, atoms):
    """Infer reset conditions from a position-like or segment-number-like target."""
    prev = prev_in_part(rows, part)
    found = []
    for mode in ("pos", "segid"):
        b0 = ys[0]
        must_t, must_f = [], []
        ok = True
        for i, y in enumerate(ys):
            j = prev[i]
            if j is None:
                if y != b0:
                    ok = False
                    break
                continue
            step = 1 if mode == "pos" else 0
            if y == ys[j] + step:
                must_f.append(i)
            elif (mode == "pos" and y == b0) or (mode == "segid" and y == ys[j] + 1):
                must_t.append(i)
            else:
                ok = False
                break
        if not ok or not must_t:
            continue
        res = cover_resets(rows, prev, part, must_t, must_f, in_cols, fmt, atoms)
        if res is not None and res not in found:
            found.append(res)
    return found


def cover_resets(rows, prev, part, must_t, must_f, in_cols, fmt, atoms):
    cands = []  # (cost key, atom, covered set)
    mt, mf = set(must_t), must_f
    for ci, c in enumerate(in_cols):
        if c in part:
            continue
        tv = {i for i in range(len(rows)) if prev[i] is not None
              and not same(rows[i].get(c), rows[prev[i]].get(c))}
        if not any(i in tv for i in mf):
            cands.append(((0, ci), {"t": "change", "cols": [c]}, tv & mt))
    for ci, c in enumerate(in_cols):
        xs = [to_num(r.get(c)) for r in rows]
        if fmt not in ("csv", "tsv"):
            xs = [x if is_num(r.get(c)) else None for x, r in zip(xs, rows)]
        if any(x is None for x in xs):
            continue
        for ab in (False, True):
            def diff(i):
                d = xs[i] - xs[prev[i]]
                return abs(d) if ab else d
            fd = [diff(i) for i in mf]
            td = [(diff(i), i) for i in must_t]
            mx = max(fd) if fd else None
            above = [d for d, _ in td if mx is None or d > mx]
            if not above:
                continue
            thr = clean_num(min(above)) if isinstance(min(above), float) else min(above)
            cov = {i for d, i in td if d >= thr}
            cands.append(((1, ci, int(ab)), {"t": "gap", "col": c, "cmp": ">=", "value": thr,
                                             "abs": ab}, cov))
    for a, vec in atoms:
        if not any(vec[i] for i in mf):
            cands.append(((2,) + tuple(a["_pen"]), {"t": "pred", "p": strip_atom(a)},
                          {i for i in must_t if vec[i]}))
    remaining = set(must_t)
    chosen = []
    while remaining:
        best = None
        for key, atom, cov in cands:
            g = len(cov & remaining)
            if g and (best is None or (-g, key) < best[0]):
                best = ((-g, key), atom, cov)
        if best is None or len(chosen) >= MAX_RESET_ATOMS:
            return None
        chosen.append(best[1])
        remaining -= best[2]
    return chosen


def reset_cost(resets):
    return sum(1 + len(r["cols"]) if r["t"] == "change" else (3 if r["t"] == "gap" else 4)
               for r in resets)


def win_hypotheses(rows, in_cols, fmt, atoms, targets, idx):
    kc = key_columns(rows, in_cols, fmt)
    parts = [[]] + [[c] for c in kc] + [[a, b] for i, a in enumerate(kc) for b in kc[i + 1:]]
    hyps = []

    def add(part, resets):
        h = (3 * len(part) + reset_cost(resets), len(hyps), part, resets)
        if not any(x[2] == part and x[3] == resets for x in hyps):
            hyps.append(h)
    for p in parts:
        add(p, [])
    for p in parts[1:]:
        add([], [{"t": "change", "cols": p}])
    full = len(idx) == len(rows) and idx == list(range(len(rows)))
    if full:
        for ys in targets:
            nums_ = [to_num(y) for y in ys]
            if any(y is None for y in nums_):
                continue
            for p in parts:
                for res in derive_resets(rows, p, nums_, in_cols, fmt, atoms):
                    add(p, res)
    hyps.sort(key=lambda h: (h[0], h[1]))
    return hyps


def frame_fits(fn, L, R, xs, segs, info, idx, ys):
    for j, i in enumerate(idx):
        if abs(win_eval(fn, L, R, False, xs, segs, info, i) - ys[j]) > 1e-6 * max(1.0, abs(ys[j])):
            return False
    return True


def refine_frame(fn, L, R, xs, segs, info, idx, ys, part, resets, siblings):
    """Among equivalent frames, prefer one used by a sibling window column over
    the same partition/segments, else the widest finite one."""
    m = max(len(s) for s in segs)
    finite = list(range(0, min(WIN_MAX_LR, m - 2) + 1))
    for sb in siblings:
        if sb["part"] == part and sb["reset"] == resets and (sb["L"], sb["R"]) != (L, R):
            if frame_fits(fn, sb["L"], sb["R"], xs, segs, info, idx, ys):
                return sb["L"], sb["R"]
    for which in (0, 1):
        opts = [v for v in finite
                if frame_fits(fn, *((v, R) if which == 0 else (L, v)), xs, segs, info, idx, ys)]
        if opts:
            if which == 0:
                L = opts[-1]
            else:
                R = opts[-1]
    return L, R


def infer_win(outs, rows, idx, in_cols, fmt, atoms, targets, siblings=()):
    as_str = fmt in ("csv", "tsv")
    if not outs or not all(to_num(o) is not None for o in outs):
        return None
    if not as_str and not all(is_num(o) for o in outs):
        return None
    ys = [to_num(o) for o in outs]
    if as_str:
        int_out = all(_INT_RE.match(o.strip()) for o in outs)
    else:
        int_out = all(isinstance(o, int) and not isinstance(o, bool) for o in outs)
    num_src, str_src = [], []
    for c in in_cols:
        vals = [r.get(c) for r in rows]
        if as_str:
            xs = [to_num(v) for v in vals]
        else:
            xs = [v if is_num(v) else None for v in vals]
        if all(x is not None for x in xs):
            num_src.append((c, xs))
        elif all(isinstance(v, str) for v in vals):
            str_src.append((c, vals))
    cands = []
    hyps = win_hypotheses(rows, in_cols, fmt, atoms, targets, idx)
    for hcost, horder, part, resets in hyps:
        segs, info = segment(rows, part, resets, fmt)
        m = max(len(s) for s in segs)
        bounds = list(range(0, min(WIN_MAX_LR, m - 2) + 1)) + [UNB]
        frames = [(L, R) for L in bounds for R in bounds]

        def fcost(L, R):
            return (1 if L < 0 else L) + (1 if R < 0 else R)
        seg_ctx = (segs, info)
        cands.append((hcost + 1, horder, 0, ("segid", 0, 0, None, False, True), seg_ctx, part, resets))
        for L, R in frames:
            fc = fcost(L, R)
            cands.append((hcost + fc, horder, 1, ("count", L, R, None, False, True), seg_ctx, part, resets))
            for si, (c, xs) in enumerate(num_src):
                for k, fn in enumerate(("sum", "mean", "median")):
                    cands.append((hcost + fc + 1, horder, 2 + si * 8 + k,
                                  (fn, L, R, c, False, False), seg_ctx, part, resets))
            for si, (c, xs) in enumerate(num_src + str_src):
                for k, (fn, desc) in enumerate((("rank", True), ("rank", False),
                                                ("dense", True), ("dense", False))):
                    cands.append((hcost + fc + 2, horder, 1000 + si * 8 + k,
                                  (fn, L, R, c, desc, True), seg_ctx, part, resets))
    cands.sort(key=lambda t: t[:3] + (t[3][1], t[3][2]))
    srcmap = dict(num_src + str_src)
    numset = {c for c, _ in num_src}
    for _, _, _, (fn, L, R, c, desc, offset), (segs, info), part, resets in cands:
        xs = srcmap.get(c)
        b = None
        ok = True
        for j, i in enumerate(idx):
            v = win_eval(fn, L, R, desc, xs, segs, info, i)
            if b is None:
                b = ys[j] - v if offset else 0
                if offset and (not isinstance(b, int) and abs(b - round(b)) > 1e-9):
                    ok = False
                    break
                b = clean_num(b) if isinstance(b, float) else b
            y = v + b
            if abs(y - ys[j]) > 1e-6 * max(1.0, abs(ys[j])):
                ok = False
                break
        if not ok:
            continue
        if fn in ("sum", "mean", "median"):
            L, R = refine_frame(fn, L, R, xs, segs, info, idx, ys, part, resets, siblings)
        need = sorted({col for r in resets if r["t"] != "pred"
                       for col in (r["cols"] if r["t"] == "change" else [r["col"]])})
        return {"kind": "win", "part": part, "reset": resets, "need": need, "fn": fn,
                "src": c, "num": c in numset, "desc": desc, "L": L, "R": R, "b": b,
                "int_out": bool(int_out), "as_str": as_str}
    return None


def infer_stateful(name, outs, inp, alignment, in_cols, fmt, targets=(), siblings=()):
    scopes = [("all", inp, alignment)]
    if len(alignment) < len(inp):
        kept = [inp[i] for i in alignment]
        scopes.append(("kept", kept, list(range(len(kept)))))
    for scope, rows, idx in scopes:
        atoms = _uniq_atoms(rows, in_cols, fmt)
        spec = infer_agg(outs, rows, idx, in_cols, fmt, atoms)
        if spec:
            spec["scope"] = scope
            return spec
        spec = infer_win(outs, rows, idx, in_cols, fmt, atoms, targets, siblings)
        if spec:
            spec["scope"] = scope
            return spec
    scope, rows, idx = scopes[-1]
    if len(rows) == len(outs):
        spec = infer_fsm(outs, rows, in_cols, fmt, _uniq_atoms(rows, in_cols, fmt))
        if spec:
            spec["scope"] = scope
            return spec
    return None


# ---------------------------------------------------------------------------
# main inference + code emission
# ---------------------------------------------------------------------------
def infer(sample_dir):
    sample_dir = Path(sample_dir)
    fmt = None
    for ext in FORMATS:
        if (sample_dir / f"input.{ext}").is_file() and (sample_dir / f"output.{ext}").is_file():
            fmt = ext
            break
    if fmt is None:
        raise SystemExit(f"error: no input/output sample pair found in {sample_dir}")
    in_cols, inp = load(sample_dir / f"input.{fmt}", fmt)
    out_cols, out = load(sample_dir / f"output.{fmt}", fmt)
    alignment = align(inp, out, in_cols, out_cols)
    columns = []
    pending = []
    for c in out_cols:
        pairs = [(inp[i], out[j].get(c)) for j, i in enumerate(alignment)]
        spec, exact = infer_column_exact(c, pairs, in_cols, fmt)
        columns.append([c, spec])
        if not exact and len(pairs) >= 2:
            pending.append((len(columns) - 1, [o for _, o in pairs]))
    targets = [outs for _, outs in pending]
    siblings = []
    for ci, outs in pending:
        st = infer_stateful(columns[ci][0], outs, inp, alignment, in_cols, fmt, targets, siblings)
        if st:
            columns[ci][1] = st
            if st["kind"] == "win":
                siblings.append(st)
    filt = infer_filter(inp, alignment, in_cols, fmt)
    return {"format": fmt, "input_columns": in_cols, "columns": columns, "filter": filt}


def emit(spec, module, out_dir, lang):
    spec_json = json.dumps(spec, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    spec_hash = hashlib.sha256(spec_json.encode("utf-8")).hexdigest()
    out_dir = Path(out_dir)
    if lang == "python":
        tpl = (HERE / "runtime_py.txt").read_text(encoding="utf-8")
        code = tpl.replace("__SPEC_LITERAL__", repr(spec_json)).replace(
            "__HASH_LITERAL__", repr(spec_hash))
        pkg = out_dir / module
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_bytes(code.encode("utf-8"))
    elif lang == "cpp":
        pkg = out_dir / module
        pkg.mkdir(parents=True, exist_ok=True)
        hdr = (HERE / "runtime_cpp_h.txt").read_text(encoding="utf-8")
        src = (HERE / "runtime_cpp.txt").read_text(encoding="utf-8")
        src = src.replace("__SPEC_JSON__", spec_json).replace("__SPEC_HASH__", spec_hash)
        (pkg / "dynamic_preprocessor.h").write_bytes(hdr.replace("__MODULE__", module).encode("utf-8"))
        (pkg / "dynamic_preprocessor.cpp").write_bytes(src.replace("__MODULE__", module).encode("utf-8"))
    elif lang == "rust":
        pkg = out_dir / module
        (pkg / "src").mkdir(parents=True, exist_ok=True)
        src = (HERE / "runtime_rs.txt").read_text(encoding="utf-8")
        src = src.replace("__SPEC_JSON__", spec_json).replace("__SPEC_HASH__", spec_hash)
        cargo = ("[package]\n"
                 f"name = \"{module}\"\n"
                 "version = \"0.1.0\"\n"
                 "edition = \"2021\"\n"
                 "\n"
                 "[lib]\n"
                 f"name = \"{module}\"\n"
                 "path = \"src/lib.rs\"\n"
                 "\n"
                 "[dependencies]\n")
        (pkg / "Cargo.toml").write_bytes(cargo.encode("utf-8"))
        (pkg / "src" / "lib.rs").write_bytes(src.encode("utf-8"))
    else:
        tpl = (HERE / "runtime_js.txt").read_text(encoding="utf-8")
        code = tpl.replace("__SPEC_LITERAL__", spec_json).replace(
            "__HASH_LITERAL__", json.dumps(spec_hash))
        pkg = out_dir / module
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "index.js").write_bytes(code.encode("utf-8"))
        pj = json.dumps({"name": module, "version": "1.0.0", "main": "index.js"},
                        indent=2, sort_keys=True) + "\n"
        (pkg / "package.json").write_bytes(pj.encode("utf-8"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("module")
    ap.add_argument("--output", required=True)
    ap.add_argument("--sample", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--python", action="store_true")
    g.add_argument("--javascript", action="store_true")
    g.add_argument("--cpp", action="store_true")
    g.add_argument("--rust", action="store_true")
    args = ap.parse_args(argv)
    lang = ("python" if args.python else "javascript" if args.javascript
            else "cpp" if args.cpp else "rust")
    spec = infer(args.sample)
    emit(spec, args.module, args.output, lang)
    return 0


if __name__ == "__main__":
    sys.exit(main())
