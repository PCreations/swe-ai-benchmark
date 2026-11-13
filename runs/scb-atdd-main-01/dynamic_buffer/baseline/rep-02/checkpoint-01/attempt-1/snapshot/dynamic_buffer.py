#!/usr/bin/env python3
"""Code generator: infers a row-wise transformation from a sample
input/output pair and emits a streaming ``DynamicPreprocessor`` module
(Python package or Node.js module) implementing it."""

import argparse
import csv
import json
import math
import os
import sys
from decimal import Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(HERE, "templates")
FORMATS = ("csv", "tsv", "jsonl", "json")

BASE_OPS = [[], [["strip"]], [["lower"]], [["upper"]],
            [["strip"], ["lower"]], [["strip"], ["upper"]]]
SPLIT_SEPS = [None, " ", ",", ";", "|", "-", "_", "/", ":", ".", "@", "\t"]
CONCAT_SEPS = [" ", "", "-", "_", ", ", ",", "/", ":", "|", ";", ".", " - "]
TOL = 1e-9


def read_template(name):
    with open(os.path.join(TEMPLATE_DIR, name), "r", encoding="utf-8") as f:
        return f.read()


def load_runtime(fmt):
    """Execute the Python runtime template so inference uses exactly the
    same evaluation semantics as the generated code."""
    cfg = {"format": fmt, "filter": {"op": "true"}, "columns": []}
    code = read_template("runtime.py.tmpl").replace(
        "__CONFIG_JSON__", json.dumps(json.dumps(cfg)))
    ns = {"__name__": "_dynbuf_runtime"}
    exec(compile(code, "<runtime>", "exec"), ns)
    return ns


# ---------------------------------------------------------------------------
# value helpers
# ---------------------------------------------------------------------------
def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def vkey(v):
    if v is None:
        return ("z",)
    if isinstance(v, bool):
        return ("b", v)
    if is_number(v):
        return ("n", float(v))
    if isinstance(v, str):
        return ("s", v)
    return ("o", repr(v))


def values_match(a, b, textual):
    if textual:
        return a == b
    if is_number(a) and is_number(b):
        fa, fb = float(a), float(b)
        return abs(fa - fb) <= TOL * max(1.0, abs(fa), abs(fb))
    return vkey(a) == vkey(b)


def popcount(x):
    return bin(x).count("1")


# ---------------------------------------------------------------------------
# inference
# ---------------------------------------------------------------------------
class Inferrer(object):
    def __init__(self, fmt, inputs, in_cols, outputs, out_cols):
        self.fmt = fmt
        self.textual = fmt in ("csv", "tsv")
        self.rt = load_runtime(fmt)
        self.inputs = inputs
        self.in_cols = in_cols
        self.outputs = outputs
        self.out_cols = out_cols

    # -- evaluation helpers -------------------------------------------------
    def compute(self, spec, row):
        return self.rt["_compute_column"](spec, row)

    def to_num(self, v):
        return self.rt["_to_num"](v)

    def to_s(self, v):
        return v if isinstance(v, str) else self.rt["_to_s"](v)

    def out_vals(self, k):
        return [r.get(k) for r in self.outputs]

    # -- spec families ------------------------------------------------------
    def split_specs_for(self, c):
        strs = [r.get(c) for r in self.inputs if isinstance(r.get(c), str)]
        if not strs:
            return
        for sep in SPLIT_SEPS:
            if sep is None:
                if not any(len(s.split()) > 1 for s in strs):
                    continue
                m = max(len(s.split()) for s in strs)
            else:
                if not any(sep in s for s in strs):
                    continue
                m = max(len(s.split(sep)) for s in strs)
            for idx in list(range(min(m, 8))) + [-1]:
                for sp in (False, True):
                    yield {"kind": "col", "src": c, "ops": [["split", sep, idx, sp]]}

    def concat_specs(self, cols):
        for c1 in cols:
            for c2 in cols:
                if c1 == c2:
                    continue
                for sep in CONCAT_SEPS:
                    for ops in ([], [["strip"]]):
                        yield {"kind": "concat", "sep": sep, "parts": [
                            {"src": c1, "ops": ops}, {"src": c2, "ops": ops}]}

    def affix_specs(self, cols, o0, rows):
        seen = set()
        for c in cols:
            for oi, ops in enumerate(BASE_OPS):
                for r in rows:
                    u = self.to_s(self.compute({"kind": "col", "src": c, "ops": ops}, r))
                    if not u:
                        continue
                    start = o0.find(u)
                    while start != -1:
                        p, s = o0[:start], o0[start + len(u):]
                        if (p or s) and (c, oi, p, s) not in seen:
                            seen.add((c, oi, p, s))
                            yield {"kind": "col", "src": c,
                                   "ops": ops + [["affix", p, s]]}
                        start = o0.find(u, start + 1)

    # -- candidate generation (alignment-free) ------------------------------
    def plausible_candidates(self, k, extended):
        """Value vectors (over input rows) of specs whose image covers all
        output values of column k.  ``None`` stands for "constant"."""
        outs = self.out_vals(k)
        need = []
        seen_need = set()
        for v in outs:
            kk = vkey(v)
            if kk not in seen_need:
                seen_need.add(kk)
                need.append(kk)
        specs = []
        for c in self.in_cols:
            for ops in BASE_OPS:
                specs.append({"kind": "col", "src": c, "ops": ops})
        if extended:
            for c in self.in_cols:
                specs.extend(self.split_specs_for(c))
            if outs and all(isinstance(v, str) for v in outs):
                specs.extend(self.concat_specs(self.in_cols))
                specs.extend(self.affix_specs(self.in_cols, outs[0], self.inputs[:200]))
        result = []
        seen_vec = set()
        for spec in specs:
            vec = tuple(vkey(self.compute(spec, r)) for r in self.inputs)
            if vec in seen_vec:
                continue
            seen_vec.add(vec)
            img = set(vec)
            if all(n in img for n in need):
                result.append(vec)
        if len(need) == 1 and len(outs) >= 2:
            result.append(None)
        return result

    # -- alignment ------------------------------------------------------------
    def align(self):
        n_in, n_out = len(self.inputs), len(self.outputs)
        if n_out == 0:
            return []
        if n_out >= n_in:
            return list(range(min(n_in, n_out)))
        okeys = [[vkey(r.get(k)) for k in self.out_cols] for r in self.outputs]

        def informative(v):
            return bool(v) and any(x is not None for x in v)

        cands = {}
        for ki, k in enumerate(self.out_cols):
            cands[ki] = self.plausible_candidates(k, extended=False)
        if not any(informative(v) for v in cands.values()):
            for ki, k in enumerate(self.out_cols):
                cands[ki] = self.plausible_candidates(k, extended=True)
        usable = [ki for ki in range(len(self.out_cols)) if informative(cands[ki])]
        attempts = [usable]
        same = [ki for ki in usable if self.out_cols[ki] in self.in_cols]
        if same and same != usable:
            attempts.append(same)
        for cols in attempts:
            if not cols:
                continue
            for mode in ("early", "late"):
                res = self.greedy(cols, cands, okeys, mode)
                if res is not None:
                    return res
        return self.align_linear() or list(range(n_out))

    def greedy(self, cols, cands, okeys, mode):
        n_in, n_out = len(self.inputs), len(self.outputs)

        def compat(i, j):
            for ki in cols:
                ok = False
                for vec in cands[ki]:
                    if vec is None or vec[i] == okeys[j][ki]:
                        ok = True
                        break
                if not ok:
                    return False
            return True

        if mode == "early":
            res = []
            i = 0
            for j in range(n_out):
                while i < n_in and not compat(i, j):
                    i += 1
                if i >= n_in:
                    return None
                res.append(i)
                i += 1
            return res
        res = []
        i = n_in - 1
        for j in range(n_out - 1, -1, -1):
            while i >= 0 and not compat(i, j):
                i -= 1
            if i < 0:
                return None
            res.append(i)
            i -= 1
        return res[::-1]

    def align_linear(self):
        """Last resort: align using a numeric linear relation."""
        n_in, n_out = len(self.inputs), len(self.outputs)
        for k in self.out_cols:
            ys = []
            for r in self.outputs:
                v = r.get(k)
                ys.append(self.to_num(v) if self.textual else (v if is_number(v) else None))
            if any(y is None for y in ys):
                continue
            j1 = next((j for j in range(1, n_out) if ys[j] != ys[0]), None)
            if j1 is None:
                continue
            for c in self.in_cols:
                xs = [self.to_num(r.get(c)) for r in self.inputs]
                lim = min(n_in, 80)
                for i0 in range(lim):
                    if xs[i0] is None:
                        continue
                    for i1 in range(i0 + 1, lim):
                        if xs[i1] is None or xs[i1] == xs[i0]:
                            continue
                        a = (ys[j1] - ys[0]) / (xs[i1] - xs[i0])
                        b = ys[0] - a * xs[i0]
                        res = []
                        i = 0
                        for j in range(n_out):
                            while i < n_in and not (
                                    xs[i] is not None and
                                    abs(a * xs[i] + b - ys[j]) <= 1e-6 * max(1, abs(ys[j]))):
                                i += 1
                            if i >= n_in:
                                res = None
                                break
                            res.append(i)
                            i += 1
                        if res is not None:
                            return res
        return None

    # -- column inference -----------------------------------------------------
    def verify(self, spec, pairs):
        for row, y in pairs:
            if not values_match(self.compute(spec, row), y, self.textual):
                return False
        return True

    def column_candidates(self, k, pairs):
        ys = [y for _, y in pairs]
        same = k in self.in_cols
        others = [c for c in self.in_cols if c != k and c not in self.out_cols] + \
                 [c for c in self.in_cols if c != k and c in self.out_cols]
        ordered = ([k] if same else []) + others
        all_equal = len(pairs) >= 2 and all(vkey(y) == vkey(ys[0]) for y in ys)

        if same:
            for ops in BASE_OPS:
                yield {"kind": "col", "src": k, "ops": ops}
        if all_equal:
            yield {"kind": "const", "value": ys[0]}
        for c in others:
            yield {"kind": "col", "src": c, "ops": []}
        for c in others:
            for ops in BASE_OPS[1:]:
                yield {"kind": "col", "src": c, "ops": ops}
        if not pairs:
            return
        for c in ordered:
            for spec in self.split_specs_for(c):
                yield spec
        y0row, y0 = pairs[0]
        if all(isinstance(y, str) for y in ys):
            for spec in self.affix_specs(ordered, y0, [y0row]):
                yield spec
            for spec in self.concat_specs(ordered):
                yield spec
        for c in ordered:
            spec = self.fit_linear(c, pairs)
            if spec is not None:
                yield spec
        if all(vkey(y) == vkey(ys[0]) for y in ys):
            yield {"kind": "const", "value": ys[0]}

    def fit_linear(self, c, pairs):
        pts = []
        for row, y in pairs:
            x = self.to_num(row.get(c))
            if self.textual:
                yn = self.to_num(y) if isinstance(y, str) else None
            else:
                yn = y if is_number(y) else None
            if x is None or yn is None:
                return None
            pts.append((x, yn))
        if len(pts) < 2:
            return None
        x0, y0 = pts[0]
        best = None
        for x, y in pts[1:]:
            if x != x0 and (best is None or abs(x - x0) > abs(best[0] - x0)):
                best = (x, y)
        if best is None:
            return None
        a = (best[1] - y0) / (best[0] - x0)
        if a == 0:
            return None
        b = y0 - a * x0

        def ok(a_, b_):
            return all(abs(a_ * x + b_ - y) <= 1e-9 * max(1.0, abs(y)) for x, y in pts)

        chosen = None
        for d in range(0, 13):
            ad = round(a, d)
            bd = round(y0 - ad * x0, d)
            if ad != 0 and ok(ad, bd):
                chosen = (ad, bd)
                break
        if chosen is None:
            if not ok(a, b):
                return None
            chosen = (a, b)
        a, b = chosen
        a = int(a) if float(a).is_integer() and abs(a) < 1e15 else float(a)
        b = int(b) if float(b).is_integer() and abs(b) < 1e15 else float(b)
        ys = [y for _, y in pairs]
        if self.textual:
            fmts = ["int", "float", "cint", "cfloat"]
            decs = []
            for y in ys:
                t = y.strip()
                if "." in t and "e" not in t.lower():
                    d = len(t.split(".")[1])
                    if d not in decs:
                        decs.append(d)
            for dd in sorted(decs):
                fmts.append("fixed:%d" % dd)
            for fmt in fmts:
                spec = {"kind": "col", "src": c, "ops": [["linear", a, b, fmt]]}
                if self.verify(spec, pairs):
                    return spec
            return None
        if all(isinstance(y, int) for y in ys):
            fmt = "cint"
        elif all(isinstance(y, float) for y in ys):
            fmt = "float"
        else:
            fmt = "raw"
        spec = {"kind": "col", "src": c, "ops": [["linear", a, b, fmt]]}
        return spec if self.verify(spec, pairs) else None

    def infer_column(self, k, pairs):
        for spec in self.column_candidates(k, pairs):
            if self.verify(spec, pairs):
                return spec
        if k in self.in_cols:
            return {"kind": "col", "src": k, "ops": []}
        if pairs:
            return {"kind": "const", "value": pairs[0][1]}
        return {"kind": "const", "value": None}

    # -- filter inference -----------------------------------------------------
    def signature(self, node):
        ev = self.rt["_eval_filter"]
        sig = 0
        for i, r in enumerate(self.inputs):
            if ev(node, r):
                sig |= 1 << i
        return sig

    def atom_pool(self):
        n = len(self.inputs)
        pool = []
        for ci, c in enumerate(self.in_cols):
            vals = [r.get(c) for r in self.inputs]
            distinct = []
            seen = set()
            for v in vals:
                kk = vkey(v)
                if kk not in seen:
                    seen.add(kk)
                    distinct.append(v)
            high_card = (n >= 2 and len(distinct) == n) or len(distinct) > max(3, n // 2)
            nums = sorted(set(x for x in (self.to_num(v) for v in vals) if x is not None))
            present = [v for v in vals if v is not None and v != ""]
            numeric_col = len(nums) >= 2 and len(
                [v for v in present if self.to_num(v) is not None]) >= 0.5 * len(present)
            eq_cost = 3.0 if (high_card and numeric_col) else (2.5 if high_card else 1.0)
            for v in distinct:
                for oi, op in enumerate(("==", "!=")):
                    pool.append((eq_cost, 0, ci, oi, len(pool),
                                 {"op": "cmp", "col": c, "cmp": op, "value": v, "num": False}))
            if numeric_col:
                for t in nums:
                    for oi, op in enumerate((">=", "<=", ">", "<")):
                        pool.append((1.0, 1, ci, 2 + oi, len(pool),
                                     {"op": "cmp", "col": c, "cmp": op, "value": t, "num": True}))
            else:
                strs = sorted(set(v for v in vals if isinstance(v, str)))
                if 2 <= len(strs) <= 200:
                    for t in strs:
                        for oi, op in enumerate((">=", "<=", ">", "<")):
                            pool.append((3.5, 2, ci, 6 + oi, len(pool),
                                         {"op": "cmp", "col": c, "cmp": op, "value": t,
                                          "num": False}))
        pool.sort(key=lambda a: a[:5])
        out = []
        seen_sig = set()
        full = (1 << n) - 1
        for item in pool:
            atom = item[5]
            sig = self.signature(atom)
            if sig == 0 or sig == full or sig in seen_sig:
                continue
            seen_sig.add(sig)
            out.append((item[0], sig, atom))
        return out

    @staticmethod
    def greedy_cover(items, target):
        """items: list of (cost, cover_mask, payload); cover all `target` bits."""
        chosen = []
        remaining = target
        while remaining:
            best = None
            for idx, (cost, mask, _) in enumerate(items):
                gain = popcount(mask & remaining)
                if gain == 0:
                    continue
                score = gain / cost
                if best is None or score > best[0] + 1e-12:
                    best = (score, idx)
            if best is None:
                return None
            chosen.append(items[best[1]])
            remaining &= ~items[best[1]][1]
        i = 0
        while i < len(chosen) and len(chosen) > 1:
            rest = 0
            for j, ch in enumerate(chosen):
                if j != i:
                    rest |= ch[1]
            if rest & target == target:
                chosen.pop(i)
            else:
                i += 1
        return sum(c[0] for c in chosen), [c[2] for c in chosen]

    @staticmethod
    def mk(op, args):
        if len(args) == 1:
            return args[0]
        return {"op": op, "args": args}

    def infer_filter(self, kept_idx):
        n = len(self.inputs)
        full = (1 << n) - 1
        kept = 0
        for i in kept_idx:
            kept |= 1 << i
        dropped = full & ~kept
        if dropped == 0:
            return {"op": "true"}
        if kept == 0:
            return {"op": "false"}
        pool = self.atom_pool()
        results = []
        # AND of atoms
        items = [(c, dropped & ~s, a) for c, s, a in pool if s & kept == kept]
        r = self.greedy_cover(items, dropped)
        if r:
            results.append((r[0], 0, self.mk("and", r[1])))
        # OR of atoms
        items = [(c, kept & s, a) for c, s, a in pool if s & dropped == 0]
        r = self.greedy_cover(items, kept)
        if r:
            results.append((r[0], 1, self.mk("or", r[1])))
        if not results or min(x[0] for x in results) > 2.0:
            lim = pool[:300]
            # AND of (atom OR atom) clauses
            items = [(c, dropped & ~s, a) for c, s, a in lim if s & kept == kept]
            for i in range(len(lim)):
                ci, si, ai = lim[i]
                if si & kept == kept:
                    continue
                for j in range(i + 1, len(lim)):
                    cj, sj, aj = lim[j]
                    m = si | sj
                    if m & kept == kept and sj & kept != kept and dropped & ~m:
                        items.append((ci + cj + 0.1, dropped & ~m, self.mk("or", [ai, aj])))
            r = self.greedy_cover(items, dropped)
            if r:
                results.append((r[0], 2, self.mk("and", r[1])))
            # OR of (atom AND atom) terms
            items = [(c, kept & s, a) for c, s, a in lim if s & dropped == 0]
            for i in range(len(lim)):
                ci, si, ai = lim[i]
                if si & dropped == 0:
                    continue
                for j in range(i + 1, len(lim)):
                    cj, sj, aj = lim[j]
                    m = si & sj
                    if m & dropped == 0 and m & kept and sj & dropped:
                        items.append((ci + cj + 0.1, kept & m, self.mk("and", [ai, aj])))
            r = self.greedy_cover(items, kept)
            if r:
                results.append((r[0], 3, self.mk("or", r[1])))
        if not results:
            return {"op": "true"}
        results.sort(key=lambda x: (round(x[0], 6), x[1]))
        formula = results[0][2]
        refined = self.refine(formula)
        if self.signature(refined) == self.signature(formula):
            return refined
        return formula

    def refine(self, node):
        """Move numeric thresholds to the 'roundest' equivalent constant."""
        if node["op"] in ("and", "or"):
            return {"op": node["op"], "args": [self.refine(a) for a in node["args"]]}
        if node["op"] != "cmp" or not node["num"] or node["cmp"] in ("==", "!="):
            return node
        c = node["col"]
        nums = sorted(set(x for x in (self.to_num(r.get(c)) for r in self.inputs)
                          if x is not None))
        all_int = all(isinstance(x, int) for x in nums)
        t = node["value"]
        below = [x for x in nums if x < t]
        above = [x for x in nums if x > t]
        prev = below[-1] if below else None
        nxt = above[0] if above else None
        op = node["cmp"]
        if op == ">=":
            lo, hi, side = prev, t, "hi"
        elif op == ">":
            lo, hi, side = t, nxt, "hi"
        elif op == "<=":
            lo, hi, side = t, nxt, "lo"
        else:
            lo, hi, side = prev, t, "lo"
        if lo is None or hi is None:
            return node
        r = roundest(lo, hi, side)
        if all_int and float(r).is_integer():
            r = int(r)
        if op in (">=", ">"):
            new = (">", lo) if r == lo else (">=", r)
        else:
            new = ("<", hi) if r == hi else ("<=", r)
        out = dict(node)
        out["cmp"], out["value"] = new
        return out

    def infer(self):
        align = self.align()
        rows = [self.inputs[i] for i in align]
        columns = []
        for k in self.out_cols:
            pairs = [(rows[j], self.outputs[j].get(k)) for j in range(len(align))]
            columns.append([k, self.infer_column(k, pairs)])
        if not self.outputs:
            filt = {"op": "false"} if self.inputs else {"op": "true"}
        elif len(self.outputs) < len(self.inputs):
            filt = self.infer_filter(align)
        else:
            filt = {"op": "true"}
        return {"format": self.fmt, "filter": filt, "columns": columns}


def roundest(lo, hi, side):
    """Roundest number in [lo, hi]; ties broken toward the `side` end."""
    dlo, dhi = Decimal(repr(lo)), Decimal(repr(hi))
    mag = max(abs(dlo), abs(dhi), Decimal(1))
    top = int(math.floor(math.log10(float(mag)))) + 1
    for p in range(top, -10, -1):
        for mult in (Decimal(1), Decimal(5)):
            if mult == 5 and p == top:
                continue
            step = mult * (Decimal(10) ** (p if mult == 1 else p - 1))
            first = (dlo / step).to_integral_value(rounding="ROUND_CEILING") * step
            last = (dhi / step).to_integral_value(rounding="ROUND_FLOOR") * step
            if first <= last:
                r = float(last if side == "hi" else first)
                if r == float(lo):
                    return lo
                if r == float(hi):
                    return hi
                return r
    return hi if side == "hi" else lo


# ---------------------------------------------------------------------------
# sample reading & driver
# ---------------------------------------------------------------------------
def read_sample(rt, fmt, path):
    rows = list(rt["_read_rows"](path))
    cols = []
    seen = set()
    if fmt in ("csv", "tsv"):
        header = None
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            for line in f:
                if line.strip("\r\n"):
                    header = line
                    break
        if header is not None:
            if fmt == "csv":
                cols = next(csv.reader([header]))
            else:
                cols = header.rstrip("\r\n").split("\t")
            seen = set(cols)
    for r in rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    return rows, cols


def find_sample(sample_dir):
    for ext in FORMATS:
        ip = os.path.join(sample_dir, "input." + ext)
        op = os.path.join(sample_dir, "output." + ext)
        if os.path.isfile(ip) and os.path.isfile(op):
            return ext, ip, op
    raise SystemExit("sample directory must contain input.{ext} and output.{ext} "
                     "with ext in csv/tsv/jsonl/json")


def build_config(sample_dir):
    fmt, ip, op = find_sample(sample_dir)
    rt = load_runtime(fmt)
    inputs, in_cols = read_sample(rt, fmt, ip)
    outputs, out_cols = read_sample(rt, fmt, op)
    if not out_cols:
        out_cols = list(in_cols)
    return Inferrer(fmt, inputs, in_cols, outputs, out_cols).infer()


def config_literal(cfg):
    return json.dumps(json.dumps(cfg, sort_keys=True, ensure_ascii=True))


def write_file(path, content):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("module_name")
    ap.add_argument("--output", required=True)
    ap.add_argument("--sample", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--python", action="store_true")
    g.add_argument("--javascript", action="store_true")
    args = ap.parse_args(argv)

    cfg = build_config(args.sample)
    lit = config_literal(cfg)
    name = args.module_name
    if args.python:
        code = read_template("runtime.py.tmpl").replace("__CONFIG_JSON__", lit)
        write_file(os.path.join(args.output, name, "__init__.py"), code)
    else:
        code = read_template("runtime.js.tmpl").replace("__CONFIG_JSON__", lit)
        write_file(os.path.join(args.output, name, "index.js"), code)
        write_file(os.path.join(args.output, name, "package.json"),
                   json.dumps({"main": "index.js", "name": name, "private": True,
                               "version": "1.0.0"}, indent=2, sort_keys=True) + "\n")
        write_file(os.path.join(args.output, name + ".js"),
                   "\"use strict\";\nmodule.exports = require(%s);\n"
                   % json.dumps("./" + name + "/index.js"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
