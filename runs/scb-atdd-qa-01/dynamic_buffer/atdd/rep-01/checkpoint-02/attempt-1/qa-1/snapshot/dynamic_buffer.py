#!/usr/bin/env python3
"""dynamic_buffer.py - infer a row transformation from a sample and generate a
streaming `DynamicPreprocessor` module (Python package or Node.js module).

Usage:
    python dynamic_buffer.py <module_name> --output <dir> --sample <dir> (--python | --javascript)
"""

import argparse
import csv
import hashlib
import json
import math
import os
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


def row_atoms(inp, in_cols):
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
        cands = []
        for key in sorted(distinct, key=lambda k: (k[0], repr(k[1]))):
            m = 0
            for i, v in enumerate(vals):
                if norm(v) == key:
                    m |= 1 << i
            cands.append((2 + pen, m, {"type": "cmp", "col": col, "op": "==", "value": distinct[key],
                                       "numeric": False}))
        if numeric:
            for t in sorted(set(nums)):
                for op in (">=", ">", "<=", "<"):
                    m = 0
                    for i, x in enumerate(nums):
                        if (op == ">=" and x >= t) or (op == ">" and x > t) or \
                                (op == "<=" and x <= t) or (op == "<" and x < t):
                            m |= 1 << i
                    tie = 0.001 if op in (">=", "<=") else 0
                    cands.append((2 + pen + tie, m, {"type": "cmp", "col": col, "op": op, "value": t,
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


def infer_stateful(col, inp, idx, outs, in_cols, fmt, phase):
    n = len(inp)
    if n < 2 or len(idx) < 2:
        return None
    if phase == "fsm":
        return infer_fsm(col, inp, idx, outs, in_cols)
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
    atoms = [a for a in row_atoms(inp, [c for c in in_cols if c != col]) if a[0] < 8]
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
        for cost, _, m, atom in atoms:
            if m & req == req and m & ~allowed == 0:
                rules.append([atom, labels[lk]])
                break
        else:
            return None
    cur, sim = outs[0], []
    for r in inp:
        for atom, lab in rules:
            if eval_atom(atom, r):
                cur = lab
                break
        sim.append(norm(cur))
    if sim != keys:
        return None
    return {"kind": "fsm", "initial": outs[0], "rules": rules}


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
    for col in out_cols:
        pairs = [(inp[i], o[col]) for i, o in zip(idx, out) if col in o]
        stateful = None
        if len(pairs) == len(idx):
            outs = [o for _, o in pairs]
            stateful = (lambda ph, c=col, os_=outs: infer_stateful(c, inp, idx, os_, in_cols, fmt, ph))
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


def transform(row):
    """Stateless view of the transformation for a single row (no neighbours,
    fresh state); returns None when the row is dropped."""
    if not _eval(SPEC["filter"], row):
        return None
    return {name: (_step(t, _init(t), row) if t["kind"] in STATEFUL else _apply(t, row))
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

    def push(self, row):
        out = {}
        for name, t in SPEC["columns"]:
            if t["kind"] in STATEFUL:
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
        eng = _Engine()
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

        def save(consumed, eng, done=False):
            tmp = state_p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"sig": sig, "consumed": consumed, "done": done,
                           "engine": None if eng is None else eng.dump()}, f)
            os.replace(tmp, state_p)

        if snap is not None and snap.get("done"):
            # everything was delivered by a previous run: start over next time
            save(0, None)
            return
        if snap is not None and snap.get("engine") is not None:
            eng = _Engine(snap["engine"])
            skip = int(snap.get("consumed", 0))
        else:
            eng = _Engine()
            skip = 0
        save(skip, eng)
        consumed = 0
        for batch in self._batches(path):
            for row in batch:
                if consumed < skip:
                    consumed += 1
                    continue
                outs = eng.push(row)
                consumed += 1
                for out in outs:
                    save(consumed, eng)
                    yield out
        for out in eng.finish():
            save(consumed, eng, done=True)
            yield out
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
  const out = {};
  for (const [name, t] of SPEC.columns) {
    out[name] = STATEFUL.includes(t.kind) ? step(t, initState(t), row) : applyT(t, row);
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
  push(row) {
    const out = {};
    for (const [name, t] of SPEC.columns) {
      if (STATEFUL.includes(t.kind)) out[name] = t.scope === "kept" ? null : step(t, this.st[name], row);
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
  const eng = new Engine(null);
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
  const save = (consumed, eng, done) => {
    const data = { sig, consumed, done: !!done, engine: eng ? eng.dump() : null };
    fs.writeFileSync(stateP + ".tmp", JSON.stringify(data));
    fs.renameSync(stateP + ".tmp", stateP);
  };
  if (snap && snap.done) { save(0, null, false); return; }
  let eng;
  let skip = 0;
  if (snap && snap.engine) { eng = new Engine(snap.engine); skip = snap.consumed | 0; }
  else eng = new Engine(null);
  save(skip, eng, false);
  let consumed = 0;
  for (const batch of batches(file, bufferSize)) {
    for (const row of batch) {
      if (consumed < skip) { consumed++; continue; }
      const outs = eng.push(row);
      consumed++;
      for (const o of outs) { save(consumed, eng, false); yield o; }
    }
  }
  for (const o of eng.finish()) { save(consumed, eng, true); yield o; }
  save(0, null, false);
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
    args = p.parse_args(argv)

    spec = build_spec(args.sample)
    if args.python:
        write_file(os.path.join(args.output, args.module_name, "__init__.py"), render_python(spec))
    else:
        write_file(os.path.join(args.output, args.module_name, "index.js"), render_js(spec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
