#!/usr/bin/env python3
"""dynamic_buffer.py - infer a row transformation from a sample and generate a
streaming `DynamicPreprocessor` module (Python package, Node.js module, C++
sources or Rust crate).

Usage:
    python dynamic_buffer.py <module_name> --output <dir> --sample <dir> (--python | --javascript | --cpp | --rust)
"""

import argparse
import csv
import hashlib
import json
import math
import os
import re
import sys

FORMATS = ("csv", "tsv", "jsonl", "json")
STRING_OPS = ([], ["strip"], ["lower"], ["upper"], ["strip", "lower"], ["strip", "upper"])
SPLIT_SEPS = (" ", ",", ";", "|", "-", "_", "/", ":", "@", ".", "\t")


# --------------------------------------------------------------------------- loading

def load_rows(path, fmt):
    if fmt in ("csv", "tsv"):
        with open(path, newline="", encoding="utf-8-sig") as f:
            if fmt == "csv":
                reader = csv.reader(f, delimiter=",")
            else:
                reader = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
            header = next(reader, None)
            if header is None:
                return [], []
            rows = []
            for rec in reader:
                if not rec:
                    continue
                rows.append({h: (rec[i] if i < len(rec) else "") for i, h in enumerate(header)})
            return rows, list(header)
    with open(path, encoding="utf-8-sig") as f:
        if fmt == "jsonl":
            rows = [json.loads(line) for line in f if line.strip()]
        else:
            rows = json.load(f)
    cols = []
    seen = set()
    for r in rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    return rows, cols


# --------------------------------------------------------------------------- helpers

def norm(v):
    if v is None:
        return ("z", None)
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", float(v))
    return ("s", str(v))


def to_num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    return None


def apply_ops(s, ops):
    for op in ops:
        if op == "strip":
            s = s.strip()
        elif op == "lower":
            s = s.lower()
        elif op == "upper":
            s = s.upper()
    return s


def to_text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def round10(x):
    r = float("%.10f" % x)
    return 0.0 if r == 0 else r


# --------------------------------------------------------------------------- alignment

def align(inp, out, out_cols):
    """Find the subsequence of input rows that produced each output row."""
    n, m = len(inp), len(out)
    if m == n:
        return list(range(n))
    if m == 0:
        return []
    in_sets = []
    for r in inp:
        s = set()
        for v in r.values():
            s.add(norm(v))
            if isinstance(v, str):
                for ops in STRING_OPS[1:]:
                    s.add(norm(apply_ops(v, ops)))
        in_sets.append(s)
    score = []
    for o in out:
        row = []
        for i, r in enumerate(inp):
            sc = 0
            for c in out_cols:
                if c not in o:
                    continue
                nv = norm(o[c])
                if nv in in_sets[i]:
                    sc += 1
                if c in r and norm(r[c]) == nv:
                    sc += 1
            row.append(sc)
        score.append(row)
    NEG = float("-inf")
    dp = [[NEG] * (n + 1) for _ in range(m + 1)]
    for i in range(n + 1):
        dp[0][i] = 0
    for j in range(1, m + 1):
        prev, cur, sj = dp[j - 1], dp[j], score[j - 1]
        for i in range(j, n + 1):
            best = cur[i - 1]
            cand = prev[i - 1] + sj[i - 1]
            if cand > best:
                best = cand
            cur[i] = best
    res = []
    j, i = m, n
    while j > 0:
        if i > j and dp[j][i] == dp[j][i - 1]:
            i -= 1
            continue
        res.append(i - 1)
        j -= 1
        i -= 1
    res.reverse()
    return res


# --------------------------------------------------------------------------- column inference

def infer_column(col, pairs, in_cols, fmt, stateful=None, counter_src=lambda c: False):
    """pairs: list of (input_row, output_value)."""
    text_fmt = fmt in ("csv", "tsv")
    outs = [o for _, o in pairs]
    sources = ([col] if col in in_cols else []) + [c for c in in_cols if c != col]

    def same(a, b):
        return norm(a) == norm(b)

    def counter_pref(res):
        """A new column that merely mirrors a 1..n / 0..n-1 row counter of the
        sample is a prefix row count rather than a copy of that column."""
        if stateful is None or col in in_cols or not counter_src(res["src"]):
            return res
        if res["src"].lower() in col.lower():  # e.g. id -> user_id is a rename
            return res
        st = stateful("numeric")
        if st is not None and st["kind"] == "prefix" and st.get("src") is None and st.get("pred") is None:
            return st
        return res

    # identity / rename / copy
    for src in sources:
        if all(src in r and same(r[src], o) for r, o in pairs):
            return counter_pref({"kind": "copy", "src": src})

    if not pairs:
        if col in in_cols:
            return {"kind": "copy", "src": col}
        return {"kind": "const", "value": None}

    # string transforms (with optional prefix / suffix)
    for src in sources:
        if not all(isinstance(r.get(src), str) and isinstance(o, str) for r, o in pairs):
            continue
        for ops in STRING_OPS:
            vals = [(apply_ops(r[src], ops), o) for r, o in pairs]
            if ops and all(t == o for t, o in vals):
                return {"kind": "str", "src": src, "ops": ops, "prefix": "", "suffix": ""}
            t0, o0 = vals[0]
            cands = []
            start = o0.find(t0)
            while start != -1:
                cands.append((o0[:start], o0[start + len(t0):]))
                start = o0.find(t0, start + 1)
            for p, q in cands:
                if not p and not q:
                    continue
                if all(o == p + t + q for t, o in vals):
                    return {"kind": "str", "src": src, "ops": ops, "prefix": p, "suffix": q}

    # numeric linear transform
    ys = [to_num(o) for o in outs]
    if all(y is not None for y in ys) and all(not isinstance(o, bool) for o in outs):
        for src in sources:
            xs = [to_num(r.get(src)) for r, _ in pairs]
            if any(x is None for x in xs):
                continue
            a = b = None
            for k in range(1, len(xs)):
                if xs[k] != xs[0]:
                    a = (ys[k] - ys[0]) / (xs[k] - xs[0])
                    b = ys[0] - a * xs[0]
                    break
            if a is None:
                continue
            a, b = round10(a), round10(b)
            if all(abs(a * x + b - y) <= 1e-6 * max(1.0, abs(y)) for x, y in zip(xs, ys)):
                if text_fmt:
                    mode = "str"
                elif all(isinstance(o, int) for o in outs):
                    mode = "intish"
                else:
                    mode = "float"
                return counter_pref({"kind": "linear", "src": src, "a": a, "b": b, "mode": mode})

    # stateful (prefix / window / segment / state machine), unless the column is constant
    if stateful is not None and not all(same(o, outs[0]) for o in outs):
        st = stateful("win_pre")
        if st is not None:
            return st
        st = stateful("numeric")
        if st is not None:
            return st

    # split
    if all(isinstance(o, str) for o in outs):
        for src in sources:
            if not all(isinstance(r.get(src), str) for r, _ in pairs):
                continue
            for sep in SPLIT_SEPS:
                parts = [r[src].split(sep) for r, _ in pairs]
                if all(len(p) == 1 for p in parts):
                    continue
                maxlen = max(len(p) for p in parts)
                for idx in list(range(maxlen)) + [-1]:
                    if all(-len(p) <= idx < len(p) and p[idx] == o for p, o in zip(parts, outs)):
                        return {"kind": "split", "src": src, "sep": sep, "index": idx}

    # concatenation of two columns
    if all(isinstance(o, str) for o in outs):
        for c1 in in_cols:
            for c2 in in_cols:
                if c1 == c2:
                    continue
                sep = None
                ok = True
                for r, o in pairs:
                    if c1 not in r or c2 not in r:
                        ok = False
                        break
                    v1, v2 = r[c1], r[c2]
                    if isinstance(v1, float) or isinstance(v2, float):
                        ok = False
                        break
                    s1, s2 = to_text(v1), to_text(v2)
                    if not (o.startswith(s1) and o.endswith(s2) and len(o) >= len(s1) + len(s2)):
                        ok = False
                        break
                    mid = o[len(s1):len(o) - len(s2)]
                    if sep is None:
                        sep = mid
                    elif sep != mid:
                        ok = False
                        break
                if ok and sep is not None:
                    return {"kind": "concat", "srcs": [c1, c2], "sep": sep}

    if stateful is not None and not all(same(o, outs[0]) for o in outs):
        st = stateful("win")
        if st is not None:
            return st

    if stateful is not None and not all(same(o, outs[0]) for o in outs):
        st = stateful("fsm")
        if st is not None:
            return st

    # constant
    if all(same(o, outs[0]) for o in outs):
        return {"kind": "const", "value": outs[0]}

    if col in in_cols:
        return {"kind": "copy", "src": col}
    return {"kind": "const", "value": outs[0]}


# --------------------------------------------------------------------------- filter inference

def infer_filter(inp, kept_idx, in_cols):
    n = len(inp)
    full = (1 << n) - 1
    target = 0
    for i in kept_idx:
        target |= 1 << i
    if target == full:
        return {"type": "true"}

    atoms = {}  # mask -> (cost, order, atom)
    order = [0]

    def add(atom, cost, mask):
        order[0] += 1
        prev = atoms.get(mask)
        if prev is None or cost < prev[0]:
            atoms[mask] = (cost, order[0], atom)

    for col in in_cols:
        vals = [r.get(col) for r in inp]
        distinct = {}
        for v in vals:
            distinct.setdefault(norm(v), v)
        card = len(distinct)
        nums = [to_num(v) for v in vals]
        numeric = all(x is not None for x in nums) and n > 0
        lname = col.lower()
        id_named = lname == "id" or lname.endswith("_id") or lname in ("index", "idx", "row", "rownum")
        # an evenly spaced increasing integer sequence looks like a row counter
        counter = numeric and n >= 3 and all(x == int(x) for x in nums) and \
            nums[1] > nums[0] and all(nums[k + 1] - nums[k] == nums[1] - nums[0] for k in range(n - 1))
        idlike = n >= 3 and card == n
        penalty = 8 if (idlike or id_named) else 0
        num_penalty = 8 if (counter or id_named) else 0
        is_boolish = card <= 2 or all(isinstance(v, bool) for v in vals)
        for key in sorted(distinct, key=lambda k: (k[0], repr(k[1]))):
            v = distinct[key]
            eq = 0
            for i, x in enumerate(vals):
                if norm(x) == key:
                    eq |= 1 << i
            base = 1 if is_boolish else 2
            add({"type": "cmp", "col": col, "op": "==", "value": v, "numeric": False}, base + penalty, eq)
            add({"type": "cmp", "col": col, "op": "!=", "value": v, "numeric": False}, base + 1 + penalty,
                full & ~eq)
        if numeric:
            for t in sorted(set(nums)):
                for op in (">=", ">", "<=", "<"):
                    mask = 0
                    for i, x in enumerate(nums):
                        if (op == ">=" and x >= t) or (op == ">" and x > t) or \
                                (op == "<=" and x <= t) or (op == "<" and x < t):
                            mask |= 1 << i
                    # On ties prefer strict comparisons: their threshold is the
                    # boundary value of the excluded side (keep `x < 30` rather
                    # than `x <= 25` when 25 is kept and 30 is dropped).
                    tie = 0.001 if op in (">=", "<=") else 0
                    add({"type": "cmp", "col": col, "op": op, "value": t, "numeric": True},
                        2 + num_penalty + tie, mask)

    # neighbour atoms (previous / next input row), more expensive than per-row ones
    for col in in_cols:
        keys = [norm(r.get(col)) for r in inp]
        distinct = {}
        for r in inp:
            distinct.setdefault(norm(r.get(col)), r.get(col))
        lname = col.lower()
        id_named = lname == "id" or lname.endswith("_id") or lname in ("index", "idx", "row", "rownum")
        pen = 8 if (id_named or (n >= 3 and len(distinct) == n)) else 0
        for rel, off in (("prev", -1), ("next", 1)):
            m = 0
            for i in range(n):
                j = i + off
                if 0 <= j < n and keys[i] == keys[j]:
                    m |= 1 << i
            atom = {"type": "same", "col": col, "row": rel}
            add(atom, 5 + pen, m)
            add({"type": "not", "arg": atom}, 5 + pen, full & ~m)
            edge = 1 if off < 0 else (1 << (n - 1) if n else 0)
            add({"type": "diff", "col": col, "row": rel}, 5.2 + pen, full & ~m & ~edge)
            for key in sorted(distinct, key=lambda k: (k[0], repr(k[1]))):
                m = 0
                for i in range(n):
                    j = i + off
                    if 0 <= j < n and keys[j] == key:
                        m |= 1 << i
                atom = {"type": "cmp", "col": col, "op": "==", "value": distinct[key],
                        "numeric": False, "row": rel}
                add(atom, 5.5 + pen, m)
                add({"type": "not", "arg": atom}, 5.5 + pen, full & ~m)

    items = sorted(((c, o, m, a) for m, (c, o, a) in atoms.items()), key=lambda t: (t[0], t[1]))
    best = None

    def consider(cost, expr):
        nonlocal best
        if best is None or cost < best[0]:
            best = (cost, expr)

    for c, o, m, a in items:
        if m == target:
            consider(c, a)
            break
    supers = [it for it in items if it[2] & target == target and it[2] != full][:200]
    subs = [it for it in items if it[2] & ~target == 0 and it[2] != 0][:200]
    for group, op, comb in ((supers, "and", lambda x, y: x & y), (subs, "or", lambda x, y: x | y)):
        for x in range(len(group)):
            for y in range(x + 1, len(group)):
                if comb(group[x][2], group[y][2]) == target:
                    consider(group[x][0] + group[y][0] + 2, {"type": op, "args": [group[x][3], group[y][3]]})
    if best is not None:
        return best[1]
    # triples
    for group, op, comb in ((supers[:60], "and", lambda x, y: x & y), (subs[:60], "or", lambda x, y: x | y)):
        for x in range(len(group)):
            for y in range(x + 1, len(group)):
                mxy = comb(group[x][2], group[y][2])
                for z in range(y + 1, len(group)):
                    if comb(mxy, group[z][2]) == target:
                        consider(group[x][0] + group[y][0] + group[z][0] + 4,
                                 {"type": op, "args": [group[x][3], group[y][3], group[z][3]]})
    if best is not None:
        return best[1]
    # greedy fallbacks: AND of supersets, then OR of subsets, then DNF of AND-clauses
    mask, chosen = full, []
    for c, o, m, a in supers:
        if mask & m != mask:
            mask &= m
            chosen.append(a)
            if mask == target:
                return {"type": "and", "args": chosen}
    mask, chosen = 0, []
    for c, o, m, a in subs:
        if mask | m != mask:
            mask |= m
            chosen.append(a)
            if mask == target:
                return {"type": "or", "args": chosen}
    # exact fallback: keep rows equal on all columns to a kept sample row
    clauses = []
    for i in kept_idx:
        clauses.append({"type": "and", "args": [
            {"type": "cmp", "col": c, "op": "==", "value": inp[i].get(c), "numeric": False} for c in in_cols]})
    return {"type": "or", "args": clauses}



# --------------------------------------------------------------------------- stateful inference

def _id_named(col):
    lname = col.lower()
    return lname == "id" or lname.endswith("_id") or lname in ("index", "idx", "row", "rownum")


def _round_in(lo, hi, upper):
    """The roundest number in [lo, hi] (largest step 10^k / 5*10^k having a
    multiple there) nearest to the middle of the gap; on ties the highest one
    if `upper`, else the lowest."""
    for k in range(12, -9, -1):
        for f in (5, 1):
            s = f * 10.0 ** k
            hits = [round(q * s, 10) for q in range(math.floor(lo / s), math.floor(lo / s) + 4)]
            hits = [c for c in hits if lo <= c <= hi]
            if hits:
                mid = (lo + hi) / 2.0
                return float(min(hits, key=lambda c: (abs(c - mid), -c if upper else c)))
    return lo


def row_atoms(inp, in_cols, prefer_numeric=False):
    """Per-row predicates as a list of (cost, order, mask, atom), cheapest first."""
    n = len(inp)
    best = {}
    order = 0
    for col in in_cols:
        vals = [r.get(col) for r in inp]
        distinct = {}
        for v in vals:
            distinct.setdefault(norm(v), v)
        nums = [to_num(v) for v in vals]
        numeric = n > 0 and all(x is not None for x in nums)
        pen = 8 if (_id_named(col) or (n >= 3 and len(distinct) == n)) else 0
        # numeric thresholds are meaningful on columns with unique values (e.g.
        # measurements); only id-like columns and row counters are penalised
        counter = numeric and n >= 3 and all(x == int(x) for x in nums) and nums[1] > nums[0] and \
            all(nums[k + 1] - nums[k] == nums[1] - nums[0] for k in range(n - 1))
        num_pen = 8 if (_id_named(col) or counter) else 0
        cands = []
        for key in sorted(distinct, key=lambda k: (k[0], repr(k[1]))):
            m = 0
            for i, v in enumerate(vals):
                if norm(v) == key:
                    m |= 1 << i
            eq_pen = 0.01 if (prefer_numeric and numeric and len(set(nums)) >= 5) else 0
            cands.append((2 + pen + eq_pen, m, {"type": "cmp", "col": col, "op": "==", "value": distinct[key],
                                       "numeric": False}))
        if numeric:
            # thresholds sit on the "roundest" number of each gap between
            # consecutive distinct sample values, so they generalise to unseen
            # values the way human-written rules (x >= 100, x <= 40) do
            uniq = sorted(set(nums))
            for u, v in zip(uniq, uniq[1:]):
                ra, rb = _round_in(u, v, True), _round_in(u, v, False)
                below = ("<", v) if rb == v else ("<=", rb)
                above = (">", u) if ra == u else (">=", ra)
                for op, t in (above, below):
                    m = 0
                    for i, x in enumerate(nums):
                        if (op == ">=" and x >= t) or (op == ">" and x > t) or \
                                (op == "<=" and x <= t) or (op == "<" and x < t):
                            m |= 1 << i
                    cands.append((2 + num_pen, m, {"type": "cmp", "col": col, "op": op, "value": t,
                                                   "numeric": True}))
        for cost, m, atom in cands:
            order += 1
            prev = best.get(m)
            if prev is None or cost < prev[0]:
                best[m] = (cost, order, m, atom)
    return sorted(best.values(), key=lambda t: (t[0], t[1]))


def eval_atom(atom, row):
    v = row.get(atom["col"])
    op = atom["op"]
    if atom["numeric"]:
        x = to_num(v)
        c = atom["value"]
        if x is None:
            return op == "!="
        return {">=": x >= c, ">": x > c, "<=": x <= c, "<": x < c, "==": x == c}.get(op, x != c)
    eq = norm(v) == norm(atom["value"])
    return eq if op == "==" else not eq


def _fit(S, ys):
    a = b = None
    for k in range(1, len(S)):
        if S[k] != S[0]:
            a = (ys[k] - ys[0]) / (S[k] - S[0])
            b = ys[0] - a * S[0]
            break
    if a is None:
        return None
    a, b = round10(a), round10(b)
    if all(abs(a * x + b - y) <= 1e-6 * max(1.0, abs(y)) for x, y in zip(S, ys)):
        return a, b
    return None


def _prefix(xs, agg):
    s, res = 0.0, []
    for i, x in enumerate(xs):
        s += x
        res.append(s if agg == "sum" else s / (i + 1))
    return res


def _window(xs, w, agg):
    res = []
    for i in range(len(xs)):
        win = xs[max(0, i - w + 1): i + 1]
        t = 0.0
        for x in win:
            t += x
        res.append(t if agg == "sum" else t / len(win))
    return res


def _segments(keys, trigger):
    seg, res = 0, []
    for i, k in enumerate(keys):
        if i > 0:
            if trigger == "change" and k != keys[i - 1]:
                seg += 1
            elif trigger == "rise" and k and not keys[i - 1]:
                seg += 1
        res.append(seg)
    return res


def infer_stateful(col, inp, idx, outs, in_cols, fmt, phase, ctx=None):
    n = len(inp)
    if n < 2 or len(idx) < 2:
        return None
    if phase == "fsm":
        return infer_fsm(col, inp, idx, outs, in_cols)
    if phase in ("win", "win_pre"):
        return infer_win(col, inp, idx, outs, in_cols, fmt, ctx or {}, phase == "win_pre")
    filtered = len(idx) < n
    kept = [inp[i] for i in idx]
    for exact in (True, False):
        r = _infer_numeric(col, inp, idx, outs, in_cols, fmt, (exact,))
        if r is not None:
            return r
        if filtered:
            r = _infer_numeric(col, kept, list(range(len(kept))), outs, in_cols, fmt, (exact,))
            if r is not None:
                r["scope"] = "kept"
                return r
    return None


def _infer_numeric(col, inp, idx, outs, in_cols, fmt, exacts):
    n = len(inp)
    if n < 2 or len(idx) < 2:
        return None
    text_fmt = fmt in ("csv", "tsv")
    ys = [to_num(o) for o in outs]
    numeric = all(y is not None for y in ys) and not any(isinstance(o, bool) for o in outs)
    if numeric:
        if text_fmt:
            mode = "str"
        elif all(isinstance(o, int) for o in outs):
            mode = "intish"
        else:
            mode = "float"
        srcs = []
        for c in ([col] if col in in_cols else []) + [c for c in in_cols if c != col]:
            xs = [to_num(r.get(c)) for r in inp]
            if all(x is not None for x in xs):
                srcs.append((c, xs))
        preds = []
        for c in in_cols:
            vals = [r.get(c) for r in inp]
            distinct = {}
            for v in vals:
                distinct.setdefault(norm(v), v)
            if n >= 3 and len(distinct) == n:
                continue
            for key in sorted(distinct, key=lambda k: (k[0], repr(k[1]))):
                atom = {"type": "cmp", "col": c, "op": "==", "value": distinct[key], "numeric": False}
                xs = [1.0 if norm(v) == key else 0.0 for v in vals]
                if 0 < sum(xs) < n:
                    preds.append((atom, xs))
        contribs = [({"src": None, "pred": None}, [1.0] * n)]
        contribs += [({"src": c, "pred": None}, xs) for c, xs in srcs]
        contribs += [({"src": None, "pred": a}, xs) for a, xs in preds]

        def at(S):
            return [S[i] for i in idx]

        def try_(base, S):
            f = _fit(at(S), ys)
            counter = base.get("src") is None and base.get("pred") is None
            if f is None or (exact and (f[0] != 1 or (f[1] != 0 and not counter))):
                return None
            d = dict(base)
            d.update({"a": f[0], "b": f[1], "mode": mode})
            return d

        # segment counters
        keysets = []
        for c in in_cols:
            ks = [norm(r.get(c)) for r in inp]
            if len(set(ks)) < n:  # a column unique in the sample only mimics a row counter
                keysets.append(({"type": "col", "col": c}, ks))
        for c, xs in srcs:
            sv = sorted(set(xs))
            for lo, hi in zip(sv, sv[1:]):
                atom = {"type": "cmp", "col": c, "op": ">=", "value": round10((lo + hi) / 2), "numeric": True}
                keysets.append(({"type": "pred", "expr": atom}, [eval_atom(atom, r) for r in inp]))
        for a, xs in preds:
            keysets.append(({"type": "pred", "expr": a}, [x > 0 for x in xs]))

        def segments():
            for trigger in ("change", "rise"):
                for key, ks in keysets:
                    if trigger == "rise" and key["type"] != "pred":
                        continue
                    seg = at(_segments(ks, trigger))
                    start = ys[0] - seg[0]
                    if all(abs(s + start - y) <= 1e-9 for s, y in zip(seg, ys)):
                        return {"kind": "segment", "key": key, "trigger": trigger, "start": start, "mode": mode}
            return None

        for exact in exacts:
            for agg in ("sum", "mean"):
                for desc, xs in contribs:
                    if agg == "mean" and desc["src"] is None:
                        continue
                    r = try_(dict(desc, kind="prefix", agg=agg), _prefix(xs, agg))
                    if r:
                        return r
            if exact:
                r = segments()
                if r:
                    return r
            for w in range(2, min(64, n - 1) + 1):
                for agg in ("sum", "mean"):
                    for desc, xs in contribs:
                        if desc["src"] is None and desc["pred"] is None:
                            continue
                        r = try_(dict(desc, kind="window", agg=agg, w=w), _window(xs, w, agg))
                        if r:
                            return r
    return None


def _stateless_bands(c, nums, keys, labels):
    """Rules [(atom, label)] if label == band(nums) for contiguous value bands."""
    by_val = {}
    for x, k in zip(nums, keys):
        if by_val.setdefault(x, k) != k:
            return None
    runs = []  # [label_key, min, max]
    for x in sorted(by_val):
        k = by_val[x]
        if runs and runs[-1][0] == k:
            runs[-1][2] = x
        else:
            runs.append([k, x, x])
    if len(runs) < 2 or len({r[0] for r in runs}) != len(runs):
        return None
    cuts = []  # (lower-side atom, upper-side atom) for each gap
    for a, b in zip(runs, runs[1:]):
        u, v = a[2], b[1]
        t = _round_in(u, v, True)
        if t == u:
            cuts.append((("<=", u), (">", u)))
        else:
            cuts.append((("<", t), (">=", t)))
    rules = []
    for i, run in enumerate(runs):
        parts = []
        if i > 0:
            op, t = cuts[i - 1][1]
            parts.append({"type": "cmp", "col": c, "op": op, "value": t, "numeric": True})
        if i < len(runs) - 1:
            op, t = cuts[i][0]
            parts.append({"type": "cmp", "col": c, "op": op, "value": t, "numeric": True})
        pred = parts[0] if len(parts) == 1 else {"type": "and", "args": parts}
        rules.append([pred, labels[run[0]]])
    return rules


def infer_fsm(col, inp, idx, outs, in_cols):
    """Finite state machine over labels: rule atoms move to a label, otherwise keep."""
    n = len(inp)
    if len(idx) != n:
        return None
    labels = {}
    for o in outs:
        labels.setdefault(norm(o), o)
    if not (2 <= len(labels) <= 16):
        return None
    keys = [norm(o) for o in outs]
    atoms = [a for a in row_atoms(inp, [c for c in in_cols if c != col], prefer_numeric=True) if a[0] < 8]
    # On measurement-like numeric columns (many distinct values), thresholds and
    # bands generalise to unseen values while exact-value equality does not:
    # try threshold atoms first, fall back to every atom.
    many = set()
    for c in in_cols:
        xs = {to_num(r.get(c)) for r in inp}
        if None not in xs and len(xs) >= 5:
            many.add(c)
    # Plain threshold bands: the label is a function of one measurement column
    # (each label covers one contiguous value interval). Rules then tile the
    # whole number line, so every row (seen or unseen) gets its band label
    # instead of keeping a stale state.
    for c in in_cols:
        if c == col or c not in many or _id_named(c):
            continue
        bands = _stateless_bands(c, [to_num(r.get(c)) for r in inp], keys, labels)
        if bands is not None:
            return {"kind": "fsm", "initial": outs[0], "rules": bands}
    num_atoms = [a for a in atoms if a[3].get("numeric") and a[3].get("col") in many]
    tiers = [num_atoms, atoms] if num_atoms else [atoms]

    def search(pool, req, allowed):
        for cost, _, m, atom in pool:
            if m & req == req and m & ~allowed == 0:
                return atom
        # conjunction of two atoms (e.g. a numeric band lo <= x < hi)
        sup = [a for a in pool if a[2] & req == req][:200]
        for x in range(len(sup)):
            for y in range(x + 1, len(sup)):
                m = sup[x][2] & sup[y][2]
                if m & ~allowed == 0:
                    return {"type": "and", "args": [sup[x][3], sup[y][3]]}
        return None

    def build(tiers):
        rules = []
        for lk in labels:
            req = allowed = 0
            for i in range(n):
                if keys[i] == lk:
                    allowed |= 1 << i
                    if i > 0 and keys[i - 1] != lk:
                        req |= 1 << i
            if req == 0:
                continue
            found = None
            for pool in tiers:
                found = search(pool, req, allowed)
                if found is not None:
                    break
            if found is None:
                return None
            rules.append([found, labels[lk]])

        def ev(e, r):
            if e.get("type") == "and":
                return all(ev(a, r) for a in e["args"])
            return eval_atom(e, r)

        cur, sim = outs[0], []
        for r in inp:
            for atom, lab in rules:
                if ev(atom, r):
                    cur = lab
                    break
            sim.append(norm(cur))
        return rules if sim == keys else None

    # the tightest rule consistent with the sample: switch only where the
    # sample does (hysteresis), with thresholds at round numbers
    rules = build([sorted(p, key=lambda a: (a[0], bin(a[2]).count("1"), a[1])) for p in tiers])
    if rules is None:
        return None
    return {"kind": "fsm", "initial": outs[0], "rules": rules}


# --------------------------------------------------------------------------- window inference (part 4)

def _out_mode(outs, fmt):
    if fmt in ("csv", "tsv"):
        return "str"
    if all(isinstance(o, int) and not isinstance(o, bool) for o in outs):
        return "intish"
    return "float"


def _lower_median(vals):
    s = sorted(vals)
    return s[(len(s) - 1) // 2]


def _agg(vals, agg):
    if agg == "sum":
        t = 0.0
        for v in vals:
            t += v
        return t
    if agg == "mean":
        t = 0.0
        for v in vals:
            t += v
        return t / len(vals)
    return _lower_median(vals)


def _gkeys(inp, part):
    return [tuple(norm(r.get(c)) for c in part) for r in inp]


def _seg_reset(seg, prev, row):
    if seg["type"] == "gap":
        x, px = to_num(row.get(seg["col"])), to_num(prev.get(seg["col"]))
        if x is None or px is None:
            return False
        d = x - px
        if seg.get("abs"):
            d = abs(d)
        return d >= seg["thr"]
    return any(eval_atom(a, row) for a in seg["expr"]["args"])


def _seg_ids(inp, keys, seg):
    last, res = {}, []
    for r, k in zip(inp, keys):
        if k not in last:
            sid = 1
        else:
            sid, pr = last[k]
            if seg is not None and _seg_reset(seg, pr, r):
                sid += 1
        last[k] = (sid, r)
        res.append(sid)
    return res


def _close(a, b):
    return abs(a - b) <= 1e-6 * max(1.0, abs(b))


def _win_values(inp, t):
    """Reference (whole-sample) evaluation of a window column spec."""
    n = len(inp)
    fn = t["fn"]
    src = t.get("src")
    xs = [to_num(r.get(src)) if src else 1.0 for r in inp]
    xs = [0.0 if x is None else x for x in xs]
    keys = _gkeys(inp, t["part"])
    sids = _seg_ids(inp, keys, t.get("seg"))
    gk = [(k, s) for k, s in zip(keys, sids)]
    if t.get("R", 0) > 0 or t.get("full"):
        members = {}
        for i, g in enumerate(gk):
            members.setdefault(g, []).append(i)
        res = [None] * n
        for ix in members.values():
            vs = [xs[i] for i in ix]
            for p, i in enumerate(ix):
                if t.get("full"):
                    res[i] = _agg(vs, fn)
                else:
                    res[i] = _agg(vs[max(0, p - t["L"]): p + t["R"] + 1], fn)
        return res
    if fn in ("rank", "dense_rank"):
        groups = {}
        for g, x in zip(gk, xs):
            groups.setdefault(g, []).append(x)
        res = []
        for g, x in zip(gk, xs):
            vs = groups[g]
            if fn == "dense_rank":
                vs = set(vs)
            better = sum(1 for v in vs if (v > x if t["desc"] else v < x))
            res.append(1 + better)
        return res
    if fn == "segid":
        return [s + t["b"] for s in sids]
    hist, res = {}, []
    for g, x in zip(gk, xs):
        h = hist.setdefault(g, [])
        h.append(x)
        if fn == "rownum":
            res.append(len(h) + t["b"])
        else:
            res.append(_agg(h if t["L"] is None else h[-(t["L"] + 1):], fn))
    return res


def _contiguous(keys):
    seen, prev = set(), None
    for k in keys:
        if k != prev:
            if k in seen:
                return False
            seen.add(k)
            prev = k
    return True


def _partitions(inp, in_cols):
    n = len(inp)
    cats = []
    for c in in_cols:
        d = {norm(r.get(c)) for r in inp}
        if 1 < len(d) <= max(2, n // 2):
            cats.append(c)
    extra = []
    for c in in_cols:
        d = {norm(r.get(c)) for r in inp}
        if c not in cats and 1 < len(d) < n and \
                not all(to_num(r.get(c)) is not None for r in inp):
            extra.append(c)
    parts = [[c] for c in cats]
    for i in range(len(cats)):
        for j in range(i + 1, len(cats)):
            parts.append([cats[i], cats[j]])
    allc = [c for c in in_cols if c in cats or c in extra]
    for c in extra:
        parts.append([c])
    for i in range(len(allc)):
        for j in range(i + 1, len(allc)):
            pr = [allc[i], allc[j]]
            if pr not in parts:
                parts.append(pr)
    return parts


def _segdefs(inp, in_cols, out, out_cols, parts):
    """Segment definitions suggested by segment-id-like output columns."""
    n = len(inp)
    found = []
    atoms = [a for a in row_atoms(inp, in_cols, prefer_numeric=True) if a[0] < 8]
    for col in out_cols:
        if col in in_cols:
            continue
        ys = [to_num(o.get(col)) for o in out]
        if any(y is None or y != int(y) for y in ys):
            continue
        for part in [[]] + parts:
            keys = _gkeys(inp, part)
            first, S, N, ok, start = set(), 0, 0, True, None
            last, prevrow = {}, {}
            for i, k in enumerate(keys):
                if k not in last:
                    first.add(i)
                    if start is None:
                        start = ys[i]
                    elif ys[i] != start:
                        ok = False
                        break
                else:
                    d = ys[i] - last[k]
                    if d == 1:
                        S |= 1 << i
                    elif d == 0:
                        N |= 1 << i
                    else:
                        ok = False
                        break
                last[k] = ys[i]
            if not ok or S == 0 or N == 0:
                continue
            cands = []
            # numeric gap with the previous row of the same partition
            for c in in_cols:
                vals = [to_num(r.get(c)) for r in inp]
                if any(v is None for v in vals):
                    continue
                for use_abs in (False, True):
                    prevv, ds = {}, {}
                    for i, k in enumerate(keys):
                        if k in prevv:
                            d = vals[i] - prevv[k]
                            ds[i] = abs(d) if use_abs else d
                        prevv[k] = vals[i]
                    sd = [ds[i] for i in ds if S >> i & 1]
                    nd = [ds[i] for i in ds if N >> i & 1]
                    if sd and nd and min(sd) > max(nd):
                        thr = round10((min(sd) + max(nd)) / 2)
                        if min(sd) == int(min(sd)) and max(nd) == int(max(nd)):
                            thr = min(sd)
                        cands.append({"type": "gap", "col": c, "thr": thr, "abs": use_abs})
                        break
            # disjunction of row predicates
            pool = [a for a in atoms if a[2] & N == 0 and a[2] & S]
            cover, chosen = 0, []
            while cover & S != S and len(chosen) < 3:
                best = max(pool, key=lambda a: (bin(a[2] & S & ~cover).count("1"), -a[0], -a[1]), default=None)
                if best is None or best[2] & S & ~cover == 0:
                    break
                chosen.append(best[3])
                cover |= best[2]
            if cover & S == S:
                cands.append({"type": "pred", "expr": {"type": "or", "args": chosen}})
            for sd in cands:
                spec = {"fn": "segid", "part": part, "seg": sd, "b": start - 1}
                if all(_close(v, y) for v, y in zip(_win_values(inp, spec), ys)):
                    if (part, sd) not in found:
                        found.append((part, sd))
                    break
            break
    return found


def infer_win(col, inp, idx, outs, in_cols, fmt, ctx, pre=False):
    n = len(inp)
    if n < 3 or len(idx) != n:
        return None
    ys = [to_num(o) for o in outs]
    if any(y is None for y in ys) or any(isinstance(o, bool) for o in outs):
        return None
    mode = _out_mode(outs, fmt)
    if "parts" not in ctx:
        ctx["parts"] = _partitions(inp, in_cols)
        ctx["segs"] = _segdefs(inp, in_cols, ctx["out"], ctx["out_cols"], ctx["parts"])
    srcs = [c for c in in_cols if all(to_num(r.get(c)) is not None for r in inp)]
    contexts = [([], None)] + [(p, None) for p in ctx["parts"]] + list(ctx["segs"])

    def ok(t):
        try:
            vals = _win_values(inp, t)
        except (ValueError, ZeroDivisionError):
            return None
        if all(_close(v, y) for v, y in zip(vals, ys)):
            t = dict(t, kind="win", mode=mode)
            t.setdefault("R", 0)
            t.setdefault("src", None)
            t.setdefault("seg", None)
            return t
        return None

    if pre:
        # partition-scoped counters take precedence over global numeric rules
        for part, seg in contexts:
            if not part:
                continue
            base = {"part": part, "seg": seg}
            r = ok(dict(base, fn="rownum", b=ys[0] - 1))
            if r:
                return r
            if seg:
                r = ok(dict(base, fn="segid", b=ys[0] - 1))
                if r:
                    return r
        return None
    hint = None
    nums = re.findall(r"\d+", col)
    if nums and 2 <= int(nums[-1]) <= 17:
        hint = int(nums[-1])
    lname = col.lower()
    centred = any(w in lname for w in ("center", "centre", "centred", "sym", "around", "neighb"))
    if hint is not None:
        shapes = []
        if centred:
            for L in range(hint - 1, -1, -1):
                R = hint - 1 - L
                if L <= 8 and R <= 8:
                    shapes.append((L, R))
            shapes.sort(key=lambda lr: (abs(lr[0] - lr[1]), -lr[0]))
        else:
            shapes.append((hint - 1, 0))
        for part, seg in contexts:
            for L, R in shapes:
                for fn in ("mean", "median", "sum"):
                    for src in srcs:
                        cand = {"part": part, "seg": seg, "fn": fn, "src": src, "L": L}
                        if R:
                            cand["R"] = R
                        r = ok(cand)
                        if r:
                            return r
    for part, seg in contexts:
        base = {"part": part, "seg": seg}
        sizes = {}
        for g in zip(_gkeys(inp, part), _seg_ids(inp, _gkeys(inp, part), seg)):
            sizes[g] = sizes.get(g, 0) + 1
        biggest = max(sizes.values())
        if part or seg:
            r = ok(dict(base, fn="rownum", b=ys[0] - 1))
            if r:
                return r
        if seg:
            r = ok(dict(base, fn="segid", b=ys[0] - 1))
            if r:
                return r
        for L in list(range(1, 17)) + [None]:
            if L is not None and L + 1 >= biggest:
                continue  # indistinguishable from the unbounded (cumulative) window
            for fn in ("mean", "median", "sum"):
                if L is None and fn == "median":
                    continue
                for src in srcs:
                    r = ok(dict(base, fn=fn, src=src, L=L))
                    if r:
                        return r
        if seg is None and part and _contiguous(_gkeys(inp, part)):
            for fn in ("rank", "dense_rank"):
                for desc in (True, False):
                    for src in srcs:
                        r = ok(dict(base, fn=fn, src=src, desc=desc, L=None))
                        if r:
                            return r
    for part, seg in contexts:
        if not part and not seg:
            continue
        for fn in ("mean", "sum", "median"):
            for src in srcs:
                r = ok({"part": part, "seg": seg, "fn": fn, "src": src, "L": None, "full": True})
                if r:
                    return r
    for part, seg in contexts:
        for W in range(2, 18):
            for L in range(W - 1, -1, -1):
                R = W - 1 - L
                if R == 0 or L > 8 or R > 8:
                    continue
                for fn in ("mean", "median", "sum"):
                    for src in srcs:
                        r = ok({"part": part, "seg": seg, "fn": fn, "src": src, "L": L, "R": R})
                        if r:
                            return r
    return None


# --------------------------------------------------------------------------- spec

def _is_row_counter(inp, col):
    xs = [to_num(r.get(col)) for r in inp]
    if len(xs) < 2 or any(x is None for x in xs):
        return False
    return xs[0] in (0, 1) and all(x == xs[0] + i for i, x in enumerate(xs))


def build_spec(sample_dir):
    fmt = None
    for ext in FORMATS:
        if os.path.exists(os.path.join(sample_dir, "input." + ext)) and \
                os.path.exists(os.path.join(sample_dir, "output." + ext)):
            fmt = ext
            break
    if fmt is None:
        raise SystemExit("error: sample directory must contain input.{ext} and output.{ext} "
                         "(ext in csv, tsv, jsonl, json)")
    inp, in_cols = load_rows(os.path.join(sample_dir, "input." + fmt), fmt)
    out, out_cols = load_rows(os.path.join(sample_dir, "output." + fmt), fmt)
    idx = align(inp, out, out_cols)
    columns = []
    wctx = {"out": out, "out_cols": out_cols}
    for col in out_cols:
        pairs = [(inp[i], o[col]) for i, o in zip(idx, out) if col in o]
        stateful = None
        if len(pairs) == len(idx):
            outs = [o for _, o in pairs]
            stateful = (lambda ph, c=col, os_=outs: infer_stateful(c, inp, idx, os_, in_cols, fmt, ph, wctx))
        columns.append([col, infer_column(col, pairs, in_cols, fmt, stateful,
                                          lambda c: _is_row_counter(inp, c))])
    filt = infer_filter(inp, idx, in_cols)
    return {"format": fmt, "input_columns": in_cols, "columns": columns, "filter": filt}


# --------------------------------------------------------------------------- templates

PY_TEMPLATE = r'''"""Generated by dynamic_buffer.py - do not edit."""

import csv
import hashlib
import json
import os

SPEC = json.loads(__SPEC__)
SPEC_HASH = __HASH__
FORMAT = SPEC["format"]
TEXT = FORMAT in ("csv", "tsv")

__all__ = ["DynamicPreprocessor"]


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        if f != f or f in (float("inf"), float("-inf")):
            return None
        return f
    return None


def _norm(v):
    if v is None:
        return ("z", None)
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", float(v))
    return ("s", str(v))


def _text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _eval(e, row, prev=None, nxt=None):
    t = e["type"]
    if t == "true":
        return True
    if t == "and":
        return all(_eval(a, row, prev, nxt) for a in e["args"])
    if t == "or":
        return any(_eval(a, row, prev, nxt) for a in e["args"])
    if t == "not":
        return not _eval(e["arg"], row, prev, nxt)
    rel = e.get("row", "cur")
    if t == "same" or t == "diff":
        nb = prev if rel == "prev" else nxt
        if nb is None:
            return False
        return (_norm(row.get(e["col"])) == _norm(nb.get(e["col"]))) == (t == "same")
    if rel != "cur":
        row = prev if rel == "prev" else nxt
        if row is None:
            return False
    v = row.get(e["col"])
    op = e["op"]
    if e["numeric"]:
        x = _num(v)
        c = e["value"]
        if x is None:
            return op == "!="
        if op == ">=":
            return x >= c
        if op == ">":
            return x > c
        if op == "<=":
            return x <= c
        if op == "<":
            return x < c
        if op == "==":
            return x == c
        return x != c
    eq = _norm(v) == _norm(e["value"])
    return eq if op == "==" else not eq


def _apply(t, row):
    k = t["kind"]
    if k == "copy":
        return row.get(t["src"])
    if k == "const":
        return t["value"]
    if k == "str":
        v = row.get(t["src"])
        if not isinstance(v, str):
            return v
        for op in t["ops"]:
            if op == "strip":
                v = v.strip()
            elif op == "lower":
                v = v.lower()
            elif op == "upper":
                v = v.upper()
        return t["prefix"] + v + t["suffix"]
    if k == "linear":
        x = _num(row.get(t["src"]))
        if x is None:
            return "" if TEXT else None
        y = float("%.10f" % (t["a"] * x + t["b"]))
        if y == 0:
            y = 0.0
        mode = t["mode"]
        if mode == "str":
            return _text(y) if y.is_integer() else repr(y)
        if mode == "intish" and y.is_integer():
            return int(y)
        return y
    if k == "split":
        v = row.get(t["src"])
        parts = _text(v).split(t["sep"])
        i = t["index"]
        if -len(parts) <= i < len(parts):
            return parts[i]
        return "" if TEXT else None
    if k == "concat":
        a, b = t["srcs"]
        return _text(row.get(a)) + t["sep"] + _text(row.get(b))
    return None


STATEFUL = ("prefix", "window", "segment", "fsm")


def _fmt(y, mode):
    y = float("%.10f" % y)
    if y == 0:
        y = 0.0
    if mode == "str":
        return _text(y) if y.is_integer() else repr(y)
    if mode == "intish" and y.is_integer():
        return int(y)
    return y


def _init(t):
    k = t["kind"]
    if k == "prefix":
        return {"s": 0.0, "n": 0}
    if k == "window":
        return {"buf": []}
    if k == "segment":
        return {"seg": 0, "prev": None, "has": False}
    return {"cur": t["initial"]}


def _contrib(t, row):
    if t.get("pred") is not None:
        return 1.0 if _eval(t["pred"], row) else 0.0
    if t.get("src") is None:
        return 1.0
    x = _num(row.get(t["src"]))
    return 0.0 if x is None else x


def _step(t, st, row):
    """Advance the state of a stateful column with `row` and return its value."""
    k = t["kind"]
    if k == "prefix":
        st["s"] += _contrib(t, row)
        st["n"] += 1
        S = st["s"] if t["agg"] == "sum" else st["s"] / st["n"]
        return _fmt(t["a"] * S + t["b"], t["mode"])
    if k == "window":
        buf = st["buf"]
        buf.append(_contrib(t, row))
        while len(buf) > t["w"]:
            buf.pop(0)
        S = 0.0
        for x in buf:
            S += x
        if t["agg"] == "mean":
            S = S / len(buf)
        return _fmt(t["a"] * S + t["b"], t["mode"])
    if k == "segment":
        key = t["key"]
        if key["type"] == "col":
            cur = repr(_norm(row.get(key["col"])))
        else:
            cur = bool(_eval(key["expr"], row))
        if st["has"]:
            if t["trigger"] == "change" and cur != st["prev"]:
                st["seg"] += 1
            elif t["trigger"] == "rise" and cur and not st["prev"]:
                st["seg"] += 1
        st["prev"] = cur
        st["has"] = True
        return _fmt(st["seg"] + t["start"], t["mode"])
    for pred, label in t["rules"]:
        if _eval(pred, row):
            st["cur"] = label
            break
    return st["cur"]


def _gkey(row, part):
    return json.dumps([list(_norm(row.get(c))) for c in part])


def _wnum(t, row):
    if t.get("src") is None:
        return 1.0
    x = _num(row.get(t["src"]))
    return 0.0 if x is None else x


def _wagg(vals, fn):
    if fn == "median":
        s = sorted(vals)
        return s[(len(s) - 1) // 2]
    t = 0.0
    for v in vals:
        t += v
    return t / len(vals) if fn == "mean" else t


def _wreset(seg, prev, row):
    if seg["type"] == "gap":
        x = _num(row.get(seg["col"]))
        if x is None or prev is None:
            return False
        d = x - prev
        if seg.get("abs"):
            d = abs(d)
        return d >= seg["thr"]
    return _eval(seg["expr"], row)


class _Win:
    """Window / partition stage: per-group state plus bounded lookahead.

    Rows are queued until every window column has produced its value; the
    whole state is JSON-serialisable so that it can be snapshotted."""

    def __init__(self, snap=None):
        self.cols = [(name, t) for name, t in SPEC["columns"] if t["kind"] == "win"]
        if snap is not None:
            self.s = snap
        else:
            self.s = {"n": 0, "q0": 0, "q": [],
                      "c": {name: {"g": {}, "h": [], "bk": None, "blk": []} for name, _ in self.cols}}

    def dump(self):
        return self.s

    def _set(self, i, name, t, v):
        self.s["q"][i - self.s["q0"]][1][name] = _fmt(v, t["mode"])

    def push(self, row):
        s = self.s
        i = s["n"]
        s["n"] += 1
        s["q"].append([row, {}])
        for name, t in self.cols:
            self._step(name, t, i, row)
        return self._drain()

    def finish(self):
        for name, t in self.cols:
            self._end(name, t)
        return self._drain()

    def _drain(self):
        q = self.s["q"]
        k = 0
        while k < len(q) and len(q[k][1]) == len(self.cols):
            k += 1
        out = [(r, v) for r, v in q[:k]]
        del q[:k]
        self.s["q0"] += k
        return out

    def _flush(self, name, t):
        c = self.s["c"][name]
        blk = c["blk"]
        vals = [v for _, v in blk]
        if t["fn"] == "dense_rank":
            vals = sorted(set(vals))
        for j, x in blk:
            better = 0
            for v in vals:
                if (v > x) if t["desc"] else (v < x):
                    better += 1
            self._set(j, name, t, 1 + better)
        c["blk"] = []

    def _end(self, name, t):
        c = self.s["c"][name]
        if t["fn"] in ("rank", "dense_rank"):
            self._flush(name, t)
            return
        for g in c["g"].values():
            self._close(name, t, g)

    def _close(self, name, t, g):
        """Segment / stream end for group `g`: finalise pending rows."""
        if t.get("full"):
            vals = [x for _, x in g["blk"]]
            if vals:
                v = _wagg(vals, t["fn"])
                for j, _ in g["blk"]:
                    self._set(j, name, t, v)
            g["blk"] = []
        elif t.get("R", 0) > 0:
            w = g["w"]
            n = len(w)
            for p in range(n - g["u"], n):
                self._set(w[p][0], name, t, _wagg([x for _, x in w[max(0, p - t["L"]):]], t["fn"]))
            g["u"] = 0

    def _step(self, name, t, i, row):
        c = self.s["c"][name]
        fn = t["fn"]
        if fn in ("rank", "dense_rank"):
            key = _gkey(row, t["part"])
            if c["bk"] is not None and key != c["bk"]:
                self._flush(name, t)
            c["bk"] = key
            c["blk"].append([i, _wnum(t, row)])
            return
        key = _gkey(row, t["part"])
        g = c["g"].get(key)
        seg = t.get("seg")
        if g is None:
            g = c["g"][key] = {"seg": 1, "cnt": 0, "h": [], "sum": 0.0, "prev": None,
                               "w": [], "u": 0, "blk": []}
        elif seg is not None and _wreset(seg, g["prev"], row):
            self._close(name, t, g)
            g["seg"] += 1
            g["cnt"] = 0
            g["h"] = []
            g["sum"] = 0.0
            g["w"] = []
            g["u"] = 0
            g["blk"] = []
        if seg is not None and seg["type"] == "gap":
            g["prev"] = _num(row.get(seg["col"]))
        g["cnt"] += 1
        if t.get("full"):
            g["blk"].append([i, _wnum(t, row)])
            return
        if t.get("R", 0) > 0:
            w = g["w"]
            w.append([i, _wnum(t, row)])
            g["u"] += 1
            if g["u"] > t["R"]:
                p = len(w) - 1 - t["R"]
                self._set(w[p][0], name, t,
                          _wagg([x for _, x in w[max(0, p - t["L"]): p + t["R"] + 1]], t["fn"]))
                g["u"] -= 1
            keep = t["L"] + t["R"]
            if len(w) > keep:
                del w[:len(w) - keep]
            return
        if fn == "rownum":
            v = g["cnt"] + t["b"]
        elif fn == "segid":
            v = g["seg"] + t["b"]
        else:
            x = _wnum(t, row)
            if t.get("L") is None:
                g["sum"] += x
                v = g["sum"] if fn == "sum" else g["sum"] / g["cnt"]
            else:
                g["h"].append(x)
                if len(g["h"]) > t["L"] + 1:
                    g["h"].pop(0)
                v = _wagg(g["h"], fn)
        self._set(i, name, t, v)


class _Full:
    """Window stage followed by the row / filter engine."""

    def __init__(self, snap=None):
        self.win = _Win(None if snap is None else snap["win"])
        self.eng = _Engine(None if snap is None else snap["eng"])

    def dump(self):
        return {"win": self.win.dump(), "eng": self.eng.dump()}

    def push(self, row):
        out = []
        for r, wv in self.win.push(row):
            out += self.eng.push(r, wv)
        return out

    def finish(self):
        out = []
        for r, wv in self.win.finish():
            out += self.eng.push(r, wv)
        return out + self.eng.finish()


def transform(row):
    """Stateless view of the transformation for a single row (no neighbours,
    fresh state); returns None when the row is dropped."""
    if not _eval(SPEC["filter"], row):
        return None
    w = _Win()
    wv = (w.push(row) + w.finish())[0][1]
    return {name: (_step(t, _init(t), row) if t["kind"] in STATEFUL
                   else wv[name] if t["kind"] == "win" else _apply(t, row))
            for name, t in SPEC["columns"]}


class _Engine:
    """Streaming state machine: per-column state plus a one-row lookahead."""

    def __init__(self, snap=None):
        if snap is None:
            self.st = {name: _init(t) for name, t in SPEC["columns"] if t["kind"] in STATEFUL}
            self.prev = None
            self.pend = None
        else:
            self.st, self.prev, self.pend = snap["st"], snap["prev"], snap["pend"]

    def dump(self):
        return {"st": self.st, "prev": self.prev, "pend": self.pend}

    def push(self, row, wv=None):
        out = {}
        for name, t in SPEC["columns"]:
            if t["kind"] == "win":
                out[name] = wv[name]
            elif t["kind"] in STATEFUL:
                out[name] = None if t.get("scope") == "kept" else _step(t, self.st[name], row)
            else:
                out[name] = _apply(t, row)
        res = self._decide(row)
        self.pend = [row, out]
        return res

    def finish(self):
        res = self._decide(None)
        self.pend = None
        return res

    def _decide(self, nxt):
        if self.pend is None:
            return []
        raw, out = self.pend
        keep = _eval(SPEC["filter"], raw, self.prev, nxt)
        self.prev = raw
        if not keep:
            return []
        out = dict(out)
        for name, t in SPEC["columns"]:
            if t["kind"] in STATEFUL and t.get("scope") == "kept":
                out[name] = _step(t, self.st[name], raw)
        return [out]


def _read_delimited(path, delim):
    with open(path, newline="", encoding="utf-8-sig") as f:
        if delim == ",":
            reader = csv.reader(f, delimiter=",")
        else:
            reader = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        header = next(reader, None)
        if header is None:
            return
        for rec in reader:
            if not rec:
                continue
            yield {h: (rec[i] if i < len(rec) else "") for i, h in enumerate(header)}


def _read_jsonl(path):
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def _read_json_array(path, chunk=65536):
    dec = json.JSONDecoder()
    with open(path, encoding="utf-8-sig") as f:
        buf = ""
        pos = 0
        eof = False
        started = False

        def fill():
            nonlocal buf, pos, eof
            data = f.read(chunk)
            if not data:
                eof = True
            buf = buf[pos:] + data
            pos = 0

        while True:
            while pos < len(buf) and buf[pos] in " \t\r\n,":
                pos += 1
            if pos >= len(buf):
                if eof:
                    return
                fill()
                continue
            ch = buf[pos]
            if not started:
                if ch == "[":
                    started = True
                    pos += 1
                    continue
                raise ValueError("expected a JSON array")
            if ch == "]":
                return
            try:
                obj, end = dec.raw_decode(buf, pos)
            except ValueError:
                if eof:
                    raise
                fill()
                continue
            if end >= len(buf) and not eof and not isinstance(obj, dict):
                fill()
                continue
            pos = end
            yield obj


def _read(path):
    if FORMAT == "csv":
        return _read_delimited(path, ",")
    if FORMAT == "tsv":
        return _read_delimited(path, "\t")
    if FORMAT == "jsonl":
        return _read_jsonl(path)
    return _read_json_array(path)


class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = max(1, int(buffer))
        self.cache_dir = cache_dir

    def __call__(self, path):
        if self.cache_dir is None:
            return self._compute(path)
        return self._cached(path)

    def _batches(self, path):
        batch = []
        for row in _read(path):
            batch.append(row)
            if len(batch) >= self.buffer:
                yield batch
                batch = []
        if batch:
            yield batch

    def _compute(self, path):
        eng = _Full()
        for batch in self._batches(path):
            for row in batch:
                for out in eng.push(row):
                    yield out
        for out in eng.finish():
            yield out

    def _cached(self, path):
        apath = os.path.abspath(path)
        key = hashlib.sha256(apath.encode("utf-8")).hexdigest()[:32]
        d = os.path.join(self.cache_dir, key)
        os.makedirs(d, exist_ok=True)
        state_p = os.path.join(d, "state.json")
        st = os.stat(path)
        sig = [apath, st.st_size, st.st_mtime_ns, SPEC_HASH]
        snap = None
        try:
            with open(state_p, encoding="utf-8") as f:
                snap = json.load(f)
        except (OSError, ValueError):
            snap = None
        if not isinstance(snap, dict) or snap.get("sig") != sig:
            snap = None

        def save(consumed, eng, outbox=(), eof=False):
            tmp = state_p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"sig": sig, "consumed": consumed, "eof": eof, "outbox": list(outbox),
                           "engine": None if eng is None else eng.dump()}, f)
            os.replace(tmp, state_p)

        if snap is not None and snap.get("eof") and not snap.get("outbox"):
            # everything was delivered by a previous run: start over next time
            save(0, None)
            return
        if snap is not None and snap.get("engine") is not None:
            eng = _Full(snap["engine"])
            skip = int(snap.get("consumed", 0))
            outbox = list(snap.get("outbox") or [])
            eof = bool(snap.get("eof"))
        else:
            eng = _Full()
            skip = 0
            outbox = []
            eof = False
        save(skip, eng, outbox, eof)

        def emit(consumed, outs, eof):
            # the snapshot records outputs computed but not yet delivered, so an
            # interruption between two of them loses nothing
            for k, out in enumerate(outs):
                save(consumed, eng, outs[k + 1:], eof)
                yield out

        yield from emit(skip, outbox, eof)
        if not eof:
            consumed = 0
            for batch in self._batches(path):
                for row in batch:
                    if consumed < skip:
                        consumed += 1
                        continue
                    outs = eng.push(row)
                    consumed += 1
                    if outs:
                        yield from emit(consumed, outs, False)
                    elif consumed % 64 == 0:
                        save(consumed, eng)
            yield from emit(consumed, eng.finish(), True)
        save(0, None)
'''

JS_TEMPLATE = r'''"use strict";
// Generated by dynamic_buffer.py - do not edit.

const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const { StringDecoder } = require("string_decoder");

const SPEC = __SPEC__;
const SPEC_HASH = __HASH__;
const FORMAT = SPEC.format;
const TEXT = FORMAT === "csv" || FORMAT === "tsv";

function num(v) {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "string") {
    const s = v.trim();
    if (!s) return null;
    if (!/^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/.test(s) && !/^[+-]?(inf|infinity|nan)$/i.test(s)) return null;
    const f = Number(s);
    return Number.isFinite(f) ? f : null;
  }
  return null;
}

function normKey(v) {
  if (v === null || v === undefined) return "z:";
  if (typeof v === "boolean") return "b:" + v;
  if (typeof v === "number") return "n:" + v;
  return "s:" + String(v);
}

function text(v) {
  if (v === null || v === undefined) return "";
  if (typeof v === "boolean") return v ? "true" : "false";
  return String(v);
}

function evalExpr(e, row, prev, next) {
  const t = e.type;
  if (t === "true") return true;
  if (t === "and") return e.args.every((a) => evalExpr(a, row, prev, next));
  if (t === "or") return e.args.some((a) => evalExpr(a, row, prev, next));
  if (t === "not") return !evalExpr(e.arg, row, prev, next);
  const rel = e.row || "cur";
  if (t === "same" || t === "diff") {
    const nb = rel === "prev" ? prev : next;
    if (nb === null || nb === undefined) return false;
    return (normKey(row[e.col]) === normKey(nb[e.col])) === (t === "same");
  }
  if (rel !== "cur") {
    row = rel === "prev" ? prev : next;
    if (row === null || row === undefined) return false;
  }
  const v = row[e.col];
  const op = e.op;
  if (e.numeric) {
    const x = num(v);
    const c = e.value;
    if (x === null) return op === "!=";
    switch (op) {
      case ">=": return x >= c;
      case ">": return x > c;
      case "<=": return x <= c;
      case "<": return x < c;
      case "==": return x === c;
      default: return x !== c;
    }
  }
  const eq = normKey(v) === normKey(e.value);
  return op === "==" ? eq : !eq;
}

function round10(x) {
  const y = parseFloat(x.toFixed(10));
  return y === 0 ? 0 : y;
}

function applyT(t, row) {
  switch (t.kind) {
    case "copy": { const v = row[t.src]; return v === undefined ? null : v; }
    case "const": return t.value;
    case "str": {
      let v = row[t.src];
      if (typeof v !== "string") return v === undefined ? null : v;
      for (const op of t.ops) {
        if (op === "strip") v = v.trim();
        else if (op === "lower") v = v.toLowerCase();
        else if (op === "upper") v = v.toUpperCase();
      }
      return t.prefix + v + t.suffix;
    }
    case "linear": {
      const x = num(row[t.src]);
      if (x === null) return TEXT ? "" : null;
      const y = round10(t.a * x + t.b);
      if (t.mode === "str") return String(y);
      return y;
    }
    case "split": {
      const parts = text(row[t.src]).split(t.sep);
      let i = t.index;
      if (i < 0) i += parts.length;
      if (i >= 0 && i < parts.length) return parts[i];
      return TEXT ? "" : null;
    }
    case "concat":
      return text(row[t.srcs[0]]) + t.sep + text(row[t.srcs[1]]);
    default:
      return null;
  }
}

const STATEFUL = ["prefix", "window", "segment", "fsm"];

function fmtNum(y, mode) {
  y = round10(y);
  if (mode === "str") return String(y);
  return y;
}

function initState(t) {
  switch (t.kind) {
    case "prefix": return { s: 0, n: 0 };
    case "window": return { buf: [] };
    case "segment": return { seg: 0, prev: null, has: false };
    default: return { cur: t.initial };
  }
}

function contrib(t, row) {
  if (t.pred !== null && t.pred !== undefined) return evalExpr(t.pred, row) ? 1 : 0;
  if (t.src === null || t.src === undefined) return 1;
  const x = num(row[t.src]);
  return x === null ? 0 : x;
}

function step(t, st, row) {
  if (t.kind === "prefix") {
    st.s += contrib(t, row);
    st.n += 1;
    const S = t.agg === "sum" ? st.s : st.s / st.n;
    return fmtNum(t.a * S + t.b, t.mode);
  }
  if (t.kind === "window") {
    st.buf.push(contrib(t, row));
    while (st.buf.length > t.w) st.buf.shift();
    let S = 0;
    for (const x of st.buf) S += x;
    if (t.agg === "mean") S = S / st.buf.length;
    return fmtNum(t.a * S + t.b, t.mode);
  }
  if (t.kind === "segment") {
    const cur = t.key.type === "col" ? normKey(row[t.key.col]) : !!evalExpr(t.key.expr, row);
    if (st.has) {
      if (t.trigger === "change" && cur !== st.prev) st.seg += 1;
      else if (t.trigger === "rise" && cur && !st.prev) st.seg += 1;
    }
    st.prev = cur;
    st.has = true;
    return fmtNum(st.seg + t.start, t.mode);
  }
  for (const [pred, label] of t.rules) {
    if (evalExpr(pred, row)) { st.cur = label; break; }
  }
  return st.cur;
}

function transform(row) {
  if (!evalExpr(SPEC.filter, row)) return null;
  const w = new Win(null);
  const wv = w.push(row).concat(w.finish())[0][1];
  const out = {};
  for (const [name, t] of SPEC.columns) {
    out[name] = t.kind === "win" ? wv[name] : STATEFUL.includes(t.kind) ? step(t, initState(t), row) : applyT(t, row);
  }
  return out;
}

class Engine {
  constructor(snap) {
    if (snap) {
      this.st = snap.st; this.prev = snap.prev; this.pend = snap.pend;
    } else {
      this.st = {};
      for (const [name, t] of SPEC.columns) if (STATEFUL.includes(t.kind)) this.st[name] = initState(t);
      this.prev = null;
      this.pend = null;
    }
  }
  dump() { return { st: this.st, prev: this.prev, pend: this.pend }; }
  push(row, wv) {
    const out = {};
    for (const [name, t] of SPEC.columns) {
      if (t.kind === "win") out[name] = wv[name];
      else if (STATEFUL.includes(t.kind)) out[name] = t.scope === "kept" ? null : step(t, this.st[name], row);
      else out[name] = applyT(t, row);
    }
    const res = this.decide(row);
    this.pend = [row, out];
    return res;
  }
  finish() {
    const res = this.decide(null);
    this.pend = null;
    return res;
  }
  decide(next) {
    if (this.pend === null) return [];
    const [raw, out] = this.pend;
    const keep = evalExpr(SPEC.filter, raw, this.prev, next);
    this.prev = raw;
    if (!keep) return [];
    const res = Object.assign({}, out);
    for (const [name, t] of SPEC.columns) {
      if (STATEFUL.includes(t.kind) && t.scope === "kept") res[name] = step(t, this.st[name], raw);
    }
    return [res];
  }
}

function gkey(row, part) { return JSON.stringify(part.map((c) => normKey(row[c]))); }

function wnum(t, row) {
  if (t.src === null || t.src === undefined) return 1;
  const x = num(row[t.src]);
  return x === null ? 0 : x;
}

function wagg(vals, fn) {
  if (fn === "median") {
    const s = vals.slice().sort((a, b) => a - b);
    return s[Math.floor((s.length - 1) / 2)];
  }
  let t = 0;
  for (const v of vals) t += v;
  return fn === "mean" ? t / vals.length : t;
}

function wreset(seg, prev, row) {
  if (seg.type === "gap") {
    const x = num(row[seg.col]);
    if (x === null || prev === null || prev === undefined) return false;
    let d = x - prev;
    if (seg.abs) d = Math.abs(d);
    return d >= seg.thr;
  }
  return evalExpr(seg.expr, row);
}

class Win {
  constructor(snap) {
    this.cols = SPEC.columns.filter(([, t]) => t.kind === "win");
    if (snap) this.s = snap;
    else {
      const c = {};
      for (const [name] of this.cols) c[name] = { g: {}, h: [], bk: null, blk: [] };
      this.s = { n: 0, q0: 0, q: [], c };
    }
  }
  dump() { return this.s; }
  set(i, name, t, v) { this.s.q[i - this.s.q0][1][name] = fmtNum(v, t.mode); }
  push(row) {
    const i = this.s.n++;
    this.s.q.push([row, {}]);
    for (const [name, t] of this.cols) this.step(name, t, i, row);
    return this.drain();
  }
  finish() {
    for (const [name, t] of this.cols) this.end(name, t);
    return this.drain();
  }
  drain() {
    const q = this.s.q;
    let k = 0;
    while (k < q.length && Object.keys(q[k][1]).length === this.cols.length) k++;
    const out = q.splice(0, k);
    this.s.q0 += k;
    return out;
  }
  flush(name, t) {
    const c = this.s.c[name];
    let vals = c.blk.map((e) => e[1]);
    if (t.fn === "dense_rank") vals = Array.from(new Set(vals));
    for (const [j, x] of c.blk) {
      let better = 0;
      for (const v of vals) if (t.desc ? v > x : v < x) better++;
      this.set(j, name, t, 1 + better);
    }
    c.blk = [];
  }
  end(name, t) {
    if (t.fn === "rank" || t.fn === "dense_rank") { this.flush(name, t); return; }
    const c = this.s.c[name];
    for (const key of Object.keys(c.g)) this.close(name, t, c.g[key]);
  }
  close(name, t, g) {
    if (t.full) {
      const vals = g.blk.map((e) => e[1]);
      if (vals.length) {
        const v = wagg(vals, t.fn);
        for (const [j] of g.blk) this.set(j, name, t, v);
      }
      g.blk = [];
    } else if ((t.R || 0) > 0) {
      const w = g.w;
      const n = w.length;
      for (let p = n - g.u; p < n; p++) {
        this.set(w[p][0], name, t, wagg(w.slice(Math.max(0, p - t.L)).map((e) => e[1]), t.fn));
      }
      g.u = 0;
    }
  }
  step(name, t, i, row) {
    const c = this.s.c[name];
    const fn = t.fn;
    if (fn === "rank" || fn === "dense_rank") {
      const key = gkey(row, t.part);
      if (c.bk !== null && key !== c.bk) this.flush(name, t);
      c.bk = key;
      c.blk.push([i, wnum(t, row)]);
      return;
    }
    const key = gkey(row, t.part);
    let g = c.g[key];
    const seg = t.seg;
    if (g === undefined) {
      g = c.g[key] = { seg: 1, cnt: 0, h: [], sum: 0, prev: null, w: [], u: 0, blk: [] };
    } else if (seg && wreset(seg, g.prev, row)) {
      this.close(name, t, g);
      g.seg += 1; g.cnt = 0; g.h = []; g.sum = 0; g.w = []; g.u = 0; g.blk = [];
    }
    if (seg && seg.type === "gap") g.prev = num(row[seg.col]);
    g.cnt += 1;
    if (t.full) { g.blk.push([i, wnum(t, row)]); return; }
    if ((t.R || 0) > 0) {
      const w = g.w;
      w.push([i, wnum(t, row)]);
      g.u += 1;
      if (g.u > t.R) {
        const p = w.length - 1 - t.R;
        this.set(w[p][0], name, t, wagg(w.slice(Math.max(0, p - t.L), p + t.R + 1).map((e) => e[1]), t.fn));
        g.u -= 1;
      }
      const keep = t.L + t.R;
      if (w.length > keep) w.splice(0, w.length - keep);
      return;
    }
    let v;
    if (fn === "rownum") v = g.cnt + t.b;
    else if (fn === "segid") v = g.seg + t.b;
    else {
      const x = wnum(t, row);
      if (t.L === null || t.L === undefined) {
        g.sum += x;
        v = fn === "sum" ? g.sum : g.sum / g.cnt;
      } else {
        g.h.push(x);
        if (g.h.length > t.L + 1) g.h.shift();
        v = wagg(g.h, fn);
      }
    }
    this.set(i, name, t, v);
  }
}

class Full {
  constructor(snap) {
    this.win = new Win(snap ? snap.win : null);
    this.eng = new Engine(snap ? snap.eng : null);
  }
  dump() { return { win: this.win.dump(), eng: this.eng.dump() }; }
  push(row) {
    const out = [];
    for (const [r, wv] of this.win.push(row)) out.push(...this.eng.push(r, wv));
    return out;
  }
  finish() {
    const out = [];
    for (const [r, wv] of this.win.finish()) out.push(...this.eng.push(r, wv));
    return out.concat(this.eng.finish());
  }
}

function* readChunks(file) {
  const fd = fs.openSync(file, "r");
  const decoder = new StringDecoder("utf8");
  const buf = Buffer.alloc(65536);
  let first = true;
  try {
    while (true) {
      const n = fs.readSync(fd, buf, 0, buf.length, null);
      if (n === 0) break;
      let s = decoder.write(buf.subarray(0, n));
      if (first && s.length) {
        if (s.charCodeAt(0) === 0xfeff) s = s.slice(1);
        first = false;
      }
      if (s) yield s;
    }
    const rest = decoder.end();
    if (rest) yield rest;
  } finally {
    fs.closeSync(fd);
  }
}

function* readLines(file) {
  let pending = "";
  for (const chunk of readChunks(file)) {
    pending += chunk;
    let idx;
    while ((idx = pending.indexOf("\n")) !== -1) {
      let line = pending.slice(0, idx);
      pending = pending.slice(idx + 1);
      if (line.endsWith("\r")) line = line.slice(0, -1);
      yield line;
    }
  }
  if (pending.length) {
    if (pending.endsWith("\r")) pending = pending.slice(0, -1);
    yield pending;
  }
}

function parseCsvLine(line) {
  const out = [];
  let cur = "";
  let i = 0;
  let inQ = false;
  while (i < line.length) {
    const ch = line[i];
    if (inQ) {
      if (ch === '"') {
        if (line[i + 1] === '"') { cur += '"'; i += 2; continue; }
        inQ = false; i++; continue;
      }
      cur += ch; i++; continue;
    }
    if (ch === '"' && cur === "") { inQ = true; i++; continue; }
    if (ch === ",") { out.push(cur); cur = ""; i++; continue; }
    cur += ch; i++;
  }
  out.push(cur);
  return out;
}

function* readDelimited(file, delim) {
  let header = null;
  for (const line of readLines(file)) {
    if (header === null) {
      if (line === "") continue;
      header = delim === "," ? parseCsvLine(line) : line.split("\t");
      continue;
    }
    if (line === "") continue;
    const rec = delim === "," ? parseCsvLine(line) : line.split("\t");
    const row = {};
    header.forEach((h, i) => { row[h] = i < rec.length ? rec[i] : ""; });
    yield row;
  }
}

function* readJsonl(file) {
  for (const line of readLines(file)) {
    if (line.trim()) yield JSON.parse(line);
  }
}

function* readJsonArray(file) {
  let depth = 0;
  let inStr = false;
  let esc = false;
  let started = false;
  let cur = "";
  for (const chunk of readChunks(file)) {
    let start = depth > 0 ? 0 : -1;
    for (let i = 0; i < chunk.length; i++) {
      const ch = chunk[i];
      if (!started) {
        if (ch === "[") started = true;
        continue;
      }
      if (inStr) {
        if (esc) esc = false;
        else if (ch === "\\") esc = true;
        else if (ch === '"') inStr = false;
        continue;
      }
      if (ch === '"') { inStr = true; continue; }
      if (ch === "{") {
        if (depth === 0) { start = i; cur = ""; }
        depth++;
      } else if (ch === "}") {
        depth--;
        if (depth === 0) {
          cur += chunk.slice(start, i + 1);
          yield JSON.parse(cur);
          cur = "";
          start = -1;
        }
      }
    }
    if (depth > 0 && start >= 0) cur += chunk.slice(start);
  }
}

function readRows(file) {
  if (FORMAT === "csv") return readDelimited(file, ",");
  if (FORMAT === "tsv") return readDelimited(file, "\t");
  if (FORMAT === "jsonl") return readJsonl(file);
  return readJsonArray(file);
}

function* batches(file, bufferSize) {
  let batch = [];
  for (const row of readRows(file)) {
    batch.push(row);
    if (batch.length >= bufferSize) { yield batch; batch = []; }
  }
  if (batch.length) yield batch;
}

function* compute(file, bufferSize) {
  const eng = new Full(null);
  for (const batch of batches(file, bufferSize)) {
    for (const row of batch) yield* eng.push(row);
  }
  yield* eng.finish();
}

function* cached(file, bufferSize, cacheDir) {
  const apath = path.resolve(file);
  const key = crypto.createHash("sha256").update(apath, "utf8").digest("hex").slice(0, 32);
  const d = path.join(cacheDir, key);
  fs.mkdirSync(d, { recursive: true });
  const stateP = path.join(d, "state.json");
  const st = fs.statSync(file);
  const sig = JSON.stringify([apath, st.size, String(st.mtimeMs), SPEC_HASH]);
  let snap = null;
  try { snap = JSON.parse(fs.readFileSync(stateP, "utf8")); } catch (e) { snap = null; }
  if (!snap || typeof snap !== "object" || snap.sig !== sig) snap = null;
  const save = (consumed, eng, outbox, eof) => {
    const data = { sig, consumed, eof: !!eof, outbox: outbox || [], engine: eng ? eng.dump() : null };
    fs.writeFileSync(stateP + ".tmp", JSON.stringify(data));
    fs.renameSync(stateP + ".tmp", stateP);
  };
  if (snap && snap.eof && !(snap.outbox && snap.outbox.length)) { save(0, null, [], false); return; }
  let eng;
  let skip = 0;
  let outbox = [];
  let eof = false;
  if (snap && snap.engine) {
    eng = new Full(snap.engine); skip = snap.consumed | 0;
    outbox = snap.outbox || []; eof = !!snap.eof;
  } else eng = new Full(null);
  save(skip, eng, outbox, eof);
  // the snapshot records outputs computed but not yet delivered
  function* emit(consumed, outs, atEof) {
    for (let k = 0; k < outs.length; k++) {
      save(consumed, eng, outs.slice(k + 1), atEof);
      yield outs[k];
    }
  }
  yield* emit(skip, outbox, eof);
  if (!eof) {
    let consumed = 0;
    for (const batch of batches(file, bufferSize)) {
      for (const row of batch) {
        if (consumed < skip) { consumed++; continue; }
        const outs = eng.push(row);
        consumed++;
        if (outs.length) yield* emit(consumed, outs, false);
        else if (consumed % 64 === 0) save(consumed, eng, [], false);
      }
    }
    yield* emit(consumed, eng.finish(), true);
  }
  save(0, null, [], false);
}

function DynamicPreprocessor(options, maybeCacheDir) {
  let opts = options;
  if (typeof opts === "number") opts = { buffer: opts, cache_dir: maybeCacheDir };
  opts = opts || {};
  const bufferSize = Math.max(1, (opts.buffer | 0) || 1);
  const cacheDir = opts.cache_dir === undefined ? (opts.cacheDir === undefined ? null : opts.cacheDir) : opts.cache_dir;
  const run = function (file) {
    if (cacheDir === null || cacheDir === undefined) return compute(file, bufferSize);
    return cached(file, bufferSize, cacheDir);
  };
  run.process = run;
  run.buffer = bufferSize;
  run.cache_dir = cacheDir;
  return run;
}

module.exports = { DynamicPreprocessor, transform, SPEC };
module.exports.default = DynamicPreprocessor;
'''


CPP_HEADER_TEMPLATE = r'''// Generated by dynamic_buffer.py - do not edit.
#pragma once
#include <cstddef>
#include <map>
#include <memory>
#include <optional>
#include <string>

namespace @@NS@@ {

enum class ValueType {
    Null,
    Bool,
    Int,
    Double,
    String
};

struct Value {
    ValueType type;
    bool bool_value;
    long long int_value;
    double double_value;
    std::string string_value;
};

inline bool operator==(const Value& a, const Value& b) {
    if (a.type != b.type) return false;
    switch (a.type) {
        case ValueType::Null: return true;
        case ValueType::Bool: return a.bool_value == b.bool_value;
        case ValueType::Int: return a.int_value == b.int_value;
        case ValueType::Double: return a.double_value == b.double_value;
        case ValueType::String: return a.string_value == b.string_value;
    }
    return false;
}

inline bool operator!=(const Value& a, const Value& b) { return !(a == b); }

using Row = std::map<std::string, Value>;

class DynamicPreprocessor {
public:
    // No caching
    explicit DynamicPreprocessor(std::size_t buffer);

    // With caching
    DynamicPreprocessor(std::size_t buffer, const std::string& cache_dir);

    ~DynamicPreprocessor();
    DynamicPreprocessor(DynamicPreprocessor&& other) noexcept;
    DynamicPreprocessor& operator=(DynamicPreprocessor&& other) noexcept;
    DynamicPreprocessor(const DynamicPreprocessor&) = delete;
    DynamicPreprocessor& operator=(const DynamicPreprocessor&) = delete;

    // Open a data file (same format/schema as the sample input).
    // Resets the internal stream/state to the start of this file (or to the
    // cached resume point when a cache_dir is configured).
    void open(const std::string& path);

    // Get next transformed row. Returns false when the stream is exhausted.
    bool next(Row& out);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace @@NS@@
'''

CPP_SOURCE_TEMPLATE = r'''// Generated by dynamic_buffer.py - do not edit.
#include "dynamic_preprocessor.h"

#include <cctype>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
#include <deque>
#include <map>
#include <filesystem>
#include <fstream>
#include <istream>
#include <sstream>
#include <stdexcept>
#include <utility>
#include <vector>

namespace @@NS@@ {
namespace {

const char* const SPEC_JSON = R"DBSPEC(@@SPEC@@)DBSPEC";
const char* const SPEC_HASH = "@@HASH@@";

// ------------------------------------------------------------------ JSON

struct J {
    enum T { NUL, BOOL, INT, DBL, STR, ARR, OBJ } t = NUL;
    bool b = false;
    long long i = 0;
    double d = 0.0;
    std::string s;
    std::vector<J> a;
    std::vector<std::pair<std::string, J>> o;

    const J* get(const std::string& k) const {
        if (t != OBJ) return nullptr;
        for (const auto& p : o)
            if (p.first == k) return &p.second;
        return nullptr;
    }
    bool has(const std::string& k) const {
        const J* x = get(k);
        return x != nullptr && x->t != NUL;
    }
    std::string str(const std::string& k, const std::string& def = "") const {
        const J* x = get(k);
        return (x && x->t == STR) ? x->s : def;
    }
    double num(const std::string& k, double def) const {
        const J* x = get(k);
        if (!x) return def;
        if (x->t == INT) return static_cast<double>(x->i);
        if (x->t == DBL) return x->d;
        return def;
    }
    bool boolean(const std::string& k) const {
        const J* x = get(k);
        return x && x->t == BOOL && x->b;
    }
};

J jnull() { return J(); }
J jbool(bool v) { J j; j.t = J::BOOL; j.b = v; return j; }
J jint(long long v) { J j; j.t = J::INT; j.i = v; return j; }
J jdbl(double v) { J j; j.t = J::DBL; j.d = v; return j; }
J jstr(const std::string& v) { J j; j.t = J::STR; j.s = v; return j; }
J jarr() { J j; j.t = J::ARR; return j; }
J jobj() { J j; j.t = J::OBJ; return j; }

[[noreturn]] void jfail(const char* m) { throw std::runtime_error(std::string("invalid JSON: ") + m); }

void skip_ws(std::istream& in) {
    int c;
    while ((c = in.peek()) != EOF && (c == ' ' || c == '\t' || c == '\r' || c == '\n')) in.get();
}

void put_utf8(std::string& o, unsigned cp) {
    if (cp > 0x10FFFF || (cp >= 0xD800 && cp < 0xE000)) cp = 0xFFFD;
    if (cp < 0x80) {
        o += static_cast<char>(cp);
    } else if (cp < 0x800) {
        o += static_cast<char>(0xC0 | (cp >> 6));
        o += static_cast<char>(0x80 | (cp & 0x3F));
    } else if (cp < 0x10000) {
        o += static_cast<char>(0xE0 | (cp >> 12));
        o += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
        o += static_cast<char>(0x80 | (cp & 0x3F));
    } else {
        o += static_cast<char>(0xF0 | (cp >> 18));
        o += static_cast<char>(0x80 | ((cp >> 12) & 0x3F));
        o += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
        o += static_cast<char>(0x80 | (cp & 0x3F));
    }
}

unsigned hex4(std::istream& in) {
    unsigned v = 0;
    for (int k = 0; k < 4; ++k) {
        int c = in.get();
        unsigned d;
        if (c >= '0' && c <= '9') d = static_cast<unsigned>(c - '0');
        else if (c >= 'a' && c <= 'f') d = static_cast<unsigned>(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') d = static_cast<unsigned>(c - 'A' + 10);
        else jfail("bad \\u escape");
        v = v * 16 + d;
    }
    return v;
}

std::string parse_str(std::istream& in) {
    std::string o;
    for (;;) {
        int c = in.get();
        if (c == EOF) jfail("unterminated string");
        if (c == '"') break;
        if (c != '\\') { o += static_cast<char>(c); continue; }
        int e = in.get();
        switch (e) {
            case '"': o += '"'; break;
            case '\\': o += '\\'; break;
            case '/': o += '/'; break;
            case 'b': o += '\b'; break;
            case 'f': o += '\f'; break;
            case 'n': o += '\n'; break;
            case 'r': o += '\r'; break;
            case 't': o += '\t'; break;
            case 'u': {
                unsigned cp = hex4(in);
                if (cp >= 0xD800 && cp < 0xDC00) {
                    if (in.peek() == '\\') {
                        in.get();
                        if (in.get() != 'u') jfail("bad surrogate");
                        unsigned lo = hex4(in);
                        if (lo >= 0xDC00 && lo < 0xE000) {
                            cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                        } else {
                            put_utf8(o, 0xFFFD);
                            cp = lo;
                        }
                    } else {
                        cp = 0xFFFD;
                    }
                }
                put_utf8(o, cp);
                break;
            }
            default: jfail("bad escape");
        }
    }
    return o;
}

std::string parse_word(std::istream& in) {
    std::string w;
    while (std::isalpha(in.peek())) w += static_cast<char>(in.get());
    return w;
}

J parse_val(std::istream& in) {
    skip_ws(in);
    int c = in.peek();
    if (c == EOF) jfail("unexpected end");
    if (c == '{') {
        in.get();
        J v = jobj();
        skip_ws(in);
        if (in.peek() == '}') { in.get(); return v; }
        for (;;) {
            skip_ws(in);
            if (in.get() != '"') jfail("expected key");
            std::string k = parse_str(in);
            skip_ws(in);
            if (in.get() != ':') jfail("expected ':'");
            J x = parse_val(in);
            bool found = false;
            for (auto& p : v.o)
                if (p.first == k) { p.second = x; found = true; }
            if (!found) v.o.emplace_back(k, std::move(x));
            skip_ws(in);
            int d = in.get();
            if (d == ',') continue;
            if (d == '}') break;
            jfail("bad object");
        }
        return v;
    }
    if (c == '[') {
        in.get();
        J v = jarr();
        skip_ws(in);
        if (in.peek() == ']') { in.get(); return v; }
        for (;;) {
            v.a.push_back(parse_val(in));
            skip_ws(in);
            int d = in.get();
            if (d == ',') continue;
            if (d == ']') break;
            jfail("bad array");
        }
        return v;
    }
    if (c == '"') {
        in.get();
        return jstr(parse_str(in));
    }
    if (c == '-' || (c >= '0' && c <= '9')) {
        std::string w;
        bool flt = false;
        for (;;) {
            int d = in.peek();
            if ((d >= '0' && d <= '9') || d == '-' || d == '+') {
                w += static_cast<char>(in.get());
            } else if (d == '.' || d == 'e' || d == 'E') {
                flt = true;
                w += static_cast<char>(in.get());
            } else if (d == 'I' && w == "-") {
                if (parse_word(in) != "Infinity") jfail("bad literal");
                return jdbl(-INFINITY);
            } else {
                break;
            }
        }
        if (!flt) {
            errno = 0;
            char* end = nullptr;
            long long x = std::strtoll(w.c_str(), &end, 10);
            if (errno == 0 && end && *end == '\0') return jint(x);
        }
        char* end = nullptr;
        double x = std::strtod(w.c_str(), &end);
        if (!end || *end != '\0') jfail("bad number");
        return jdbl(x);
    }
    std::string w = parse_word(in);
    if (w == "true") return jbool(true);
    if (w == "false") return jbool(false);
    if (w == "null") return jnull();
    if (w == "NaN") return jdbl(NAN);
    if (w == "Infinity") return jdbl(INFINITY);
    jfail("bad literal");
}

J parse_text(const std::string& s) {
    std::istringstream in(s);
    return parse_val(in);
}

void dump_str(std::string& o, const std::string& s) {
    o += '"';
    for (unsigned char c : s) {
        if (c == '"') o += "\\\"";
        else if (c == '\\') o += "\\\\";
        else if (c < 0x20) {
            char buf[8];
            std::snprintf(buf, sizeof buf, "\\u%04x", c);
            o += buf;
        } else o += static_cast<char>(c);
    }
    o += '"';
}

std::string dump_double(double d) {
    if (std::isnan(d)) return "NaN";
    if (std::isinf(d)) return d > 0 ? "Infinity" : "-Infinity";
    char buf[64];
    std::snprintf(buf, sizeof buf, "%.17g", d);
    std::string s(buf);
    if (s.find_first_of(".eE") == std::string::npos) s += ".0";
    return s;
}

void dump(std::string& o, const J& v) {
    switch (v.t) {
        case J::NUL: o += "null"; break;
        case J::BOOL: o += v.b ? "true" : "false"; break;
        case J::INT: o += std::to_string(v.i); break;
        case J::DBL: o += dump_double(v.d); break;
        case J::STR: dump_str(o, v.s); break;
        case J::ARR: {
            o += '[';
            for (std::size_t k = 0; k < v.a.size(); ++k) {
                if (k) o += ',';
                dump(o, v.a[k]);
            }
            o += ']';
            break;
        }
        case J::OBJ: {
            o += '{';
            for (std::size_t k = 0; k < v.o.size(); ++k) {
                if (k) o += ',';
                dump_str(o, v.o[k].first);
                o += ':';
                dump(o, v.o[k].second);
            }
            o += '}';
            break;
        }
    }
}

std::string dumps(const J& v) {
    std::string o;
    dump(o, v);
    return o;
}

// ------------------------------------------------------------------ values

Value vnull() { Value v; v.type = ValueType::Null; v.bool_value = false; v.int_value = 0; v.double_value = 0.0; return v; }
Value vbool(bool b) { Value v = vnull(); v.type = ValueType::Bool; v.bool_value = b; return v; }
Value vint(long long i) { Value v = vnull(); v.type = ValueType::Int; v.int_value = i; return v; }
Value vdbl(double d) { Value v = vnull(); v.type = ValueType::Double; v.double_value = d; return v; }
Value vstr(const std::string& s) { Value v = vnull(); v.type = ValueType::String; v.string_value = s; return v; }

const Value& null_value() {
    static const Value n = vnull();
    return n;
}

Value from_j(const J& j) {
    switch (j.t) {
        case J::NUL: return vnull();
        case J::BOOL: return vbool(j.b);
        case J::INT: return vint(j.i);
        case J::DBL: return vdbl(j.d);
        case J::STR: return vstr(j.s);
        default: return vstr(dumps(j));
    }
}

J to_j(const Value& v) {
    switch (v.type) {
        case ValueType::Null: return jnull();
        case ValueType::Bool: return jbool(v.bool_value);
        case ValueType::Int: return jint(v.int_value);
        case ValueType::Double: return jdbl(v.double_value);
        case ValueType::String: return jstr(v.string_value);
    }
    return jnull();
}

Row row_from_j(const J& j) {
    Row r;
    if (j.t == J::OBJ)
        for (const auto& p : j.o) r[p.first] = from_j(p.second);
    return r;
}

J row_to_j(const Row& r) {
    J j = jobj();
    for (const auto& p : r) j.o.emplace_back(p.first, to_j(p.second));
    return j;
}

const Value& getv(const Row& r, const std::string& k) {
    auto it = r.find(k);
    return it == r.end() ? null_value() : it->second;
}

bool is_py_space(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f' || (c >= 0x1c && c <= 0x1f);
}

std::string py_strip(const std::string& s) {
    std::size_t b = 0, e = s.size();
    while (b < e && is_py_space(static_cast<unsigned char>(s[b]))) ++b;
    while (e > b && is_py_space(static_cast<unsigned char>(s[e - 1]))) --e;
    return s.substr(b, e - b);
}

bool num_of(const Value& v, double& out) {
    switch (v.type) {
        case ValueType::Int: out = static_cast<double>(v.int_value); return true;
        case ValueType::Double: out = v.double_value; return true;
        case ValueType::String: {
            std::string s = py_strip(v.string_value);
            if (s.empty()) return false;
            if (s.find_first_of("xXpP") != std::string::npos) return false;
            char* end = nullptr;
            double f = std::strtod(s.c_str(), &end);
            if (!end || *end != '\0') return false;
            if (!std::isfinite(f)) return false;
            out = f;
            return true;
        }
        default: return false;
    }
}

std::string norm(const Value& v) {
    switch (v.type) {
        case ValueType::Null: return "z";
        case ValueType::Bool: return v.bool_value ? "b1" : "b0";
        case ValueType::Int:
        case ValueType::Double: {
            double d = v.type == ValueType::Int ? static_cast<double>(v.int_value) : v.double_value;
            if (d == 0) d = 0.0;
            char buf[64];
            std::snprintf(buf, sizeof buf, "%.17g", d);
            return std::string("n") + buf;
        }
        case ValueType::String: return "s" + v.string_value;
    }
    return "z";
}

bool is_integral(double y) { return std::isfinite(y) && std::floor(y) == y; }

std::string int_text(double y) {
    if (y == 0) return "0";
    char buf[400];
    std::snprintf(buf, sizeof buf, "%.0f", y);
    return buf;
}

std::string py_repr(double y) {
    if (std::isnan(y)) return "nan";
    if (std::isinf(y)) return y > 0 ? "inf" : "-inf";
    if (y == 0) return std::signbit(y) ? "-0.0" : "0.0";
    char buf[64];
    for (int p = 1; p <= 17; ++p) {
        std::snprintf(buf, sizeof buf, "%.*e", p - 1, y);
        if (std::strtod(buf, nullptr) == y) break;
    }
    std::string s(buf);
    bool neg = !s.empty() && s[0] == '-';
    if (neg) s.erase(0, 1);
    std::size_t ep = s.find('e');
    std::string mant = s.substr(0, ep);
    int exp = std::atoi(s.c_str() + ep + 1);
    std::string digits;
    for (char c : mant)
        if (c != '.') digits += c;
    while (digits.size() > 1 && digits.back() == '0') digits.pop_back();
    std::string r;
    if (exp >= -4 && exp < 16) {
        if (exp >= 0) {
            std::size_t e = static_cast<std::size_t>(exp);
            if (digits.size() <= e + 1) r = digits + std::string(e + 1 - digits.size(), '0') + ".0";
            else r = digits.substr(0, e + 1) + "." + digits.substr(e + 1);
        } else {
            r = "0." + std::string(static_cast<std::size_t>(-exp - 1), '0') + digits;
        }
    } else {
        r = digits.substr(0, 1);
        if (digits.size() > 1) r += "." + digits.substr(1);
        char eb[16];
        std::snprintf(eb, sizeof eb, "e%c%02d", exp < 0 ? '-' : '+', exp < 0 ? -exp : exp);
        r += eb;
    }
    return neg ? "-" + r : r;
}

std::string text(const Value& v) {
    switch (v.type) {
        case ValueType::Null: return "";
        case ValueType::Bool: return v.bool_value ? "true" : "false";
        case ValueType::Int: return std::to_string(v.int_value);
        case ValueType::Double: return is_integral(v.double_value) ? int_text(v.double_value) : py_repr(v.double_value);
        case ValueType::String: return v.string_value;
    }
    return "";
}

double round10(double y) {
    if (!std::isfinite(y)) return y;
    char buf[512];
    std::snprintf(buf, sizeof buf, "%.10f", y);
    double r = std::strtod(buf, nullptr);
    return r == 0 ? 0.0 : r;
}

Value fmt_out(double y, const std::string& mode) {
    y = round10(y);
    if (mode == "str") return vstr(is_integral(y) ? int_text(y) : py_repr(y));
    if (mode == "intish" && is_integral(y) && std::fabs(y) < 9.2e18) return vint(static_cast<long long>(y));
    return vdbl(y);
}

// ------------------------------------------------------------------ spec

enum ExprType { E_TRUE, E_AND, E_OR, E_NOT, E_SAME, E_DIFF, E_CMP };

struct Expr {
    ExprType type = E_TRUE;
    std::vector<Expr> args;
    std::string col;
    int rel = 0;  // -1 prev, 0 current, 1 next
    std::string op;
    bool numeric = false;
    Value value = vnull();
    double cnum = 0.0;
};

Expr compile_expr(const J& e) {
    Expr x;
    std::string t = e.str("type");
    if (t == "true") { x.type = E_TRUE; return x; }
    if (t == "and" || t == "or") {
        x.type = t == "and" ? E_AND : E_OR;
        if (const J* a = e.get("args"))
            for (const auto& s : a->a) x.args.push_back(compile_expr(s));
        return x;
    }
    if (t == "not") {
        x.type = E_NOT;
        const J* a = e.get("arg");
        x.args.push_back(a ? compile_expr(*a) : Expr());
        return x;
    }
    std::string rel = e.str("row", "cur");
    x.col = e.str("col");
    if (t == "same" || t == "diff") {
        x.type = t == "same" ? E_SAME : E_DIFF;
        x.rel = rel == "prev" ? -1 : 1;
        return x;
    }
    x.type = E_CMP;
    x.rel = rel == "cur" ? 0 : (rel == "prev" ? -1 : 1);
    x.op = e.str("op", "==");
    x.numeric = e.boolean("numeric");
    if (const J* v = e.get("value")) x.value = from_j(*v);
    x.cnum = e.num("value", 0.0);
    return x;
}

bool eval(const Expr& e, const Row& row, const Row* prev, const Row* nxt) {
    switch (e.type) {
        case E_TRUE: return true;
        case E_AND:
            for (const auto& a : e.args)
                if (!eval(a, row, prev, nxt)) return false;
            return true;
        case E_OR:
            for (const auto& a : e.args)
                if (eval(a, row, prev, nxt)) return true;
            return false;
        case E_NOT: return !eval(e.args[0], row, prev, nxt);
        case E_SAME:
        case E_DIFF: {
            const Row* nb = e.rel < 0 ? prev : nxt;
            if (!nb) return false;
            bool eq = norm(getv(row, e.col)) == norm(getv(*nb, e.col));
            return eq == (e.type == E_SAME);
        }
        case E_CMP: {
            const Row* r = &row;
            if (e.rel != 0) {
                r = e.rel < 0 ? prev : nxt;
                if (!r) return false;
            }
            const Value& v = getv(*r, e.col);
            if (e.numeric) {
                double x;
                if (!num_of(v, x)) return e.op == "!=";
                double c = e.cnum;
                if (e.op == ">=") return x >= c;
                if (e.op == ">") return x > c;
                if (e.op == "<=") return x <= c;
                if (e.op == "<") return x < c;
                if (e.op == "==") return x == c;
                return x != c;
            }
            bool eq = norm(v) == norm(e.value);
            return e.op == "==" ? eq : !eq;
        }
    }
    return false;
}

enum Kind { K_COPY, K_CONST, K_STR, K_LINEAR, K_SPLIT, K_CONCAT, K_PREFIX, K_WINDOW, K_SEGMENT, K_FSM, K_WIN, K_OTHER };

struct Col {
    std::string name;
    Kind kind = K_OTHER;
    std::string src;
    bool has_src = false;
    std::string src2;
    std::vector<std::string> ops;
    std::string prefix, suffix;
    double a = 1.0, b = 0.0;
    std::string mode;
    std::string sep;
    long long index = 0;
    Value value = vnull();
    bool mean = false;
    std::size_t w = 1;
    bool has_pred = false;
    Expr pred;
    bool kept = false;
    bool key_is_col = false;
    std::string key_col;
    Expr key_expr;
    bool rise = false;
    double start = 0.0;
    Value initial = vnull();
    std::vector<std::pair<Expr, Value>> rules;
    std::vector<std::string> part;
    std::string wfn;
    long long L = -1, R = 0;
    bool desc = false;
    bool full = false;
    bool has_seg = false, seg_gap = false, seg_abs = false;
    std::string seg_col;
    double seg_thr = 0.0;
    Expr seg_expr;

    bool stateful() const { return kind == K_PREFIX || kind == K_WINDOW || kind == K_SEGMENT || kind == K_FSM; }
};

struct Spec {
    std::string format;
    bool text_fmt = false;
    std::vector<Col> cols;
    Expr filter;
};

Col compile_col(const std::string& name, const J& t) {
    Col c;
    c.name = name;
    std::string k = t.str("kind");
    c.src = t.str("src");
    c.has_src = t.has("src");
    c.mode = t.str("mode");
    c.a = t.num("a", 1.0);
    c.b = t.num("b", 0.0);
    if (k == "copy") c.kind = K_COPY;
    else if (k == "const") {
        c.kind = K_CONST;
        if (const J* v = t.get("value")) c.value = from_j(*v);
    } else if (k == "str") {
        c.kind = K_STR;
        if (const J* o = t.get("ops"))
            for (const auto& s : o->a) c.ops.push_back(s.s);
        c.prefix = t.str("prefix");
        c.suffix = t.str("suffix");
    } else if (k == "linear") c.kind = K_LINEAR;
    else if (k == "split") {
        c.kind = K_SPLIT;
        c.sep = t.str("sep");
        c.index = static_cast<long long>(t.num("index", 0.0));
    } else if (k == "concat") {
        c.kind = K_CONCAT;
        c.sep = t.str("sep");
        if (const J* s = t.get("srcs")) {
            if (s->a.size() > 0) c.src = s->a[0].s;
            if (s->a.size() > 1) c.src2 = s->a[1].s;
        }
    } else if (k == "prefix" || k == "window") {
        c.kind = k == "prefix" ? K_PREFIX : K_WINDOW;
        c.mean = t.str("agg") == "mean";
        double w = t.num("w", 1.0);
        c.w = w < 1 ? 1 : static_cast<std::size_t>(w);
        if (t.has("pred")) {
            c.has_pred = true;
            c.pred = compile_expr(*t.get("pred"));
        }
    } else if (k == "segment") {
        c.kind = K_SEGMENT;
        c.rise = t.str("trigger") == "rise";
        c.start = t.num("start", 0.0);
        if (const J* key = t.get("key")) {
            c.key_is_col = key->str("type") == "col";
            c.key_col = key->str("col");
            if (const J* ex = key->get("expr")) c.key_expr = compile_expr(*ex);
        }
    } else if (k == "win") {
        c.kind = K_WIN;
        c.wfn = t.str("fn");
        c.L = static_cast<long long>(t.num("L", -1.0));
        c.R = static_cast<long long>(t.num("R", 0.0));
        c.desc = t.boolean("desc");
        c.full = t.boolean("full");
        if (const J* p = t.get("part"))
            for (const auto& x : p->a) c.part.push_back(x.s);
        if (const J* sg = t.get("seg")) {
            if (sg->t == J::OBJ) {
                c.has_seg = true;
                c.seg_gap = sg->str("type") == "gap";
                c.seg_col = sg->str("col");
                c.seg_thr = sg->num("thr", 0.0);
                c.seg_abs = sg->boolean("abs");
                if (const J* ex = sg->get("expr")) c.seg_expr = compile_expr(*ex);
            }
        }
    } else if (k == "fsm") {
        c.kind = K_FSM;
        if (const J* v = t.get("initial")) c.initial = from_j(*v);
        if (const J* rs = t.get("rules"))
            for (const auto& r : rs->a)
                if (r.a.size() >= 2) c.rules.emplace_back(compile_expr(r.a[0]), from_j(r.a[1]));
    }
    c.kept = t.str("scope") == "kept";
    return c;
}

const Spec& spec() {
    static const Spec sp = [] {
        Spec s;
        J j = parse_text(SPEC_JSON);
        s.format = j.str("format");
        s.text_fmt = s.format == "csv" || s.format == "tsv";
        if (const J* cols = j.get("columns"))
            for (const auto& p : cols->a)
                if (p.a.size() >= 2) s.cols.push_back(compile_col(p.a[0].s, p.a[1]));
        if (const J* f = j.get("filter")) s.filter = compile_expr(*f);
        return s;
    }();
    return sp;
}

// ------------------------------------------------------------------ transforms

std::string apply_str_ops(std::string v, const std::vector<std::string>& ops) {
    for (const auto& op : ops) {
        if (op == "strip") v = py_strip(v);
        else if (op == "lower") { for (auto& ch : v) ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch))); }
        else if (op == "upper") { for (auto& ch : v) ch = static_cast<char>(std::toupper(static_cast<unsigned char>(ch))); }
    }
    return v;
}

Value apply(const Col& t, const Row& row, bool text_fmt) {
    switch (t.kind) {
        case K_COPY: return getv(row, t.src);
        case K_CONST: return t.value;
        case K_STR: {
            const Value& v = getv(row, t.src);
            if (v.type != ValueType::String) return v;
            return vstr(t.prefix + apply_str_ops(v.string_value, t.ops) + t.suffix);
        }
        case K_LINEAR: {
            double x;
            if (!num_of(getv(row, t.src), x)) return text_fmt ? vstr("") : vnull();
            return fmt_out(t.a * x + t.b, t.mode);
        }
        case K_SPLIT: {
            std::string s = text(getv(row, t.src));
            std::vector<std::string> parts;
            if (t.sep.empty()) {
                parts.push_back(s);
            } else {
                std::size_t pos = 0;
                for (;;) {
                    std::size_t f = s.find(t.sep, pos);
                    if (f == std::string::npos) { parts.push_back(s.substr(pos)); break; }
                    parts.push_back(s.substr(pos, f - pos));
                    pos = f + t.sep.size();
                }
            }
            long long n = static_cast<long long>(parts.size());
            long long i = t.index;
            if (i >= -n && i < n) return vstr(parts[static_cast<std::size_t>(i < 0 ? i + n : i)]);
            return text_fmt ? vstr("") : vnull();
        }
        case K_CONCAT: return vstr(text(getv(row, t.src)) + t.sep + text(getv(row, t.src2)));
        default: return vnull();
    }
}

struct CState {
    double s = 0.0;
    long long n = 0;
    std::deque<double> buf;
    long long seg = 0;
    std::string prev;
    bool has = false;
    Value cur = vnull();
};

CState init_state(const Col& t) {
    CState st;
    if (t.kind == K_FSM) st.cur = t.initial;
    return st;
}

double contrib(const Col& t, const Row& row) {
    if (t.has_pred) return eval(t.pred, row, nullptr, nullptr) ? 1.0 : 0.0;
    if (!t.has_src) return 1.0;
    double x;
    return num_of(getv(row, t.src), x) ? x : 0.0;
}

Value step(const Col& t, CState& st, const Row& row) {
    switch (t.kind) {
        case K_PREFIX: {
            st.s += contrib(t, row);
            st.n += 1;
            double S = t.mean ? st.s / static_cast<double>(st.n) : st.s;
            return fmt_out(t.a * S + t.b, t.mode);
        }
        case K_WINDOW: {
            st.buf.push_back(contrib(t, row));
            while (st.buf.size() > t.w) st.buf.pop_front();
            double S = 0.0;
            for (double x : st.buf) S += x;
            if (t.mean) S = S / static_cast<double>(st.buf.size());
            return fmt_out(t.a * S + t.b, t.mode);
        }
        case K_SEGMENT: {
            std::string cur = t.key_is_col ? norm(getv(row, t.key_col))
                                           : (eval(t.key_expr, row, nullptr, nullptr) ? "T" : "F");
            if (st.has) {
                if (!t.rise && cur != st.prev) st.seg += 1;
                else if (t.rise && cur == "T" && st.prev != "T") st.seg += 1;
            }
            st.prev = cur;
            st.has = true;
            return fmt_out(static_cast<double>(st.seg) + t.start, t.mode);
        }
        case K_FSM: {
            for (const auto& r : t.rules) {
                if (eval(r.first, row, nullptr, nullptr)) {
                    st.cur = r.second;
                    break;
                }
            }
            return st.cur;
        }
        default: return vnull();
    }
}

J state_to_j(const CState& st) {
    J j = jobj();
    j.o.emplace_back("s", jdbl(st.s));
    j.o.emplace_back("n", jint(st.n));
    J buf = jarr();
    for (double x : st.buf) buf.a.push_back(jdbl(x));
    j.o.emplace_back("buf", buf);
    j.o.emplace_back("seg", jint(st.seg));
    j.o.emplace_back("prev", jstr(st.prev));
    j.o.emplace_back("has", jbool(st.has));
    j.o.emplace_back("cur", to_j(st.cur));
    return j;
}

CState state_from_j(const J& j) {
    CState st;
    st.s = j.num("s", 0.0);
    st.n = static_cast<long long>(j.num("n", 0.0));
    if (const J* b = j.get("buf"))
        for (const auto& x : b->a) st.buf.push_back(x.t == J::INT ? static_cast<double>(x.i) : x.d);
    st.seg = static_cast<long long>(j.num("seg", 0.0));
    st.prev = j.str("prev");
    st.has = j.boolean("has");
    if (const J* c = j.get("cur")) st.cur = from_j(*c);
    return st;
}

// ------------------------------------------------------------------ engine

struct Engine {
    std::vector<CState> st;
    bool has_prev = false;
    Row prev;
    bool has_pend = false;
    Row pend_raw, pend_out;

    void reset() {
        const Spec& sp = spec();
        st.clear();
        for (const auto& c : sp.cols) st.push_back(init_state(c));
        has_prev = false;
        prev.clear();
        has_pend = false;
        pend_raw.clear();
        pend_out.clear();
    }

    bool push(const Row& raw, Row& out, const Row* wv = nullptr) {
        const Spec& sp = spec();
        Row o;
        for (std::size_t k = 0; k < sp.cols.size(); ++k) {
            const Col& c = sp.cols[k];
            if (c.kind == K_WIN) o[c.name] = wv ? getv(*wv, c.name) : vnull();
            else if (c.stateful()) o[c.name] = c.kept ? vnull() : step(c, st[k], raw);
            else o[c.name] = apply(c, raw, sp.text_fmt);
        }
        bool r = decide(&raw, out);
        pend_raw = raw;
        pend_out = std::move(o);
        has_pend = true;
        return r;
    }

    bool finish(Row& out) {
        bool r = decide(nullptr, out);
        has_pend = false;
        return r;
    }

    bool decide(const Row* nxt, Row& out) {
        if (!has_pend) return false;
        const Spec& sp = spec();
        bool keep = eval(sp.filter, pend_raw, has_prev ? &prev : nullptr, nxt);
        if (keep) {
            out = pend_out;
            for (std::size_t k = 0; k < sp.cols.size(); ++k) {
                const Col& c = sp.cols[k];
                if (c.stateful() && c.kept) out[c.name] = step(c, st[k], pend_raw);
            }
        }
        prev = pend_raw;
        has_prev = true;
        has_pend = false;
        return keep;
    }

    J dump_state() const {
        J j = jobj();
        J s = jarr();
        for (const auto& x : st) s.a.push_back(state_to_j(x));
        j.o.emplace_back("st", s);
        j.o.emplace_back("prev", has_prev ? row_to_j(prev) : jnull());
        if (has_pend) {
            J p = jarr();
            p.a.push_back(row_to_j(pend_raw));
            p.a.push_back(row_to_j(pend_out));
            j.o.emplace_back("pend", p);
        } else {
            j.o.emplace_back("pend", jnull());
        }
        return j;
    }

    void load_state(const J& j) {
        reset();
        if (const J* s = j.get("st"))
            for (std::size_t k = 0; k < s->a.size() && k < st.size(); ++k) st[k] = state_from_j(s->a[k]);
        const J* p = j.get("prev");
        has_prev = p && p->t == J::OBJ;
        if (has_prev) prev = row_from_j(*p);
        const J* q = j.get("pend");
        has_pend = q && q->t == J::ARR && q->a.size() == 2;
        if (has_pend) {
            pend_raw = row_from_j(q->a[0]);
            pend_out = row_from_j(q->a[1]);
        }
    }
};

// ------------------------------------------------------------------ window stage

struct WGroup {
    long long seg = 1, cnt = 0;
    std::deque<double> h;
    double sum = 0.0;
    bool has_prev = false;
    double prev = 0.0;
    std::deque<std::pair<long long, double>> w;
    long long u = 0;
    std::vector<std::pair<long long, double>> gb;
};

struct WCol {
    std::map<std::string, WGroup> g;
    std::deque<std::pair<long long, double>> h;
    bool has_bk = false;
    std::string bk;
    std::vector<std::pair<long long, double>> blk;
};

std::string wkey(const Row& row, const std::vector<std::string>& part) {
    std::string k;
    for (const auto& c : part) { k += norm(getv(row, c)); k += '\x1f'; }
    return k;
}

double wnum(const Col& t, const Row& row) {
    if (!t.has_src) return 1.0;
    double x;
    return num_of(getv(row, t.src), x) ? x : 0.0;
}

double wagg(std::vector<double> vals, const std::string& fn) {
    if (fn == "median") {
        std::sort(vals.begin(), vals.end());
        return vals[(vals.size() - 1) / 2];
    }
    double t = 0.0;
    for (double v : vals) t += v;
    return fn == "mean" ? t / static_cast<double>(vals.size()) : t;
}

struct Win {
    long long n = 0, q0 = 0;
    std::deque<std::pair<Row, Row>> q;
    std::vector<WCol> cs;
    std::size_t ncols = 0;

    void reset() {
        const Spec& sp = spec();
        n = q0 = 0;
        q.clear();
        cs.assign(sp.cols.size(), WCol());
        ncols = 0;
        for (const auto& c : sp.cols) if (c.kind == K_WIN) ++ncols;
    }

    void set(long long i, const Col& t, double v) {
        q[static_cast<std::size_t>(i - q0)].second[t.name] = fmt_out(v, t.mode);
    }

    void drain(std::vector<std::pair<Row, Row>>& out) {
        while (!q.empty() && q.front().second.size() == ncols) {
            out.push_back(std::move(q.front()));
            q.pop_front();
            ++q0;
        }
    }

    void flush(const Col& t, WCol& c) {
        std::vector<double> vals;
        for (const auto& e : c.blk) vals.push_back(e.second);
        if (t.wfn == "dense_rank") {
            std::sort(vals.begin(), vals.end());
            vals.erase(std::unique(vals.begin(), vals.end()), vals.end());
        }
        for (const auto& e : c.blk) {
            long long better = 0;
            for (double v : vals) if (t.desc ? v > e.second : v < e.second) ++better;
            set(e.first, t, static_cast<double>(1 + better));
        }
        c.blk.clear();
    }

    void close(const Col& t, WGroup& g) {
        if (t.full) {
            if (!g.gb.empty()) {
                std::vector<double> vals;
                for (const auto& e : g.gb) vals.push_back(e.second);
                double v = wagg(vals, t.wfn);
                for (const auto& e : g.gb) set(e.first, t, v);
            }
            g.gb.clear();
        } else if (t.R > 0) {
            long long n = static_cast<long long>(g.w.size());
            for (long long p = n - g.u; p < n; ++p) {
                std::vector<double> vals;
                for (long long k = std::max<long long>(0, p - t.L); k < n; ++k) vals.push_back(g.w[k].second);
                set(g.w[p].first, t, wagg(vals, t.wfn));
            }
            g.u = 0;
        }
    }

    void push(const Row& row, std::vector<std::pair<Row, Row>>& out) {
        const Spec& sp = spec();
        long long i = n++;
        q.emplace_back(row, Row());
        for (std::size_t k = 0; k < sp.cols.size(); ++k) {
            const Col& t = sp.cols[k];
            if (t.kind != K_WIN) continue;
            WCol& c = cs[k];
            if (t.wfn == "rank" || t.wfn == "dense_rank") {
                std::string key = wkey(row, t.part);
                if (c.has_bk && key != c.bk) flush(t, c);
                c.has_bk = true;
                c.bk = key;
                c.blk.emplace_back(i, wnum(t, row));
                continue;
            }
            std::string key = wkey(row, t.part);
            auto it = c.g.find(key);
            WGroup* g;
            if (it == c.g.end()) {
                g = &c.g[key];
            } else {
                g = &it->second;
                bool reset = false;
                if (t.has_seg) {
                    if (t.seg_gap) {
                        double x;
                        if (g->has_prev && num_of(getv(row, t.seg_col), x)) {
                            double d = x - g->prev;
                            if (t.seg_abs) d = std::fabs(d);
                            reset = d >= t.seg_thr;
                        }
                    } else {
                        reset = eval(t.seg_expr, row, nullptr, nullptr);
                    }
                }
                if (reset) {
                    close(t, *g);
                    g->seg += 1; g->cnt = 0; g->h.clear(); g->sum = 0.0;
                    g->w.clear(); g->u = 0; g->gb.clear();
                }
            }
            if (t.has_seg && t.seg_gap) {
                double x;
                g->has_prev = num_of(getv(row, t.seg_col), x);
                g->prev = g->has_prev ? x : 0.0;
            }
            g->cnt += 1;
            if (t.full) { g->gb.emplace_back(i, wnum(t, row)); continue; }
            if (t.R > 0) {
                g->w.emplace_back(i, wnum(t, row));
                g->u += 1;
                if (g->u > t.R) {
                    long long p = static_cast<long long>(g->w.size()) - 1 - t.R;
                    std::vector<double> vals;
                    long long hi = std::min<long long>(static_cast<long long>(g->w.size()), p + t.R + 1);
                    for (long long k = std::max<long long>(0, p - t.L); k < hi; ++k) vals.push_back(g->w[k].second);
                    set(g->w[p].first, t, wagg(vals, t.wfn));
                    g->u -= 1;
                }
                while (static_cast<long long>(g->w.size()) > t.L + t.R) g->w.pop_front();
                continue;
            }
            double v;
            if (t.wfn == "rownum") v = static_cast<double>(g->cnt) + t.b;
            else if (t.wfn == "segid") v = static_cast<double>(g->seg) + t.b;
            else {
                double x = wnum(t, row);
                if (t.L < 0) {
                    g->sum += x;
                    v = t.wfn == "sum" ? g->sum : g->sum / static_cast<double>(g->cnt);
                } else {
                    g->h.push_back(x);
                    while (g->h.size() > static_cast<std::size_t>(t.L + 1)) g->h.pop_front();
                    v = wagg(std::vector<double>(g->h.begin(), g->h.end()), t.wfn);
                }
            }
            set(i, t, v);
        }
        drain(out);
    }

    void finish(std::vector<std::pair<Row, Row>>& out) {
        const Spec& sp = spec();
        for (std::size_t k = 0; k < sp.cols.size(); ++k) {
            const Col& t = sp.cols[k];
            if (t.kind != K_WIN) continue;
            if (t.wfn == "rank" || t.wfn == "dense_rank") flush(t, cs[k]);
            else
                for (auto& kv : cs[k].g) close(t, kv.second);
        }
        drain(out);
    }

    J dump_state() const {
        J j = jobj();
        j.o.emplace_back("n", jint(n));
        j.o.emplace_back("q0", jint(q0));
        J qa = jarr();
        for (const auto& e : q) {
            J p = jarr();
            p.a.push_back(row_to_j(e.first));
            p.a.push_back(row_to_j(e.second));
            qa.a.push_back(p);
        }
        j.o.emplace_back("q", qa);
        J ca = jarr();
        for (const auto& c : cs) {
            J cj = jobj();
            J gs = jarr();
            for (const auto& kv : c.g) {
                J gj = jarr();
                gj.a.push_back(jstr(kv.first));
                gj.a.push_back(jint(kv.second.seg));
                gj.a.push_back(jint(kv.second.cnt));
                J h = jarr();
                for (double x : kv.second.h) h.a.push_back(jdbl(x));
                gj.a.push_back(h);
                gj.a.push_back(jdbl(kv.second.sum));
                gj.a.push_back(jbool(kv.second.has_prev));
                gj.a.push_back(jdbl(kv.second.prev));
                J w = jarr();
                for (const auto& e : kv.second.w) { J p = jarr(); p.a.push_back(jint(e.first)); p.a.push_back(jdbl(e.second)); w.a.push_back(p); }
                gj.a.push_back(w);
                gj.a.push_back(jint(kv.second.u));
                J gb = jarr();
                for (const auto& e : kv.second.gb) { J p = jarr(); p.a.push_back(jint(e.first)); p.a.push_back(jdbl(e.second)); gb.a.push_back(p); }
                gj.a.push_back(gb);
                gs.a.push_back(gj);
            }
            cj.o.emplace_back("g", gs);
            J h = jarr();
            for (const auto& e : c.h) { J p = jarr(); p.a.push_back(jint(e.first)); p.a.push_back(jdbl(e.second)); h.a.push_back(p); }
            cj.o.emplace_back("h", h);
            cj.o.emplace_back("hb", jbool(c.has_bk));
            cj.o.emplace_back("bk", jstr(c.bk));
            J b = jarr();
            for (const auto& e : c.blk) { J p = jarr(); p.a.push_back(jint(e.first)); p.a.push_back(jdbl(e.second)); b.a.push_back(p); }
            cj.o.emplace_back("blk", b);
            ca.a.push_back(cj);
        }
        j.o.emplace_back("c", ca);
        return j;
    }

    static double jd(const J& x) { return x.t == J::INT ? static_cast<double>(x.i) : x.d; }
    static long long ji(const J& x) { return x.t == J::INT ? x.i : static_cast<long long>(x.d); }

    void load_state(const J& j) {
        reset();
        n = static_cast<long long>(j.num("n", 0.0));
        q0 = static_cast<long long>(j.num("q0", 0.0));
        if (const J* qa = j.get("q"))
            for (const auto& p : qa->a) q.emplace_back(row_from_j(p.a[0]), row_from_j(p.a[1]));
        if (const J* ca = j.get("c"))
            for (std::size_t k = 0; k < ca->a.size() && k < cs.size(); ++k) {
                const J& cj = ca->a[k];
                WCol& c = cs[k];
                if (const J* gs = cj.get("g"))
                    for (const auto& gj : gs->a) {
                        WGroup g;
                        g.seg = ji(gj.a[1]);
                        g.cnt = ji(gj.a[2]);
                        for (const auto& x : gj.a[3].a) g.h.push_back(jd(x));
                        g.sum = jd(gj.a[4]);
                        g.has_prev = gj.a[5].b;
                        g.prev = jd(gj.a[6]);
                        if (gj.a.size() > 9) {
                            for (const auto& p : gj.a[7].a) g.w.emplace_back(ji(p.a[0]), jd(p.a[1]));
                            g.u = ji(gj.a[8]);
                            for (const auto& p : gj.a[9].a) g.gb.emplace_back(ji(p.a[0]), jd(p.a[1]));
                        }
                        c.g[gj.a[0].s] = g;
                    }
                if (const J* h = cj.get("h")) for (const auto& p : h->a) c.h.emplace_back(ji(p.a[0]), jd(p.a[1]));
                c.has_bk = cj.boolean("hb");
                c.bk = cj.str("bk");
                if (const J* b = cj.get("blk")) for (const auto& p : b->a) c.blk.emplace_back(ji(p.a[0]), jd(p.a[1]));
            }
    }
};

// ------------------------------------------------------------------ readers

class Reader {
public:
    virtual ~Reader() = default;
    virtual bool next(Row& r) = 0;
};

void skip_bom(std::istream& in) {
    char b[3];
    in.read(b, 3);
    if (in.gcount() == 3 && static_cast<unsigned char>(b[0]) == 0xEF && static_cast<unsigned char>(b[1]) == 0xBB &&
        static_cast<unsigned char>(b[2]) == 0xBF)
        return;
    in.clear();
    in.seekg(0);
}

class DelimitedReader : public Reader {
public:
    DelimitedReader(const std::string& path, char delim, bool quoting)
        : in_(path, std::ios::binary), delim_(delim), quoting_(quoting) {
        if (!in_) throw std::runtime_error("cannot open " + path);
        skip_bom(in_);
        std::vector<std::string> rec;
        if (read_record(rec)) {
            header_ = rec;
            has_header_ = true;
        }
    }

    bool next(Row& r) override {
        if (!has_header_) return false;
        std::vector<std::string> rec;
        for (;;) {
            if (!read_record(rec)) return false;
            if (!rec.empty()) break;
        }
        r.clear();
        for (std::size_t k = 0; k < header_.size(); ++k) r[header_[k]] = vstr(k < rec.size() ? rec[k] : "");
        return true;
    }

private:
    bool read_record(std::vector<std::string>& rec) {
        rec.clear();
        if (in_.peek() == EOF) return false;
        std::string field;
        bool started = false, field_start = true;
        for (;;) {
            int c = in_.get();
            if (c == EOF || c == '\n' || c == '\r') {
                if (c == '\r' && in_.peek() == '\n') in_.get();
                if (started) rec.push_back(field);
                return true;
            }
            started = true;
            if (c == delim_) {
                rec.push_back(field);
                field.clear();
                field_start = true;
                continue;
            }
            if (quoting_ && c == '"' && field_start) {
                field_start = false;
                for (;;) {
                    int d = in_.get();
                    if (d == EOF) break;
                    if (d == '"') {
                        if (in_.peek() == '"') {
                            in_.get();
                            field += '"';
                        } else {
                            break;
                        }
                    } else {
                        field += static_cast<char>(d);
                    }
                }
                continue;
            }
            field_start = false;
            field += static_cast<char>(c);
        }
    }

    std::ifstream in_;
    char delim_;
    bool quoting_;
    bool has_header_ = false;
    std::vector<std::string> header_;
};

class JsonlReader : public Reader {
public:
    explicit JsonlReader(const std::string& path) : in_(path, std::ios::binary) {
        if (!in_) throw std::runtime_error("cannot open " + path);
        skip_bom(in_);
    }
    bool next(Row& r) override {
        std::string line;
        while (std::getline(in_, line)) {
            bool blank = true;
            for (unsigned char c : line)
                if (!std::isspace(c)) { blank = false; break; }
            if (blank) continue;
            r = row_from_j(parse_text(line));
            return true;
        }
        return false;
    }

private:
    std::ifstream in_;
};

class JsonArrayReader : public Reader {
public:
    explicit JsonArrayReader(const std::string& path) : in_(path, std::ios::binary) {
        if (!in_) throw std::runtime_error("cannot open " + path);
        skip_bom(in_);
        skip_ws(in_);
        int c = in_.get();
        if (c == EOF) { done_ = true; return; }
        if (c != '[') throw std::runtime_error("expected a JSON array");
    }
    bool next(Row& r) override {
        if (done_) return false;
        for (;;) {
            int c = in_.peek();
            if (c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == ',') { in_.get(); continue; }
            if (c == EOF || c == ']') { done_ = true; return false; }
            break;
        }
        r = row_from_j(parse_val(in_));
        return true;
    }

private:
    std::ifstream in_;
    bool done_ = false;
};

std::unique_ptr<Reader> make_reader(const std::string& path) {
    const std::string& f = spec().format;
    if (f == "csv") return std::unique_ptr<Reader>(new DelimitedReader(path, ',', true));
    if (f == "tsv") return std::unique_ptr<Reader>(new DelimitedReader(path, '\t', false));
    if (f == "jsonl") return std::unique_ptr<Reader>(new JsonlReader(path));
    return std::unique_ptr<Reader>(new JsonArrayReader(path));
}

std::string fnv_hex(const std::string& s) {
    std::uint64_t h = 1469598103934665603ULL;
    for (unsigned char c : s) {
        h ^= c;
        h *= 1099511628211ULL;
    }
    char buf[32];
    std::snprintf(buf, sizeof buf, "%016llx", static_cast<unsigned long long>(h));
    return buf;
}

}  // namespace

// ------------------------------------------------------------------ public API

struct DynamicPreprocessor::Impl {
    std::size_t buffer = 1;
    bool caching = false;
    std::string cache_dir;
    std::unique_ptr<Reader> reader;
    Engine eng;
    Win win;
    std::deque<Row> outbox;
    long long consumed = 0;
    long long skip = 0;
    bool reader_done = true;
    bool finish_called = true;
    bool ended = true;
    J sig;
    std::string state_path;

    void feed(const Row& raw) {
        std::vector<std::pair<Row, Row>> ready;
        win.push(raw, ready);
        for (const auto& e : ready) { Row r; if (eng.push(e.first, r, &e.second)) outbox.push_back(std::move(r)); }
    }

    void feed_end() {
        std::vector<std::pair<Row, Row>> ready;
        win.finish(ready);
        for (const auto& e : ready) { Row r; if (eng.push(e.first, r, &e.second)) outbox.push_back(std::move(r)); }
        Row r;
        if (eng.finish(r)) outbox.push_back(std::move(r));
    }

    void save(long long n, bool with_engine, bool eof) {
        J j = jobj();
        j.o.emplace_back("sig", sig);
        j.o.emplace_back("consumed", jint(n));
        j.o.emplace_back("eof", jbool(with_engine && eof));
        J ob = jarr();
        if (with_engine) for (const auto& r : outbox) ob.a.push_back(row_to_j(r));
        j.o.emplace_back("outbox", ob);
        if (with_engine) {
            J e = jobj();
            e.o.emplace_back("eng", eng.dump_state());
            e.o.emplace_back("win", win.dump_state());
            j.o.emplace_back("engine", e);
        } else {
            j.o.emplace_back("engine", jnull());
        }
        std::string tmp = state_path + ".tmp";
        {
            std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
            if (!f) return;
            std::string s = dumps(j);
            f.write(s.data(), static_cast<std::streamsize>(s.size()));
            if (!f) return;
        }
        std::error_code ec;
        std::filesystem::rename(tmp, state_path, ec);
    }
};

DynamicPreprocessor::DynamicPreprocessor(std::size_t buffer) : impl_(new Impl) {
    impl_->buffer = buffer < 1 ? 1 : buffer;
    impl_->eng.reset();
    impl_->win.reset();
}

DynamicPreprocessor::DynamicPreprocessor(std::size_t buffer, const std::string& cache_dir) : impl_(new Impl) {
    impl_->buffer = buffer < 1 ? 1 : buffer;
    impl_->caching = true;
    impl_->cache_dir = cache_dir;
    impl_->eng.reset();
    impl_->win.reset();
}

DynamicPreprocessor::~DynamicPreprocessor() = default;
DynamicPreprocessor::DynamicPreprocessor(DynamicPreprocessor&& other) noexcept = default;
DynamicPreprocessor& DynamicPreprocessor::operator=(DynamicPreprocessor&& other) noexcept = default;

void DynamicPreprocessor::open(const std::string& path) {
    Impl& m = *impl_;
    m.reader.reset();
    m.reader = make_reader(path);
    m.eng.reset();
    m.win.reset();
    m.outbox.clear();
    m.consumed = 0;
    m.skip = 0;
    m.reader_done = false;
    m.finish_called = false;
    m.ended = false;
    if (!m.caching) return;

    namespace fs = std::filesystem;
    std::error_code ec;
    fs::path ap = fs::absolute(fs::path(path), ec);
    if (ec) ap = fs::path(path);
    std::string apath = ap.lexically_normal().string();
    fs::path dir = fs::path(m.cache_dir) / fnv_hex(apath);
    fs::create_directories(dir, ec);
    m.state_path = (dir / "state.json").string();
    long long size = static_cast<long long>(fs::file_size(ap, ec));
    if (ec) size = -1;
    long long mtime = static_cast<long long>(fs::last_write_time(ap, ec).time_since_epoch().count());
    if (ec) mtime = 0;
    m.sig = jarr();
    m.sig.a.push_back(jstr(apath));
    m.sig.a.push_back(jint(size));
    m.sig.a.push_back(jint(mtime));
    m.sig.a.push_back(jstr(SPEC_HASH));

    J snap;
    bool ok = false;
    {
        std::ifstream f(m.state_path, std::ios::binary);
        if (f) {
            try {
                snap = parse_val(f);
                ok = snap.t == J::OBJ && snap.get("sig") && dumps(*snap.get("sig")) == dumps(m.sig);
            } catch (const std::exception&) {
                ok = false;
            }
        }
    }
    const J* sob = ok ? snap.get("outbox") : nullptr;
    bool has_outbox = sob && sob->t == J::ARR && !sob->a.empty();
    if (ok && snap.boolean("eof") && !has_outbox) {
        // everything was delivered by a previous run: start over next time
        m.save(0, false, false);
        m.reader_done = m.finish_called = m.ended = true;
        return;
    }
    if (ok && snap.has("engine")) {
        const J* e = snap.get("engine");
        if (const J* ej = e->get("eng")) m.eng.load_state(*ej);
        if (const J* wj = e->get("win")) m.win.load_state(*wj);
        m.skip = static_cast<long long>(snap.num("consumed", 0.0));
        if (has_outbox) for (const auto& r : sob->a) m.outbox.push_back(row_from_j(r));
        if (snap.boolean("eof")) m.reader_done = m.finish_called = true;
    }
    m.save(m.skip, true, m.finish_called);
}

bool DynamicPreprocessor::next(Row& out) {
    Impl& m = *impl_;
    if (m.ended || !m.reader) return false;
    // outputs computed but not yet delivered are part of the snapshot
    auto pop = [&](Row& o) {
        o = std::move(m.outbox.front());
        m.outbox.pop_front();
        if (m.caching) m.save(std::max(m.consumed, m.skip), true, m.finish_called);
    };
    if (!m.outbox.empty()) { pop(out); return true; }
    Row raw;
    while (!m.reader_done) {
        if (!m.reader->next(raw)) {
            m.reader_done = true;
            break;
        }
        if (m.consumed < m.skip) {
            ++m.consumed;
            continue;
        }
        m.feed(raw);
        ++m.consumed;
        if (!m.outbox.empty()) { pop(out); return true; }
    }
    if (!m.finish_called) {
        m.finish_called = true;
        m.feed_end();
        if (!m.outbox.empty()) { pop(out); return true; }
    }
    if (m.caching) m.save(0, false, false);
    m.ended = true;
    m.reader.reset();
    return false;
}

}  // namespace @@NS@@
'''

RUST_LIB_TEMPLATE = r'''//! Generated by dynamic_buffer.py - do not edit.
#![allow(dead_code, unused_imports, unused_variables, unused_mut)]

pub mod api {
    use std::collections::BTreeMap;
    use std::collections::VecDeque;
    use std::fs;
    use std::io::{self, Read, Write};
    use std::path::{Path, PathBuf};
    use std::sync::OnceLock;
    use std::time::UNIX_EPOCH;

    #[derive(Clone, Debug, PartialEq)]
    pub enum Value {
        Null,
        Bool(bool),
        Int(i64),
        Float(f64),
        Str(String),
    }

    pub type Row = std::collections::BTreeMap<String, Value>;

    const SPEC_JSON: &str = "@@SPEC@@";
    const SPEC_HASH: &str = "@@HASH@@";

    // -------------------------------------------------------------- JSON

    #[derive(Clone, Debug)]
    enum J {
        Null,
        Bool(bool),
        Int(i64),
        Dbl(f64),
        Str(String),
        Arr(Vec<J>),
        Obj(Vec<(String, J)>),
    }

    impl J {
        fn get(&self, k: &str) -> Option<&J> {
            if let J::Obj(v) = self {
                for (kk, vv) in v.iter() {
                    if kk == k {
                        return Some(vv);
                    }
                }
            }
            None
        }
        fn has(&self, k: &str) -> bool {
            match self.get(k) {
                None | Some(J::Null) => false,
                _ => true,
            }
        }
        fn sget(&self, k: &str, def: &str) -> String {
            match self.get(k) {
                Some(J::Str(s)) => s.clone(),
                _ => def.to_string(),
            }
        }
        fn nget(&self, k: &str, def: f64) -> f64 {
            match self.get(k) {
                Some(J::Int(i)) => *i as f64,
                Some(J::Dbl(x)) => *x,
                _ => def,
            }
        }
        fn bget(&self, k: &str) -> bool {
            matches!(self.get(k), Some(J::Bool(true)))
        }
        fn arr(&self) -> &[J] {
            match self {
                J::Arr(v) => v.as_slice(),
                _ => &[],
            }
        }
        fn as_str(&self) -> String {
            match self {
                J::Str(s) => s.clone(),
                _ => String::new(),
            }
        }
        fn as_f64(&self) -> f64 {
            match self {
                J::Int(i) => *i as f64,
                J::Dbl(x) => *x,
                _ => 0.0,
            }
        }
    }

    struct Src {
        r: Box<dyn Read>,
        buf: Vec<u8>,
        pos: usize,
        len: usize,
        eof: bool,
    }

    impl Src {
        fn new(r: Box<dyn Read>, cap: usize) -> Src {
            Src { r, buf: vec![0u8; cap.max(16)], pos: 0, len: 0, eof: false }
        }
        fn from_bytes(b: Vec<u8>) -> Src {
            let n = b.len();
            Src { r: Box::new(io::empty()), buf: b, pos: 0, len: n, eof: true }
        }
        fn fill(&mut self) {
            if self.pos < self.len || self.eof {
                return;
            }
            loop {
                match self.r.read(&mut self.buf) {
                    Ok(0) => {
                        self.eof = true;
                        self.pos = 0;
                        self.len = 0;
                        return;
                    }
                    Ok(n) => {
                        self.pos = 0;
                        self.len = n;
                        return;
                    }
                    Err(ref e) if e.kind() == io::ErrorKind::Interrupted => continue,
                    Err(_) => {
                        self.eof = true;
                        self.pos = 0;
                        self.len = 0;
                        return;
                    }
                }
            }
        }
        fn peek(&mut self) -> Option<u8> {
            self.fill();
            if self.pos < self.len {
                Some(self.buf[self.pos])
            } else {
                None
            }
        }
        fn bump(&mut self) -> Option<u8> {
            let c = self.peek();
            if c.is_some() {
                self.pos += 1;
            }
            c
        }
        fn skip_bom(&mut self) {
            self.fill();
            if self.len - self.pos >= 3
                && self.buf[self.pos] == 0xEF
                && self.buf[self.pos + 1] == 0xBB
                && self.buf[self.pos + 2] == 0xBF
            {
                self.pos += 3;
            }
        }
    }

    fn skip_ws(s: &mut Src) {
        while let Some(c) = s.peek() {
            if c == b' ' || c == b'\t' || c == b'\r' || c == b'\n' {
                s.bump();
            } else {
                break;
            }
        }
    }

    fn hex4(s: &mut Src) -> Result<u32, String> {
        let mut v: u32 = 0;
        for _ in 0..4 {
            let c = s.bump().ok_or_else(|| "eof in escape".to_string())?;
            let d = (c as char).to_digit(16).ok_or_else(|| "bad hex".to_string())?;
            v = v * 16 + d;
        }
        Ok(v)
    }

    fn push_cp(o: &mut Vec<u8>, cp: u32) {
        let ch = char::from_u32(cp).unwrap_or('\u{FFFD}');
        let mut b = [0u8; 4];
        o.extend_from_slice(ch.encode_utf8(&mut b).as_bytes());
    }

    fn parse_str(s: &mut Src) -> Result<String, String> {
        let mut o: Vec<u8> = Vec::new();
        loop {
            let c = s.bump().ok_or_else(|| "unterminated string".to_string())?;
            if c == b'"' {
                break;
            }
            if c != b'\\' {
                o.push(c);
                continue;
            }
            let e = s.bump().ok_or_else(|| "eof in escape".to_string())?;
            match e {
                b'"' => o.push(b'"'),
                b'\\' => o.push(b'\\'),
                b'/' => o.push(b'/'),
                b'b' => o.push(8),
                b'f' => o.push(12),
                b'n' => o.push(b'\n'),
                b'r' => o.push(b'\r'),
                b't' => o.push(b'\t'),
                b'u' => {
                    let mut cp = hex4(s)?;
                    if (0xD800..0xDC00).contains(&cp) {
                        if s.peek() == Some(b'\\') {
                            s.bump();
                            if s.bump() != Some(b'u') {
                                return Err("bad surrogate".to_string());
                            }
                            let lo = hex4(s)?;
                            if (0xDC00..0xE000).contains(&lo) {
                                cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                            } else {
                                push_cp(&mut o, 0xFFFD);
                                cp = lo;
                            }
                        } else {
                            cp = 0xFFFD;
                        }
                    }
                    push_cp(&mut o, cp);
                }
                _ => return Err("bad escape".to_string()),
            }
        }
        Ok(String::from_utf8_lossy(&o).into_owned())
    }

    fn parse_word(s: &mut Src) -> String {
        let mut w = String::new();
        while let Some(d) = s.peek() {
            if d.is_ascii_alphabetic() {
                w.push(d as char);
                s.bump();
            } else {
                break;
            }
        }
        w
    }

    fn parse_val(s: &mut Src) -> Result<J, String> {
        skip_ws(s);
        let c = s.peek().ok_or_else(|| "unexpected end".to_string())?;
        if c == b'{' {
            s.bump();
            let mut v: Vec<(String, J)> = Vec::new();
            skip_ws(s);
            if s.peek() == Some(b'}') {
                s.bump();
                return Ok(J::Obj(v));
            }
            loop {
                skip_ws(s);
                if s.bump() != Some(b'"') {
                    return Err("expected key".to_string());
                }
                let k = parse_str(s)?;
                skip_ws(s);
                if s.bump() != Some(b':') {
                    return Err("expected ':'".to_string());
                }
                let x = parse_val(s)?;
                let mut found = false;
                for p in v.iter_mut() {
                    if p.0 == k {
                        p.1 = x.clone();
                        found = true;
                    }
                }
                if !found {
                    v.push((k, x));
                }
                skip_ws(s);
                match s.bump() {
                    Some(b',') => continue,
                    Some(b'}') => break,
                    _ => return Err("bad object".to_string()),
                }
            }
            return Ok(J::Obj(v));
        }
        if c == b'[' {
            s.bump();
            let mut v: Vec<J> = Vec::new();
            skip_ws(s);
            if s.peek() == Some(b']') {
                s.bump();
                return Ok(J::Arr(v));
            }
            loop {
                v.push(parse_val(s)?);
                skip_ws(s);
                match s.bump() {
                    Some(b',') => continue,
                    Some(b']') => break,
                    _ => return Err("bad array".to_string()),
                }
            }
            return Ok(J::Arr(v));
        }
        if c == b'"' {
            s.bump();
            return Ok(J::Str(parse_str(s)?));
        }
        if c == b'-' || c.is_ascii_digit() {
            let mut w = String::new();
            let mut flt = false;
            while let Some(d) = s.peek() {
                if d.is_ascii_digit() || d == b'-' || d == b'+' {
                    w.push(d as char);
                    s.bump();
                } else if d == b'.' || d == b'e' || d == b'E' {
                    flt = true;
                    w.push(d as char);
                    s.bump();
                } else if d == b'I' && w == "-" {
                    if parse_word(s) == "Infinity" {
                        return Ok(J::Dbl(f64::NEG_INFINITY));
                    }
                    return Err("bad literal".to_string());
                } else {
                    break;
                }
            }
            if !flt {
                if let Ok(i) = w.parse::<i64>() {
                    return Ok(J::Int(i));
                }
            }
            return match w.parse::<f64>() {
                Ok(x) => Ok(J::Dbl(x)),
                Err(_) => Err(format!("bad number {}", w)),
            };
        }
        let w = parse_word(s);
        match w.as_str() {
            "true" => Ok(J::Bool(true)),
            "false" => Ok(J::Bool(false)),
            "null" => Ok(J::Null),
            "NaN" => Ok(J::Dbl(f64::NAN)),
            "Infinity" => Ok(J::Dbl(f64::INFINITY)),
            _ => Err(format!("bad literal {:?}", w)),
        }
    }

    fn parse_bytes(b: Vec<u8>) -> Result<J, String> {
        let mut s = Src::from_bytes(b);
        parse_val(&mut s)
    }

    fn dump_str(o: &mut String, s: &str) {
        o.push('"');
        for ch in s.chars() {
            match ch {
                '"' => o.push_str("\\\""),
                '\\' => o.push_str("\\\\"),
                c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
                c => o.push(c),
            }
        }
        o.push('"');
    }

    fn dump_f(x: f64) -> String {
        if x.is_nan() {
            return "NaN".to_string();
        }
        if x.is_infinite() {
            return if x > 0.0 { "Infinity".to_string() } else { "-Infinity".to_string() };
        }
        let s = format!("{:?}", x);
        if s.contains('.') || s.contains('e') || s.contains('E') {
            s
        } else {
            s + ".0"
        }
    }

    fn dump(o: &mut String, v: &J) {
        match v {
            J::Null => o.push_str("null"),
            J::Bool(b) => o.push_str(if *b { "true" } else { "false" }),
            J::Int(i) => o.push_str(&i.to_string()),
            J::Dbl(x) => o.push_str(&dump_f(*x)),
            J::Str(s) => dump_str(o, s),
            J::Arr(a) => {
                o.push('[');
                for (k, x) in a.iter().enumerate() {
                    if k > 0 {
                        o.push(',');
                    }
                    dump(o, x);
                }
                o.push(']');
            }
            J::Obj(m) => {
                o.push('{');
                for (k, (key, x)) in m.iter().enumerate() {
                    if k > 0 {
                        o.push(',');
                    }
                    dump_str(o, key);
                    o.push(':');
                    dump(o, x);
                }
                o.push('}');
            }
        }
    }

    fn dumps(v: &J) -> String {
        let mut o = String::new();
        dump(&mut o, v);
        o
    }

    // -------------------------------------------------------------- values

    static NULL_VALUE: Value = Value::Null;

    fn from_j(j: &J) -> Value {
        match j {
            J::Null => Value::Null,
            J::Bool(b) => Value::Bool(*b),
            J::Int(i) => Value::Int(*i),
            J::Dbl(x) => Value::Float(*x),
            J::Str(s) => Value::Str(s.clone()),
            other => Value::Str(dumps(other)),
        }
    }

    fn to_j(v: &Value) -> J {
        match v {
            Value::Null => J::Null,
            Value::Bool(b) => J::Bool(*b),
            Value::Int(i) => J::Int(*i),
            Value::Float(x) => J::Dbl(*x),
            Value::Str(s) => J::Str(s.clone()),
        }
    }

    fn row_from_j(j: &J) -> Row {
        let mut r = Row::new();
        if let J::Obj(m) = j {
            for (k, v) in m.iter() {
                r.insert(k.clone(), from_j(v));
            }
        }
        r
    }

    fn row_to_j(r: &Row) -> J {
        J::Obj(r.iter().map(|(k, v)| (k.clone(), to_j(v))).collect())
    }

    fn getv<'a>(r: &'a Row, k: &str) -> &'a Value {
        r.get(k).unwrap_or(&NULL_VALUE)
    }

    fn is_py_space(c: char) -> bool {
        c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
    }

    fn py_strip(s: &str) -> String {
        s.trim_matches(is_py_space).to_string()
    }

    fn num_of(v: &Value) -> Option<f64> {
        match v {
            Value::Int(i) => Some(*i as f64),
            Value::Float(x) => Some(*x),
            Value::Str(s) => {
                let t = py_strip(s);
                if t.is_empty() {
                    return None;
                }
                let lower = t.to_ascii_lowercase();
                if lower.contains("inf") || lower.contains("nan") || lower.contains('x') {
                    return None;
                }
                match t.parse::<f64>() {
                    Ok(f) if f.is_finite() => Some(f),
                    _ => None,
                }
            }
            _ => None,
        }
    }

    fn norm(v: &Value) -> String {
        match v {
            Value::Null => "z".to_string(),
            Value::Bool(b) => if *b { "b1".to_string() } else { "b0".to_string() },
            Value::Int(_) | Value::Float(_) => {
                let mut d = match v {
                    Value::Int(i) => *i as f64,
                    Value::Float(x) => *x,
                    _ => 0.0,
                };
                if d == 0.0 {
                    d = 0.0;
                }
                format!("n{:?}", d)
            }
            Value::Str(s) => format!("s{}", s),
        }
    }

    fn is_integral(y: f64) -> bool {
        y.is_finite() && y.floor() == y
    }

    fn int_text(y: f64) -> String {
        if y == 0.0 {
            return "0".to_string();
        }
        format!("{:.0}", y)
    }

    fn py_repr(y: f64) -> String {
        if y.is_nan() {
            return "nan".to_string();
        }
        if y.is_infinite() {
            return if y > 0.0 { "inf".to_string() } else { "-inf".to_string() };
        }
        if y == 0.0 {
            return if y.is_sign_negative() { "-0.0".to_string() } else { "0.0".to_string() };
        }
        let s = format!("{:e}", y.abs());
        let (mant, exp): (String, i32) = match s.find('e') {
            Some(p) => (s[..p].to_string(), s[p + 1..].parse::<i32>().unwrap_or(0)),
            None => (s.clone(), 0),
        };
        let mut digits: String = mant.chars().filter(|c| *c != '.').collect();
        while digits.len() > 1 && digits.ends_with('0') {
            digits.pop();
        }
        let r = if exp >= -4 && exp < 16 {
            if exp >= 0 {
                let e = exp as usize;
                if digits.len() <= e + 1 {
                    format!("{}{}.0", digits, "0".repeat(e + 1 - digits.len()))
                } else {
                    format!("{}.{}", &digits[..e + 1], &digits[e + 1..])
                }
            } else {
                format!("0.{}{}", "0".repeat((-exp - 1) as usize), digits)
            }
        } else {
            let mut m = digits[..1].to_string();
            if digits.len() > 1 {
                m.push('.');
                m.push_str(&digits[1..]);
            }
            format!("{}e{}{:02}", m, if exp < 0 { '-' } else { '+' }, exp.abs())
        };
        if y < 0.0 {
            format!("-{}", r)
        } else {
            r
        }
    }

    fn text(v: &Value) -> String {
        match v {
            Value::Null => String::new(),
            Value::Bool(b) => if *b { "true".to_string() } else { "false".to_string() },
            Value::Int(i) => i.to_string(),
            Value::Float(x) => {
                if is_integral(*x) {
                    int_text(*x)
                } else {
                    py_repr(*x)
                }
            }
            Value::Str(s) => s.clone(),
        }
    }

    fn round10(y: f64) -> f64 {
        if !y.is_finite() {
            return y;
        }
        let r: f64 = format!("{:.10}", y).parse().unwrap_or(y);
        if r == 0.0 {
            0.0
        } else {
            r
        }
    }

    fn fmt_out(y: f64, mode: &str) -> Value {
        let y = round10(y);
        if mode == "str" {
            return Value::Str(if is_integral(y) { int_text(y) } else { py_repr(y) });
        }
        if mode == "intish" && is_integral(y) && y.abs() < 9.2e18 {
            return Value::Int(y as i64);
        }
        Value::Float(y)
    }

    // -------------------------------------------------------------- spec

    #[derive(Clone, Copy, Debug, PartialEq)]
    enum ET {
        True,
        And,
        Or,
        Not,
        Same,
        Diff,
        Cmp,
    }

    #[derive(Clone, Debug)]
    struct Expr {
        ty: ET,
        args: Vec<Expr>,
        col: String,
        rel: i32,
        op: String,
        numeric: bool,
        value: Value,
        cnum: f64,
    }

    impl Expr {
        fn always() -> Expr {
            Expr {
                ty: ET::True,
                args: Vec::new(),
                col: String::new(),
                rel: 0,
                op: String::new(),
                numeric: false,
                value: Value::Null,
                cnum: 0.0,
            }
        }
    }

    fn compile_expr(e: &J) -> Expr {
        let mut x = Expr::always();
        let t = e.sget("type", "");
        if t == "true" {
            return x;
        }
        if t == "and" || t == "or" {
            x.ty = if t == "and" { ET::And } else { ET::Or };
            if let Some(a) = e.get("args") {
                for s in a.arr() {
                    x.args.push(compile_expr(s));
                }
            }
            return x;
        }
        if t == "not" {
            x.ty = ET::Not;
            x.args.push(match e.get("arg") {
                Some(a) => compile_expr(a),
                None => Expr::always(),
            });
            return x;
        }
        let rel = e.sget("row", "cur");
        x.col = e.sget("col", "");
        if t == "same" || t == "diff" {
            x.ty = if t == "same" { ET::Same } else { ET::Diff };
            x.rel = if rel == "prev" { -1 } else { 1 };
            return x;
        }
        x.ty = ET::Cmp;
        x.rel = if rel == "cur" { 0 } else if rel == "prev" { -1 } else { 1 };
        x.op = e.sget("op", "==");
        x.numeric = e.bget("numeric");
        if let Some(v) = e.get("value") {
            x.value = from_j(v);
        }
        x.cnum = e.nget("value", 0.0);
        x
    }

    fn eval(e: &Expr, row: &Row, prev: Option<&Row>, nxt: Option<&Row>) -> bool {
        match e.ty {
            ET::True => true,
            ET::And => e.args.iter().all(|a| eval(a, row, prev, nxt)),
            ET::Or => e.args.iter().any(|a| eval(a, row, prev, nxt)),
            ET::Not => !eval(&e.args[0], row, prev, nxt),
            ET::Same | ET::Diff => {
                let nb = if e.rel < 0 { prev } else { nxt };
                match nb {
                    None => false,
                    Some(nb) => {
                        let eq = norm(getv(row, &e.col)) == norm(getv(nb, &e.col));
                        eq == (e.ty == ET::Same)
                    }
                }
            }
            ET::Cmp => {
                let r: &Row = if e.rel == 0 {
                    row
                } else {
                    let nb = if e.rel < 0 { prev } else { nxt };
                    match nb {
                        None => return false,
                        Some(r) => r,
                    }
                };
                let v = getv(r, &e.col);
                if e.numeric {
                    let x = match num_of(v) {
                        None => return e.op == "!=",
                        Some(x) => x,
                    };
                    let c = e.cnum;
                    return match e.op.as_str() {
                        ">=" => x >= c,
                        ">" => x > c,
                        "<=" => x <= c,
                        "<" => x < c,
                        "==" => x == c,
                        _ => x != c,
                    };
                }
                let eq = norm(v) == norm(&e.value);
                if e.op == "==" {
                    eq
                } else {
                    !eq
                }
            }
        }
    }

    #[derive(Clone, Copy, Debug, PartialEq)]
    enum Kind {
        Copy,
        Const,
        Str,
        Linear,
        Split,
        Concat,
        Prefix,
        Window,
        Segment,
        Fsm,
        Win,
        Other,
    }

    #[derive(Clone, Debug)]
    struct Col {
        name: String,
        kind: Kind,
        src: String,
        has_src: bool,
        src2: String,
        ops: Vec<String>,
        prefix: String,
        suffix: String,
        a: f64,
        b: f64,
        mode: String,
        sep: String,
        index: i64,
        value: Value,
        mean: bool,
        w: usize,
        pred: Option<Expr>,
        kept: bool,
        key_is_col: bool,
        key_col: String,
        key_expr: Expr,
        rise: bool,
        start: f64,
        initial: Value,
        rules: Vec<(Expr, Value)>,
        part: Vec<String>,
        wfn: String,
        wl: i64,
        wr: i64,
        desc: bool,
        full: bool,
        has_seg: bool,
        seg_gap: bool,
        seg_abs: bool,
        seg_col: String,
        seg_thr: f64,
        seg_expr: Expr,
    }

    impl Col {
        fn stateful(&self) -> bool {
            matches!(self.kind, Kind::Prefix | Kind::Window | Kind::Segment | Kind::Fsm)
        }
    }

    struct Spec {
        format: String,
        text_fmt: bool,
        cols: Vec<Col>,
        filter: Expr,
    }

    fn compile_col(name: &str, t: &J) -> Col {
        let k = t.sget("kind", "");
        let mut c = Col {
            name: name.to_string(),
            kind: Kind::Other,
            src: t.sget("src", ""),
            has_src: t.has("src"),
            src2: String::new(),
            ops: Vec::new(),
            prefix: String::new(),
            suffix: String::new(),
            a: t.nget("a", 1.0),
            b: t.nget("b", 0.0),
            mode: t.sget("mode", ""),
            sep: String::new(),
            index: 0,
            value: Value::Null,
            mean: false,
            w: 1,
            pred: None,
            kept: t.sget("scope", "") == "kept",
            key_is_col: false,
            key_col: String::new(),
            key_expr: Expr::always(),
            rise: false,
            start: 0.0,
            initial: Value::Null,
            rules: Vec::new(),
            part: Vec::new(),
            wfn: String::new(),
            wl: -1,
            wr: 0,
            desc: false,
            full: false,
            has_seg: false,
            seg_gap: false,
            seg_abs: false,
            seg_col: String::new(),
            seg_thr: 0.0,
            seg_expr: Expr::always(),
        };
        match k.as_str() {
            "copy" => c.kind = Kind::Copy,
            "const" => {
                c.kind = Kind::Const;
                if let Some(v) = t.get("value") {
                    c.value = from_j(v);
                }
            }
            "str" => {
                c.kind = Kind::Str;
                if let Some(o) = t.get("ops") {
                    for s in o.arr() {
                        c.ops.push(s.as_str());
                    }
                }
                c.prefix = t.sget("prefix", "");
                c.suffix = t.sget("suffix", "");
            }
            "linear" => c.kind = Kind::Linear,
            "split" => {
                c.kind = Kind::Split;
                c.sep = t.sget("sep", "");
                c.index = t.nget("index", 0.0) as i64;
            }
            "concat" => {
                c.kind = Kind::Concat;
                c.sep = t.sget("sep", "");
                if let Some(s) = t.get("srcs") {
                    let a = s.arr();
                    if !a.is_empty() {
                        c.src = a[0].as_str();
                    }
                    if a.len() > 1 {
                        c.src2 = a[1].as_str();
                    }
                }
            }
            "prefix" | "window" => {
                c.kind = if k == "prefix" { Kind::Prefix } else { Kind::Window };
                c.mean = t.sget("agg", "") == "mean";
                let w = t.nget("w", 1.0);
                c.w = if w < 1.0 { 1 } else { w as usize };
                if t.has("pred") {
                    if let Some(p) = t.get("pred") {
                        c.pred = Some(compile_expr(p));
                    }
                }
            }
            "segment" => {
                c.kind = Kind::Segment;
                c.rise = t.sget("trigger", "") == "rise";
                c.start = t.nget("start", 0.0);
                if let Some(key) = t.get("key") {
                    c.key_is_col = key.sget("type", "") == "col";
                    c.key_col = key.sget("col", "");
                    if let Some(ex) = key.get("expr") {
                        c.key_expr = compile_expr(ex);
                    }
                }
            }
            "win" => {
                c.kind = Kind::Win;
                c.wfn = t.sget("fn", "");
                c.wl = t.nget("L", -1.0) as i64;
                c.wr = t.nget("R", 0.0) as i64;
                c.desc = t.bget("desc");
                c.full = t.bget("full");
                if let Some(p) = t.get("part") {
                    for x in p.arr() {
                        c.part.push(x.as_str());
                    }
                }
                if let Some(sg) = t.get("seg") {
                    if matches!(sg, J::Obj(_)) {
                        c.has_seg = true;
                        c.seg_gap = sg.sget("type", "") == "gap";
                        c.seg_col = sg.sget("col", "");
                        c.seg_thr = sg.nget("thr", 0.0);
                        c.seg_abs = sg.bget("abs");
                        if let Some(ex) = sg.get("expr") {
                            c.seg_expr = compile_expr(ex);
                        }
                    }
                }
            }
            "fsm" => {
                c.kind = Kind::Fsm;
                if let Some(v) = t.get("initial") {
                    c.initial = from_j(v);
                }
                if let Some(rs) = t.get("rules") {
                    for r in rs.arr() {
                        let pair = r.arr();
                        if pair.len() >= 2 {
                            c.rules.push((compile_expr(&pair[0]), from_j(&pair[1])));
                        }
                    }
                }
            }
            _ => {}
        }
        c
    }

    fn spec() -> &'static Spec {
        static SPEC: OnceLock<Spec> = OnceLock::new();
        SPEC.get_or_init(|| {
            let j = parse_bytes(SPEC_JSON.as_bytes().to_vec()).expect("embedded spec is valid JSON");
            let format = j.sget("format", "jsonl");
            let text_fmt = format == "csv" || format == "tsv";
            let mut cols = Vec::new();
            if let Some(cs) = j.get("columns") {
                for p in cs.arr() {
                    let pair = p.arr();
                    if pair.len() >= 2 {
                        cols.push(compile_col(&pair[0].as_str(), &pair[1]));
                    }
                }
            }
            let filter = match j.get("filter") {
                Some(f) => compile_expr(f),
                None => Expr::always(),
            };
            Spec { format, text_fmt, cols, filter }
        })
    }

    // -------------------------------------------------------------- transforms

    fn apply_str_ops(v: &str, ops: &[String]) -> String {
        let mut s = v.to_string();
        for op in ops {
            match op.as_str() {
                "strip" => s = py_strip(&s),
                "lower" => s = s.to_lowercase(),
                "upper" => s = s.to_uppercase(),
                _ => {}
            }
        }
        s
    }

    fn apply(t: &Col, row: &Row, text_fmt: bool) -> Value {
        match t.kind {
            Kind::Copy => getv(row, &t.src).clone(),
            Kind::Const => t.value.clone(),
            Kind::Str => match getv(row, &t.src) {
                Value::Str(s) => Value::Str(format!("{}{}{}", t.prefix, apply_str_ops(s, &t.ops), t.suffix)),
                other => other.clone(),
            },
            Kind::Linear => match num_of(getv(row, &t.src)) {
                None => {
                    if text_fmt {
                        Value::Str(String::new())
                    } else {
                        Value::Null
                    }
                }
                Some(x) => fmt_out(t.a * x + t.b, &t.mode),
            },
            Kind::Split => {
                let s = text(getv(row, &t.src));
                let parts: Vec<String> = if t.sep.is_empty() {
                    vec![s.clone()]
                } else {
                    s.split(t.sep.as_str()).map(|p| p.to_string()).collect()
                };
                let n = parts.len() as i64;
                let i = t.index;
                if i >= -n && i < n {
                    let k = if i < 0 { i + n } else { i };
                    Value::Str(parts[k as usize].clone())
                } else if text_fmt {
                    Value::Str(String::new())
                } else {
                    Value::Null
                }
            }
            Kind::Concat => Value::Str(format!("{}{}{}", text(getv(row, &t.src)), t.sep, text(getv(row, &t.src2)))),
            _ => Value::Null,
        }
    }

    #[derive(Clone, Debug)]
    struct CState {
        s: f64,
        n: i64,
        buf: VecDeque<f64>,
        seg: i64,
        prev: String,
        has: bool,
        cur: Value,
    }

    fn init_state(t: &Col) -> CState {
        CState {
            s: 0.0,
            n: 0,
            buf: VecDeque::new(),
            seg: 0,
            prev: String::new(),
            has: false,
            cur: if t.kind == Kind::Fsm { t.initial.clone() } else { Value::Null },
        }
    }

    fn contrib(t: &Col, row: &Row) -> f64 {
        if let Some(p) = &t.pred {
            return if eval(p, row, None, None) { 1.0 } else { 0.0 };
        }
        if !t.has_src {
            return 1.0;
        }
        num_of(getv(row, &t.src)).unwrap_or(0.0)
    }

    fn step(t: &Col, st: &mut CState, row: &Row) -> Value {
        match t.kind {
            Kind::Prefix => {
                st.s += contrib(t, row);
                st.n += 1;
                let s = if t.mean { st.s / (st.n as f64) } else { st.s };
                fmt_out(t.a * s + t.b, &t.mode)
            }
            Kind::Window => {
                st.buf.push_back(contrib(t, row));
                while st.buf.len() > t.w {
                    st.buf.pop_front();
                }
                let mut s = 0.0f64;
                for x in st.buf.iter() {
                    s += *x;
                }
                if t.mean {
                    s /= st.buf.len() as f64;
                }
                fmt_out(t.a * s + t.b, &t.mode)
            }
            Kind::Segment => {
                let cur = if t.key_is_col {
                    norm(getv(row, &t.key_col))
                } else if eval(&t.key_expr, row, None, None) {
                    "T".to_string()
                } else {
                    "F".to_string()
                };
                if st.has {
                    if !t.rise && cur != st.prev {
                        st.seg += 1;
                    } else if t.rise && cur == "T" && st.prev != "T" {
                        st.seg += 1;
                    }
                }
                st.prev = cur;
                st.has = true;
                fmt_out(st.seg as f64 + t.start, &t.mode)
            }
            Kind::Fsm => {
                for (p, label) in t.rules.iter() {
                    if eval(p, row, None, None) {
                        st.cur = label.clone();
                        break;
                    }
                }
                st.cur.clone()
            }
            _ => Value::Null,
        }
    }

    fn state_to_j(st: &CState) -> J {
        J::Obj(vec![
            ("s".to_string(), J::Dbl(st.s)),
            ("n".to_string(), J::Int(st.n)),
            ("buf".to_string(), J::Arr(st.buf.iter().map(|x| J::Dbl(*x)).collect())),
            ("seg".to_string(), J::Int(st.seg)),
            ("prev".to_string(), J::Str(st.prev.clone())),
            ("has".to_string(), J::Bool(st.has)),
            ("cur".to_string(), to_j(&st.cur)),
        ])
    }

    fn state_from_j(j: &J, base: &CState) -> CState {
        let mut st = base.clone();
        st.s = j.nget("s", 0.0);
        st.n = j.nget("n", 0.0) as i64;
        st.buf = VecDeque::new();
        if let Some(b) = j.get("buf") {
            for x in b.arr() {
                st.buf.push_back(x.as_f64());
            }
        }
        st.seg = j.nget("seg", 0.0) as i64;
        st.prev = j.sget("prev", "");
        st.has = j.bget("has");
        if let Some(c) = j.get("cur") {
            st.cur = from_j(c);
        }
        st
    }

    // -------------------------------------------------------------- engine

    struct Engine {
        st: Vec<CState>,
        prev: Option<Row>,
        pend: Option<(Row, Row)>,
    }

    impl Engine {
        fn new() -> Engine {
            Engine { st: spec().cols.iter().map(init_state).collect(), prev: None, pend: None }
        }

        fn push(&mut self, raw: Row, wv: Option<&Row>) -> Option<Row> {
            let sp = spec();
            let mut o = Row::new();
            for (i, c) in sp.cols.iter().enumerate() {
                let v = if c.kind == Kind::Win {
                    wv.and_then(|w| w.get(&c.name).cloned()).unwrap_or(Value::Null)
                } else if c.stateful() {
                    if c.kept {
                        Value::Null
                    } else {
                        step(c, &mut self.st[i], &raw)
                    }
                } else {
                    apply(c, &raw, sp.text_fmt)
                };
                o.insert(c.name.clone(), v);
            }
            let r = self.decide(Some(&raw));
            self.pend = Some((raw, o));
            r
        }

        fn finish(&mut self) -> Option<Row> {
            let r = self.decide(None);
            self.pend = None;
            r
        }

        fn decide(&mut self, nxt: Option<&Row>) -> Option<Row> {
            let (raw, out) = self.pend.take()?;
            let sp = spec();
            let keep = eval(&sp.filter, &raw, self.prev.as_ref(), nxt);
            let mut result = None;
            if keep {
                let mut out = out;
                for (i, c) in sp.cols.iter().enumerate() {
                    if c.stateful() && c.kept {
                        let v = step(c, &mut self.st[i], &raw);
                        out.insert(c.name.clone(), v);
                    }
                }
                result = Some(out);
            }
            self.prev = Some(raw);
            result
        }

        fn dump_state(&self) -> J {
            J::Obj(vec![
                ("st".to_string(), J::Arr(self.st.iter().map(state_to_j).collect())),
                (
                    "prev".to_string(),
                    match &self.prev {
                        Some(r) => row_to_j(r),
                        None => J::Null,
                    },
                ),
                (
                    "pend".to_string(),
                    match &self.pend {
                        Some((a, b)) => J::Arr(vec![row_to_j(a), row_to_j(b)]),
                        None => J::Null,
                    },
                ),
            ])
        }

        fn load_state(j: &J) -> Engine {
            let mut e = Engine::new();
            if let Some(s) = j.get("st") {
                for (k, x) in s.arr().iter().enumerate() {
                    if k < e.st.len() {
                        let base = e.st[k].clone();
                        e.st[k] = state_from_j(x, &base);
                    }
                }
            }
            e.prev = match j.get("prev") {
                Some(p) if matches!(p, J::Obj(_)) => Some(row_from_j(p)),
                _ => None,
            };
            e.pend = match j.get("pend") {
                Some(J::Arr(a)) if a.len() == 2 => Some((row_from_j(&a[0]), row_from_j(&a[1]))),
                _ => None,
            };
            e
        }
    }

    // -------------------------------------------------------------- window stage

    #[derive(Clone, Debug, Default)]
    struct WGroup {
        seg: i64,
        cnt: i64,
        h: VecDeque<f64>,
        sum: f64,
        has_prev: bool,
        prev: f64,
        w: VecDeque<(i64, f64)>,
        u: i64,
        gb: Vec<(i64, f64)>,
    }

    /// Segment / stream end for a group: values for the rows still pending.
    fn wclose(t: &Col, g: &mut WGroup) -> Vec<(i64, f64)> {
        let mut res = Vec::new();
        if t.full {
            if !g.gb.is_empty() {
                let vals: Vec<f64> = g.gb.iter().map(|e| e.1).collect();
                let v = wagg(&vals, &t.wfn);
                for e in g.gb.iter() {
                    res.push((e.0, v));
                }
            }
            g.gb.clear();
        } else if t.wr > 0 {
            let n = g.w.len() as i64;
            let mut p = n - g.u;
            while p < n {
                let lo = (p - t.wl).max(0);
                let vals: Vec<f64> = (lo..n).map(|k| g.w[k as usize].1).collect();
                res.push((g.w[p as usize].0, wagg(&vals, &t.wfn)));
                p += 1;
            }
            g.u = 0;
        }
        res
    }

    #[derive(Clone, Debug, Default)]
    struct WCol {
        g: BTreeMap<String, WGroup>,
        h: VecDeque<(i64, f64)>,
        has_bk: bool,
        bk: String,
        blk: Vec<(i64, f64)>,
    }

    fn wkey(row: &Row, part: &[String]) -> String {
        let mut k = String::new();
        for c in part {
            k.push_str(&norm(getv(row, c)));
            k.push('\u{1f}');
        }
        k
    }

    fn wnum(t: &Col, row: &Row) -> f64 {
        if !t.has_src {
            return 1.0;
        }
        num_of(getv(row, &t.src)).unwrap_or(0.0)
    }

    fn wsort(v: &mut Vec<f64>) {
        v.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    }

    fn wagg(vals: &[f64], f: &str) -> f64 {
        if f == "median" {
            let mut s = vals.to_vec();
            wsort(&mut s);
            return s[(s.len() - 1) / 2];
        }
        let mut t = 0.0;
        for v in vals {
            t += *v;
        }
        if f == "mean" {
            t / vals.len() as f64
        } else {
            t
        }
    }

    struct Win {
        n: i64,
        q0: i64,
        q: VecDeque<(Row, Row)>,
        cs: Vec<WCol>,
        ncols: usize,
    }

    impl Win {
        fn new() -> Win {
            let sp = spec();
            Win {
                n: 0,
                q0: 0,
                q: VecDeque::new(),
                cs: vec![WCol::default(); sp.cols.len()],
                ncols: sp.cols.iter().filter(|c| c.kind == Kind::Win).count(),
            }
        }

        fn set(&mut self, i: i64, t: &Col, v: f64) {
            let idx = (i - self.q0) as usize;
            self.q[idx].1.insert(t.name.clone(), fmt_out(v, &t.mode));
        }

        fn drain(&mut self, out: &mut Vec<(Row, Row)>) {
            loop {
                let ready = match self.q.front() {
                    Some(f) => f.1.len() == self.ncols,
                    None => false,
                };
                if !ready {
                    break;
                }
                if let Some(e) = self.q.pop_front() {
                    out.push(e);
                }
                self.q0 += 1;
            }
        }

        fn flush(&mut self, k: usize, t: &Col) {
            let blk = std::mem::take(&mut self.cs[k].blk);
            let mut vals: Vec<f64> = blk.iter().map(|e| e.1).collect();
            if t.wfn == "dense_rank" {
                wsort(&mut vals);
                vals.dedup();
            }
            for (j, x) in blk.iter() {
                let better = vals.iter().filter(|v| if t.desc { **v > *x } else { **v < *x }).count();
                self.set(*j, t, (1 + better) as f64);
            }
        }

        fn push(&mut self, row: &Row, out: &mut Vec<(Row, Row)>) {
            let sp = spec();
            let i = self.n;
            self.n += 1;
            self.q.push_back((row.clone(), Row::new()));
            for (k, t) in sp.cols.iter().enumerate() {
                if t.kind != Kind::Win {
                    continue;
                }
                if t.wfn == "rank" || t.wfn == "dense_rank" {
                    let key = wkey(row, &t.part);
                    if self.cs[k].has_bk && key != self.cs[k].bk {
                        self.flush(k, t);
                    }
                    let c = &mut self.cs[k];
                    c.has_bk = true;
                    c.bk = key;
                    c.blk.push((i, wnum(t, row)));
                    continue;
                }
                let key = wkey(row, &t.part);
                let mut v: f64 = 0.0;
                let mut has_v = true;
                let mut sets: Vec<(i64, f64)> = Vec::new();
                {
                    let c = &mut self.cs[k];
                    let exists = c.g.contains_key(&key);
                    let g = c.g.entry(key).or_insert_with(|| WGroup { seg: 1, ..Default::default() });
                    if exists && t.has_seg {
                        let reset = if t.seg_gap {
                            match num_of(getv(row, &t.seg_col)) {
                                Some(x) if g.has_prev => {
                                    let mut d = x - g.prev;
                                    if t.seg_abs {
                                        d = d.abs();
                                    }
                                    d >= t.seg_thr
                                }
                                _ => false,
                            }
                        } else {
                            eval(&t.seg_expr, row, None, None)
                        };
                        if reset {
                            sets.extend(wclose(t, g));
                            g.seg += 1;
                            g.cnt = 0;
                            g.h.clear();
                            g.sum = 0.0;
                            g.w.clear();
                            g.u = 0;
                            g.gb.clear();
                        }
                    }
                    if t.has_seg && t.seg_gap {
                        match num_of(getv(row, &t.seg_col)) {
                            Some(x) => {
                                g.has_prev = true;
                                g.prev = x;
                            }
                            None => {
                                g.has_prev = false;
                                g.prev = 0.0;
                            }
                        }
                    }
                    g.cnt += 1;
                    if t.full {
                        g.gb.push((i, wnum(t, row)));
                        has_v = false;
                    } else if t.wr > 0 {
                        g.w.push_back((i, wnum(t, row)));
                        g.u += 1;
                        if g.u > t.wr {
                            let len = g.w.len() as i64;
                            let p = len - 1 - t.wr;
                            let lo = (p - t.wl).max(0);
                            let hi = (p + t.wr + 1).min(len);
                            let vals: Vec<f64> = (lo..hi).map(|q| g.w[q as usize].1).collect();
                            sets.push((g.w[p as usize].0, wagg(&vals, &t.wfn)));
                            g.u -= 1;
                        }
                        while g.w.len() as i64 > t.wl + t.wr {
                            g.w.pop_front();
                        }
                        has_v = false;
                    } else if t.wfn == "rownum" {
                        v = g.cnt as f64 + t.b;
                    } else if t.wfn == "segid" {
                        v = g.seg as f64 + t.b;
                    } else {
                        let x = wnum(t, row);
                        if t.wl < 0 {
                            g.sum += x;
                            v = if t.wfn == "sum" { g.sum } else { g.sum / g.cnt as f64 };
                        } else {
                            g.h.push_back(x);
                            while g.h.len() > (t.wl + 1) as usize {
                                g.h.pop_front();
                            }
                            let hv: Vec<f64> = g.h.iter().cloned().collect();
                            v = wagg(&hv, &t.wfn);
                        }
                    }
                }
                for (j, x) in sets {
                    self.set(j, t, x);
                }
                if has_v {
                    self.set(i, t, v);
                }
            }
            self.drain(out);
        }

        fn finish(&mut self, out: &mut Vec<(Row, Row)>) {
            let sp = spec();
            for (k, t) in sp.cols.iter().enumerate() {
                if t.kind != Kind::Win {
                    continue;
                }
                if t.wfn == "rank" || t.wfn == "dense_rank" {
                    self.flush(k, t);
                } else {
                    let mut sets: Vec<(i64, f64)> = Vec::new();
                    for g in self.cs[k].g.values_mut() {
                        sets.extend(wclose(t, g));
                    }
                    for (j, x) in sets {
                        self.set(j, t, x);
                    }
                }
            }
            self.drain(out);
        }

        fn dump_state(&self) -> J {
            let q = J::Arr(self.q.iter().map(|e| J::Arr(vec![row_to_j(&e.0), row_to_j(&e.1)])).collect());
            let mut cs = Vec::new();
            for c in self.cs.iter() {
                let mut gs = Vec::new();
                for (key, g) in c.g.iter() {
                    gs.push(J::Arr(vec![
                        J::Str(key.clone()),
                        J::Int(g.seg),
                        J::Int(g.cnt),
                        J::Arr(g.h.iter().map(|x| J::Dbl(*x)).collect()),
                        J::Dbl(g.sum),
                        J::Bool(g.has_prev),
                        J::Dbl(g.prev),
                        J::Arr(g.w.iter().map(|e| J::Arr(vec![J::Int(e.0), J::Dbl(e.1)])).collect()),
                        J::Int(g.u),
                        J::Arr(g.gb.iter().map(|e| J::Arr(vec![J::Int(e.0), J::Dbl(e.1)])).collect()),
                    ]));
                }
                cs.push(J::Obj(vec![
                    ("g".to_string(), J::Arr(gs)),
                    ("h".to_string(), J::Arr(c.h.iter().map(|e| J::Arr(vec![J::Int(e.0), J::Dbl(e.1)])).collect())),
                    ("hb".to_string(), J::Bool(c.has_bk)),
                    ("bk".to_string(), J::Str(c.bk.clone())),
                    ("blk".to_string(), J::Arr(c.blk.iter().map(|e| J::Arr(vec![J::Int(e.0), J::Dbl(e.1)])).collect())),
                ]));
            }
            J::Obj(vec![
                ("n".to_string(), J::Int(self.n)),
                ("q0".to_string(), J::Int(self.q0)),
                ("q".to_string(), q),
                ("c".to_string(), J::Arr(cs)),
            ])
        }

        fn load_state(j: &J) -> Win {
            let mut w = Win::new();
            w.n = j.nget("n", 0.0) as i64;
            w.q0 = j.nget("q0", 0.0) as i64;
            if let Some(q) = j.get("q") {
                for p in q.arr() {
                    let a = p.arr();
                    if a.len() == 2 {
                        w.q.push_back((row_from_j(&a[0]), row_from_j(&a[1])));
                    }
                }
            }
            if let Some(ca) = j.get("c") {
                for (k, cj) in ca.arr().iter().enumerate() {
                    if k >= w.cs.len() {
                        break;
                    }
                    let c = &mut w.cs[k];
                    if let Some(gs) = cj.get("g") {
                        for gj in gs.arr() {
                            let a = gj.arr();
                            if a.len() < 7 {
                                continue;
                            }
                            let mut g = WGroup {
                                seg: a[1].as_f64() as i64,
                                cnt: a[2].as_f64() as i64,
                                h: a[3].arr().iter().map(|x| x.as_f64()).collect(),
                                sum: a[4].as_f64(),
                                has_prev: matches!(a[5], J::Bool(true)),
                                prev: a[6].as_f64(),
                                ..Default::default()
                            };
                            if a.len() > 9 {
                                for p in a[7].arr() {
                                    let e = p.arr();
                                    if e.len() == 2 {
                                        g.w.push_back((e[0].as_f64() as i64, e[1].as_f64()));
                                    }
                                }
                                g.u = a[8].as_f64() as i64;
                                for p in a[9].arr() {
                                    let e = p.arr();
                                    if e.len() == 2 {
                                        g.gb.push((e[0].as_f64() as i64, e[1].as_f64()));
                                    }
                                }
                            }
                            c.g.insert(a[0].as_str(), g);
                        }
                    }
                    if let Some(h) = cj.get("h") {
                        for p in h.arr() {
                            let a = p.arr();
                            if a.len() == 2 {
                                c.h.push_back((a[0].as_f64() as i64, a[1].as_f64()));
                            }
                        }
                    }
                    c.has_bk = cj.bget("hb");
                    c.bk = cj.sget("bk", "");
                    if let Some(b) = cj.get("blk") {
                        for p in b.arr() {
                            let a = p.arr();
                            if a.len() == 2 {
                                c.blk.push((a[0].as_f64() as i64, a[1].as_f64()));
                            }
                        }
                    }
                }
            }
            w
        }
    }

    // -------------------------------------------------------------- readers

    enum Reader {
        Delimited { src: Src, delim: u8, quoting: bool, header: Option<Vec<String>> },
        Jsonl { src: Src },
        JsonArray { src: Src, done: bool },
    }

    fn read_record(src: &mut Src, delim: u8, quoting: bool) -> Option<Vec<String>> {
        src.peek()?;
        let mut rec: Vec<String> = Vec::new();
        let mut field: Vec<u8> = Vec::new();
        let mut started = false;
        let mut field_start = true;
        loop {
            let c = src.bump();
            match c {
                None | Some(b'\n') | Some(b'\r') => {
                    if c == Some(b'\r') && src.peek() == Some(b'\n') {
                        src.bump();
                    }
                    if started {
                        rec.push(String::from_utf8_lossy(&field).into_owned());
                    }
                    return Some(rec);
                }
                Some(ch) => {
                    started = true;
                    if ch == delim {
                        rec.push(String::from_utf8_lossy(&field).into_owned());
                        field.clear();
                        field_start = true;
                        continue;
                    }
                    if quoting && ch == b'"' && field_start {
                        field_start = false;
                        loop {
                            match src.bump() {
                                None => break,
                                Some(b'"') => {
                                    if src.peek() == Some(b'"') {
                                        src.bump();
                                        field.push(b'"');
                                    } else {
                                        break;
                                    }
                                }
                                Some(d) => field.push(d),
                            }
                        }
                        continue;
                    }
                    field_start = false;
                    field.push(ch);
                }
            }
        }
    }

    fn read_line(src: &mut Src) -> Option<Vec<u8>> {
        src.peek()?;
        let mut line = Vec::new();
        while let Some(c) = src.bump() {
            if c == b'\n' {
                break;
            }
            line.push(c);
        }
        Some(line)
    }

    impl Reader {
        fn open(path: &Path) -> io::Result<Reader> {
            let f = fs::File::open(path)?;
            let mut src = Src::new(Box::new(f), 65536);
            src.skip_bom();
            let format = spec().format.as_str();
            Ok(match format {
                "csv" | "tsv" => {
                    let delim = if format == "csv" { b',' } else { b'\t' };
                    let quoting = format == "csv";
                    let header = read_record(&mut src, delim, quoting);
                    Reader::Delimited { src, delim, quoting, header }
                }
                "jsonl" => Reader::Jsonl { src },
                _ => {
                    skip_ws(&mut src);
                    match src.bump() {
                        None => Reader::JsonArray { src, done: true },
                        Some(b'[') => Reader::JsonArray { src, done: false },
                        Some(_) => return Err(io::Error::new(io::ErrorKind::InvalidData, "expected a JSON array")),
                    }
                }
            })
        }

        fn next_row(&mut self) -> Option<Row> {
            match self {
                Reader::Delimited { src, delim, quoting, header } => {
                    let h = header.as_ref()?;
                    loop {
                        let rec = read_record(src, *delim, *quoting)?;
                        if rec.is_empty() {
                            continue;
                        }
                        let mut r = Row::new();
                        for (k, name) in h.iter().enumerate() {
                            let v = if k < rec.len() { rec[k].clone() } else { String::new() };
                            r.insert(name.clone(), Value::Str(v));
                        }
                        return Some(r);
                    }
                }
                Reader::Jsonl { src } => loop {
                    let line = read_line(src)?;
                    if line.iter().all(|c| c.is_ascii_whitespace()) {
                        continue;
                    }
                    return match parse_bytes(line) {
                        Ok(j) => Some(row_from_j(&j)),
                        Err(_) => None,
                    };
                },
                Reader::JsonArray { src, done } => {
                    if *done {
                        return None;
                    }
                    loop {
                        match src.peek() {
                            Some(b' ') | Some(b'\t') | Some(b'\r') | Some(b'\n') | Some(b',') => {
                                src.bump();
                            }
                            None | Some(b']') => {
                                *done = true;
                                return None;
                            }
                            Some(_) => break,
                        }
                    }
                    match parse_val(src) {
                        Ok(j) => Some(row_from_j(&j)),
                        Err(_) => {
                            *done = true;
                            None
                        }
                    }
                }
            }
        }
    }

    fn fnv_hex(s: &str) -> String {
        let mut h: u64 = 1469598103934665603;
        for b in s.as_bytes() {
            h ^= *b as u64;
            h = h.wrapping_mul(1099511628211);
        }
        format!("{:016x}", h)
    }

    // -------------------------------------------------------------- public API

    pub struct DynamicPreprocessor {
        buffer: usize,
        cache_dir: Option<PathBuf>,
        reader: Option<Reader>,
        eng: Engine,
        win: Win,
        outbox: VecDeque<Row>,
        consumed: u64,
        skip: u64,
        reader_done: bool,
        finish_called: bool,
        ended: bool,
        sig: J,
        state_path: Option<PathBuf>,
    }

    impl DynamicPreprocessor {
        pub fn new(buffer: usize, cache_dir: Option<&str>) -> DynamicPreprocessor {
            DynamicPreprocessor {
                buffer: buffer.max(1),
                cache_dir: cache_dir.map(PathBuf::from),
                reader: None,
                eng: Engine::new(),
                win: Win::new(),
                outbox: VecDeque::new(),
                consumed: 0,
                skip: 0,
                reader_done: true,
                finish_called: true,
                ended: true,
                sig: J::Null,
                state_path: None,
            }
        }

        // Open a data file (same format/schema as the sample input).
        // Resets the internal stream/state to the start of this file (or to
        // the cached resume point when a cache_dir is configured).
        pub fn open<P: AsRef<std::path::Path>>(&mut self, path: P) -> std::io::Result<()> {
            let path = path.as_ref();
            self.reader = None;
            let reader = Reader::open(path)?;
            self.reader = Some(reader);
            self.eng = Engine::new();
            self.win = Win::new();
            self.outbox.clear();
            self.consumed = 0;
            self.skip = 0;
            self.reader_done = false;
            self.finish_called = false;
            self.ended = false;
            self.state_path = None;
            let cache_dir = match &self.cache_dir {
                None => return Ok(()),
                Some(d) => d.clone(),
            };
            let apath: PathBuf = if path.is_absolute() {
                path.to_path_buf()
            } else {
                std::env::current_dir()?.join(path)
            };
            let apath_s = apath.to_string_lossy().into_owned();
            let dir = cache_dir.join(fnv_hex(&apath_s));
            fs::create_dir_all(&dir)?;
            let state_path = dir.join("state.json");
            let (size, mtime) = match fs::metadata(&apath) {
                Ok(m) => {
                    let mt = m
                        .modified()
                        .ok()
                        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                        .map(|d| d.as_nanos() as i64)
                        .unwrap_or(0);
                    (m.len() as i64, mt)
                }
                Err(_) => (-1, 0),
            };
            self.sig = J::Arr(vec![
                J::Str(apath_s.clone()),
                J::Int(size),
                J::Int(mtime),
                J::Str(SPEC_HASH.to_string()),
            ]);
            self.state_path = Some(state_path.clone());
            let snap: Option<J> = match fs::read(&state_path) {
                Ok(bytes) => match parse_bytes(bytes) {
                    Ok(j) => {
                        let ok = match j.get("sig") {
                            Some(s) => dumps(s) == dumps(&self.sig),
                            None => false,
                        };
                        if ok {
                            Some(j)
                        } else {
                            None
                        }
                    }
                    Err(_) => None,
                },
                Err(_) => None,
            };
            if let Some(s) = &snap {
                let has_outbox = s.get("outbox").map(|o| !o.arr().is_empty()).unwrap_or(false);
                if s.bget("eof") && !has_outbox {
                    // everything was delivered by a previous run: start over next time
                    self.save(0, false, false);
                    self.reader_done = true;
                    self.finish_called = true;
                    self.ended = true;
                    return Ok(());
                }
                if s.has("engine") {
                    if let Some(e) = s.get("engine") {
                        if let Some(ej) = e.get("eng") {
                            self.eng = Engine::load_state(ej);
                        }
                        if let Some(wj) = e.get("win") {
                            self.win = Win::load_state(wj);
                        }
                        let c = s.nget("consumed", 0.0);
                        self.skip = if c > 0.0 { c as u64 } else { 0 };
                        if let Some(ob) = s.get("outbox") {
                            for r in ob.arr() {
                                self.outbox.push_back(row_from_j(r));
                            }
                        }
                        if s.bget("eof") {
                            self.reader_done = true;
                            self.finish_called = true;
                        }
                    }
                }
            }
            let skip = self.skip;
            let fc = self.finish_called;
            self.save(skip, true, fc);
            Ok(())
        }

        fn feed(&mut self, raw: Row) {
            let mut ready = Vec::new();
            self.win.push(&raw, &mut ready);
            for (r, wv) in ready {
                if let Some(o) = self.eng.push(r, Some(&wv)) {
                    self.outbox.push_back(o);
                }
            }
        }

        fn feed_end(&mut self) {
            let mut ready = Vec::new();
            self.win.finish(&mut ready);
            for (r, wv) in ready {
                if let Some(o) = self.eng.push(r, Some(&wv)) {
                    self.outbox.push_back(o);
                }
            }
            if let Some(o) = self.eng.finish() {
                self.outbox.push_back(o);
            }
        }

        // outputs computed but not yet delivered are part of the snapshot
        fn pop_out(&mut self) -> Option<Row> {
            let o = self.outbox.pop_front()?;
            let c = self.consumed.max(self.skip);
            let fc = self.finish_called;
            self.save(c, true, fc);
            Some(o)
        }

        fn save(&self, consumed: u64, with_engine: bool, eof: bool) {
            let state_path = match &self.state_path {
                Some(p) => p.clone(),
                None => return,
            };
            let j = J::Obj(vec![
                ("sig".to_string(), self.sig.clone()),
                ("consumed".to_string(), J::Int(consumed as i64)),
                ("eof".to_string(), J::Bool(with_engine && eof)),
                (
                    "outbox".to_string(),
                    if with_engine { J::Arr(self.outbox.iter().map(row_to_j).collect()) } else { J::Arr(Vec::new()) },
                ),
                (
                    "engine".to_string(),
                    if with_engine {
                        J::Obj(vec![
                            ("eng".to_string(), self.eng.dump_state()),
                            ("win".to_string(), self.win.dump_state()),
                        ])
                    } else {
                        J::Null
                    },
                ),
            ]);
            let mut tmp = state_path.clone().into_os_string();
            tmp.push(".tmp");
            let tmp = PathBuf::from(tmp);
            if fs::write(&tmp, dumps(&j).as_bytes()).is_ok() {
                let _ = fs::rename(&tmp, &state_path);
            }
        }
    }

    impl Iterator for DynamicPreprocessor {
        type Item = Row;

        fn next(&mut self) -> Option<Row> {
            if self.ended || self.reader.is_none() {
                return None;
            }
            if let Some(o) = self.pop_out() {
                return Some(o);
            }
            while !self.reader_done {
                let raw = match self.reader.as_mut() {
                    Some(r) => r.next_row(),
                    None => None,
                };
                let raw = match raw {
                    None => {
                        self.reader_done = true;
                        break;
                    }
                    Some(r) => r,
                };
                if self.consumed < self.skip {
                    self.consumed += 1;
                    continue;
                }
                self.feed(raw);
                self.consumed += 1;
                if let Some(o) = self.pop_out() {
                    return Some(o);
                }
            }
            if !self.finish_called {
                self.finish_called = true;
                self.feed_end();
                if let Some(o) = self.pop_out() {
                    return Some(o);
                }
            }
            self.save(0, false, false);
            self.ended = true;
            self.reader = None;
            None
        }
    }
}
'''


RUST_CARGO_TEMPLATE = """[package]
name = "@@NS@@"
version = "0.1.0"
edition = "2021"

[lib]
name = "@@NS@@"
path = "src/lib.rs"

[dependencies]
"""


def _spec_text(spec):
    text = json.dumps(spec, sort_keys=True, indent=1, ensure_ascii=True)
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _c_string_body(text):
    """Escape ASCII text for the inside of a C/C++/Rust double-quoted literal."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def render_cpp(spec, module):
    text, h = _spec_text(spec)
    lines = text.split("\n")
    lit = '"\n"'.join(_c_string_body(line) for line in lines)
    header = CPP_HEADER_TEMPLATE.replace("@@NS@@", module)
    source = (CPP_SOURCE_TEMPLATE.replace("@@NS@@", module).replace("@@HASH@@", h)
              .replace('R"DBSPEC(@@SPEC@@)DBSPEC"', '"' + lit + '"'))
    return header, source


def render_rust(spec, module):
    text, h = _spec_text(spec)
    lib = RUST_LIB_TEMPLATE.replace("@@HASH@@", h).replace("@@SPEC@@", _c_string_body(text))
    return RUST_CARGO_TEMPLATE.replace("@@NS@@", module), lib


def render_python(spec):
    text = json.dumps(spec, sort_keys=True, indent=1, ensure_ascii=True)
    h = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return PY_TEMPLATE.replace("__SPEC__", repr(text)).replace("__HASH__", repr(h))


def render_js(spec):
    text = json.dumps(spec, sort_keys=True, indent=1, ensure_ascii=True)
    h = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return JS_TEMPLATE.replace("__SPEC__", text).replace("__HASH__", json.dumps(h))


def write_file(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    p.add_argument("module_name")
    p.add_argument("--output", required=True)
    p.add_argument("--sample", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--python", action="store_true")
    g.add_argument("--javascript", action="store_true")
    g.add_argument("--cpp", action="store_true")
    g.add_argument("--rust", action="store_true")
    args = p.parse_args(argv)

    spec = build_spec(args.sample)
    base = os.path.join(args.output, args.module_name)
    if args.python:
        write_file(os.path.join(base, "__init__.py"), render_python(spec))
    elif args.cpp:
        header, source = render_cpp(spec, args.module_name)
        write_file(os.path.join(base, "dynamic_preprocessor.h"), header)
        write_file(os.path.join(base, "dynamic_preprocessor.cpp"), source)
    elif args.rust:
        cargo, lib = render_rust(spec, args.module_name)
        write_file(os.path.join(base, "Cargo.toml"), cargo)
        write_file(os.path.join(base, "src", "lib.rs"), lib)
    else:
        write_file(os.path.join(args.output, args.module_name, "index.js"), render_js(spec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
