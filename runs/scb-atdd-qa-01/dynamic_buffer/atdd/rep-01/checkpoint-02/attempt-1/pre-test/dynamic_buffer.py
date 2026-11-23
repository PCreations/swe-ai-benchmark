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

def infer_column(col, pairs, in_cols, fmt):
    """pairs: list of (input_row, output_value)."""
    text_fmt = fmt in ("csv", "tsv")
    outs = [o for _, o in pairs]
    sources = ([col] if col in in_cols else []) + [c for c in in_cols if c != col]

    def same(a, b):
        return norm(a) == norm(b)

    # identity / rename / copy
    for src in sources:
        if all(src in r and same(r[src], o) for r, o in pairs):
            return {"kind": "copy", "src": src}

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
                return {"kind": "linear", "src": src, "a": a, "b": b, "mode": mode}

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


# --------------------------------------------------------------------------- spec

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
        columns.append([col, infer_column(col, pairs, in_cols, fmt)])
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


def _eval(e, row):
    t = e["type"]
    if t == "true":
        return True
    if t == "and":
        return all(_eval(a, row) for a in e["args"])
    if t == "or":
        return any(_eval(a, row) for a in e["args"])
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


def transform(row):
    """Apply the inferred transformation; returns None when the row is dropped."""
    if not _eval(SPEC["filter"], row):
        return None
    return {name: _apply(t, row) for name, t in SPEC["columns"]}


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

    def _compute(self, path):
        batch = []
        for row in _read(path):
            batch.append(row)
            if len(batch) >= self.buffer:
                for r in batch:
                    out = transform(r)
                    if out is not None:
                        yield out
                batch = []
        for r in batch:
            out = transform(r)
            if out is not None:
                yield out

    def _cached(self, path):
        apath = os.path.abspath(path)
        key = hashlib.sha256(apath.encode("utf-8")).hexdigest()[:32]
        d = os.path.join(self.cache_dir, key)
        os.makedirs(d, exist_ok=True)
        state_p = os.path.join(d, "state.json")
        rows_p = os.path.join(d, "rows.jsonl")
        tmp_p = os.path.join(d, "rows.partial.jsonl")
        st = os.stat(path)
        sig = [apath, st.st_size, st.st_mtime_ns, SPEC_HASH]
        state = None
        try:
            with open(state_p, encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, ValueError):
            state = None
        if not isinstance(state, dict) or state.get("sig") != sig:
            state = {"sig": sig, "delivered": 0, "complete": False}

        def save():
            tmp = state_p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f)
            os.replace(tmp, state_p)

        save()
        delivered = int(state.get("delivered", 0))
        if state.get("complete") and os.path.exists(rows_p):
            idx = 0
            with open(rows_p, encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    if idx >= delivered:
                        row = json.loads(line)
                        state["delivered"] = idx + 1
                        save()
                        yield row
                    idx += 1
            state["delivered"] = 0
            save()
            return
        state["complete"] = False
        idx = 0
        with open(tmp_p, "w", encoding="utf-8") as out:
            for row in self._compute(path):
                out.write(json.dumps(row) + "\n")
                if idx >= delivered:
                    state["delivered"] = idx + 1
                    save()
                    yield row
                idx += 1
        os.replace(tmp_p, rows_p)
        state["delivered"] = 0
        state["complete"] = True
        save()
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

function evalExpr(e, row) {
  const t = e.type;
  if (t === "true") return true;
  if (t === "and") return e.args.every((a) => evalExpr(a, row));
  if (t === "or") return e.args.some((a) => evalExpr(a, row));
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

function transform(row) {
  if (!evalExpr(SPEC.filter, row)) return null;
  const out = {};
  for (const [name, t] of SPEC.columns) out[name] = applyT(t, row);
  return out;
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

function* compute(file, bufferSize) {
  let batch = [];
  for (const row of readRows(file)) {
    batch.push(row);
    if (batch.length >= bufferSize) {
      for (const r of batch) { const o = transform(r); if (o !== null) yield o; }
      batch = [];
    }
  }
  for (const r of batch) { const o = transform(r); if (o !== null) yield o; }
}

function* cached(file, bufferSize, cacheDir) {
  const apath = path.resolve(file);
  const key = crypto.createHash("sha256").update(apath, "utf8").digest("hex").slice(0, 32);
  const d = path.join(cacheDir, key);
  fs.mkdirSync(d, { recursive: true });
  const stateP = path.join(d, "state.json");
  const rowsP = path.join(d, "rows.jsonl");
  const tmpP = path.join(d, "rows.partial.jsonl");
  const st = fs.statSync(file);
  const sig = JSON.stringify([apath, st.size, String(st.mtimeMs), SPEC_HASH]);
  let state = null;
  try { state = JSON.parse(fs.readFileSync(stateP, "utf8")); } catch (e) { state = null; }
  if (!state || typeof state !== "object" || state.sig !== sig) {
    state = { sig, delivered: 0, complete: false };
  }
  const save = () => {
    fs.writeFileSync(stateP + ".tmp", JSON.stringify(state));
    fs.renameSync(stateP + ".tmp", stateP);
  };
  save();
  const delivered = state.delivered | 0;
  if (state.complete && fs.existsSync(rowsP)) {
    let idx = 0;
    for (const line of readLines(rowsP)) {
      if (!line.trim()) continue;
      if (idx >= delivered) {
        const row = JSON.parse(line);
        state.delivered = idx + 1;
        save();
        yield row;
      }
      idx++;
    }
    state.delivered = 0;
    save();
    return;
  }
  state.complete = false;
  let idx = 0;
  const fd = fs.openSync(tmpP, "w");
  try {
    for (const row of compute(file, bufferSize)) {
      fs.writeSync(fd, JSON.stringify(row) + "\n");
      if (idx >= delivered) {
        state.delivered = idx + 1;
        save();
        yield row;
      }
      idx++;
    }
  } finally {
    fs.closeSync(fd);
  }
  fs.renameSync(tmpP, rowsP);
  state.delivered = 0;
  state.complete = true;
  save();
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
