#!/usr/bin/env python3
"""Code generator: infers a row-wise transformation from a sample
input/output pair and emits a streaming ``DynamicPreprocessor`` module
(Python package, Node.js module, C++ library or Rust crate) implementing it.

Every target embeds the same inferred JSON configuration and interprets it
with a per-language runtime (``templates/runtime.*.tmpl``) that mirrors the
Python runtime's semantics exactly."""

import argparse
import csv
import json
import math
import os
import re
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
# stateful (cross-row) column inference
# ---------------------------------------------------------------------------
MAX_W = 64
AFFIX_RE = re.compile(r"^(.*?)(-?\d+)(\D*)$")


class StateMixin(object):
    def numeric_target(self, ys):
        """Numeric view of output values: (values, affix) or None."""
        vals = []
        ok = True
        for y in ys:
            if y is None or (self.textual and y == ""):
                vals.append(None)
                continue
            if self.textual:
                v = self.to_num(y) if isinstance(y, str) else None
            else:
                v = y if is_number(y) else None
            if v is None:
                ok = False
                break
            vals.append(v)
        if ok:
            return vals, None
        if not all(isinstance(y, str) and y for y in ys):
            return None
        ms = [AFFIX_RE.match(y) for y in ys]
        if not all(ms):
            return None
        p, sfx = ms[0].group(1), ms[0].group(3)
        if not (p or sfx) or any(m.group(1) != p or m.group(3) != sfx for m in ms):
            return None
        return [int(m.group(2)) for m in ms], [p, sfx]

    @staticmethod
    def fit_ab(xs, ys):
        pts = []
        for x, y in zip(xs, ys):
            if x is None or y is None:
                if (x is None) != (y is None):
                    return None
                continue
            pts.append((x, y))
        if not pts:
            return None

        def ok(a_, b_):
            return all(abs(a_ * x + b_ - y) <= 1e-9 * max(1.0, abs(y)) for x, y in pts)

        if ok(1, 0):
            return 1, 0
        x0, y0 = pts[0]
        best = None
        for x, y in pts[1:]:
            if x != x0 and (best is None or abs(x - x0) > abs(best[0] - x0)):
                best = (x, y)
        if best is None:
            b = y0 - x0
            b = int(b) if float(b).is_integer() else b
            return (1, b) if ok(1, b) else None
        a = (best[1] - y0) / (best[0] - x0)
        if a == 0:
            return None
        chosen = None
        for d in range(0, 13):
            ad = round(a, d)
            bd = round(y0 - ad * x0, d)
            if ad != 0 and ok(ad, bd):
                chosen = (ad, bd)
                break
        if chosen is None:
            b = y0 - a * x0
            if not ok(a, b):
                return None
            chosen = (a, b)
        a, b = chosen
        a = int(a) if float(a).is_integer() and abs(a) < 1e15 else float(a)
        b = int(b) if float(b).is_integer() and abs(b) < 1e15 else float(b)
        return a, b

    # -- simulation through the runtime (exact generated semantics) ---------
    def simulate(self, spec, rows):
        agg = self.rt["_Agg"](spec["agg"])
        fin = self.rt["_finish_state"]
        return [fin(spec, agg.step(r)) for r in rows]

    def check(self, spec, rows, pos, ys):
        vals = self.simulate(spec, rows)
        for p, y in zip(pos, ys):
            if not values_match(vals[p], y, self.textual):
                return False
        return True

    def num_formats(self, ys):
        if self.textual:
            fmts = ["auto", "int", "float", "cint", "cfloat"]
            decs = []
            for y in ys:
                t = y.strip() if isinstance(y, str) else ""
                if "." in t and "e" not in t.lower():
                    d = len(t.split(".")[1])
                    if d not in decs:
                        decs.append(d)
            for dd in sorted(decs):
                fmts.append("fixed:%d" % dd)
            return fmts
        nn = [y for y in ys if y is not None]
        if nn and all(isinstance(y, float) for y in nn):
            return ["float", "auto", "cfloat"]
        return ["auto", "cint", "raw"]

    def state_pool(self):
        """Atom pool for state rules; thresholds on monotonic (id/time-like)
        columns are penalised since they rarely generalise."""
        if not hasattr(self, "_spool"):
            mono = set()
            for c in self.in_cols:
                xs = [self.to_num(r.get(c)) for r in self.inputs]
                if len(xs) >= 3 and all(x is not None for x in xs) and (
                        all(a < b for a, b in zip(xs, xs[1:])) or
                        all(a > b for a, b in zip(xs, xs[1:]))):
                    mono.add(c)
            out = []
            for c, sig, atom in self.get_pool():
                if atom.get("num") and atom["col"] in mono:
                    c += 1.5
                out.append((c, sig, atom))
            out.sort(key=lambda t: t[0])
            self._spool = out
        return self._spool

    # -- vector helpers ------------------------------------------------------
    def stages(self):
        align = self.align_idx
        if len(align) == len(self.inputs):
            return [("pre", self.inputs, list(range(len(align))))]
        post = [self.inputs[i] for i in align]
        return [("pre", self.inputs, list(align)),
                ("post", post, list(range(len(align))))]

    def numeric_cols(self):
        res = []
        for c in self.in_cols:
            vals = [r.get(c) for r in self.inputs]
            present = [v for v in vals if v is not None and v != ""]
            nums = [v for v in present if self.to_num(v) is not None]
            if nums and len(nums) >= 0.5 * len(present):
                res.append(c)
        return res

    @staticmethod
    def window_vec(vals, w, mean):
        ps = [0]
        pc = [0]
        for v in vals:
            ps.append(ps[-1] + (v if v is not None else 0))
            pc.append(pc[-1] + (1 if v is not None else 0))
        out = []
        for i in range(len(vals)):
            lo = 0 if w <= 0 else max(0, i - w + 1)
            s = ps[i + 1] - ps[lo]
            n = pc[i + 1] - pc[lo]
            out.append((s / n if n else None) if mean else s)
        return out

    @staticmethod
    def count_vec(bits, w):
        out = []
        pre = [0]
        for b in bits:
            pre.append(pre[-1] + (1 if b else 0))
        for i in range(len(bits)):
            lo = 0 if w <= 0 else max(0, i - w + 1)
            out.append(pre[i + 1] - pre[lo])
        return out

    def event_bits(self, ev, rows):
        a = self.rt["_Agg"]({"type": "count", "event": ev, "w": 1})
        return [a.step(r) for r in rows]

    def windows(self, hint, n):
        ws = []
        if hint:
            ws.append(hint)
        ws.append(0)
        for w in range(1, min(MAX_W, n - 1) + 1):
            if w not in ws:
                ws.append(w)
        return ws

    # -- candidate stream ----------------------------------------------------
    def numeric_candidates(self, stage, rows, hint):
        """Yield (cost, agg, raw vector); lower cost = simpler explanation."""
        n = len(rows)
        ncols = self.numeric_cols()
        xs = {c: [self.to_num(r.get(c)) for r in rows] for c in ncols}
        ws = self.windows(hint, n)

        def wcost(w):
            return 0.0 if (w == 0 or w == hint) else 0.5

        yield 1.0, {"type": "count", "event": {"ev": "all"}, "w": 0}, list(range(1, n + 1))
        for t in ("sum", "mean"):
            for c in ncols:
                for w in ws:
                    yield (1.0 + wcost(w), {"type": t, "src": c, "w": w},
                           self.window_vec(xs[c], w, t == "mean"))
        for w in ws:
            if w:
                yield (2.0, {"type": "count", "event": {"ev": "all"}, "w": w},
                       self.count_vec([True] * n, w))
        pool = self.state_pool()
        ev = self.rt["_eval_filter"]
        preds = []
        for acost, _, atom in pool[:300]:
            pc = acost + (0.5 if atom.get("cmp") == "!=" else 0.0)
            preds.append((pc, atom, [ev(atom, r) for r in rows]))
        for e, bits, ec in self.events(rows, preds):
            yield ec, {"type": "count", "event": e, "w": 0}, self.count_vec(bits, 0)
        for pc, atom, bits in preds:
            pre = [0]
            for b in bits:
                pre.append(pre[-1] + (1 if b else 0))
            for w in ws:
                if w <= 0:
                    vec = pre[1:]
                else:
                    vec = [pre[i + 1] - pre[i + 1 - w if i + 1 > w else 0] for i in range(n)]
                yield (1.0 + pc + wcost(w),
                       {"type": "count", "event": {"ev": "pred", "p": atom}, "w": w}, vec)

    def events(self, rows, preds):
        res = []
        for c in list(self.in_cols) + [None]:
            e = {"ev": "change", "col": c}
            res.append((e, self.event_bits(e, rows), 1.5 if c is not None else 1.8))
        for kind in ("flip", "rise", "fall"):
            for pc, atom, bits in preds:
                hits = [False] + [
                    (bits[i] != bits[i - 1]) if kind == "flip" else
                    (bits[i] and not bits[i - 1]) if kind == "rise" else
                    (bits[i - 1] and not bits[i]) for i in range(1, len(bits))]
                res.append(({"ev": kind, "p": atom}, hits, 1.5 + pc))
        return res

    def refine_agg(self, agg):
        ev = agg.get("event")
        if ev and "p" in ev:
            ev = dict(ev)
            ev["p"] = self.refine(ev["p"])
            out = dict(agg)
            out["event"] = ev
            return out
        if agg.get("type") == "mode":
            out = dict(agg)
            out["rules"] = [[self.refine(p), l] for p, l in agg["rules"]]
            return out
        return agg

    def finalize_spec(self, spec, rows, pos, ys):
        """Prefer a refined (rounder thresholds) variant if equivalent."""
        alt = dict(spec)
        alt["agg"] = self.refine_agg(spec["agg"])
        if alt != spec and self.check(alt, rows, pos, ys) and \
                self.simulate(alt, self.inputs) == self.simulate(spec, self.inputs):
            return alt
        return spec

    def infer_state(self, k, ys):
        hint = None
        for m in re.findall(r"\d+", str(k)):
            if 1 <= int(m) <= MAX_W:
                hint = int(m)
                break
        stages = self.stages()
        nt = self.numeric_target(ys)
        if nt is not None:
            nums, affix = nt
            if any(v is not None for v in nums):
                gens = [(st, rows, pos, self.numeric_candidates(st, rows, hint))
                        for st, rows, pos in stages]
                fmts = ["cint"] if affix else self.num_formats(ys)
                active = list(gens)
                best = None
                while active:
                    nxt = []
                    for st, rows, pos, g in active:
                        item = next(g, None)
                        if item is None:
                            continue
                        nxt.append((st, rows, pos, g))
                        cost, agg, vec = item
                        if st == "post":
                            cost += 0.01
                        if best is not None and cost >= best[0]:
                            continue
                        ab = self.fit_ab([vec[p] for p in pos], nums)
                        if ab is None:
                            continue
                        if ab == (1, 0):
                            rank = cost
                        elif ab[0] == 1:
                            rank = cost + 0.5
                        elif isinstance(ab[0], int) and isinstance(ab[1], int):
                            rank = cost + 1.0
                        else:
                            rank = cost + 1.5
                        if best is not None and rank >= best[0] - 1e-9:
                            continue
                        for fmt in fmts:
                            spec = {"kind": "state", "stage": st, "agg": agg,
                                    "a": ab[0], "b": ab[1], "fmt": fmt}
                            if affix:
                                spec["affix"] = affix
                            if self.check(spec, rows, pos, ys):
                                best = (rank, spec, rows, pos)
                                break
                    active = nxt
                if best is not None:
                    return self.finalize_spec(best[1], best[2], best[3], ys)
        labels = []
        seen = set()
        for y in ys:
            kk = vkey(y)
            if kk not in seen:
                seen.add(kk)
                labels.append(y)
        if not (2 <= len(labels) <= 16):
            return None
        found = []
        for st, rows, pos in stages:
            if st == "pre" and len(stages) > 1:
                continue
            for strict in (True, False):
                r = self.infer_mode(rows, ys, labels, strict)
                if r is None:
                    continue
                spec, cost = r
                spec["stage"] = st
                if self.check(spec, rows, pos, ys):
                    found.append((cost, len(found), spec, rows, pos))
                    break
        if len(labels) == 2:
            for st, rows, pos in stages:
                r = self.infer_toggle(rows, pos, ys, labels, st)
                if r is not None:
                    found.append((r[1] + (0.01 if st == "post" else 0), len(found),
                                  r[0], rows, pos))
        if not found:
            return None
        found.sort(key=lambda t: (t[0], t[1]))
        _, _, spec, rows, pos = found[0]
        return self.finalize_spec(spec, rows, pos, ys)

    def infer_toggle(self, rows, pos, ys, labels, st):
        ev = self.rt["_eval_filter"]
        preds = [(c, atom, [ev(atom, r) for r in rows]) for c, _, atom in self.state_pool()[:300]]
        cands = [(ec, e, self.count_vec(b, 0)) for e, b, ec in self.events(rows, preds)]
        cands += [(1.0 + c, {"ev": "pred", "p": a}, self.count_vec(b, 0)) for c, a, b in preds]
        cands.sort(key=lambda t: t[0])
        for ecost, e, cnt in cands:
            mp = {}
            ok = True
            for p, y in zip(pos, ys):
                par = cnt[p] % 2
                if par in mp:
                    if vkey(mp[par]) != vkey(y):
                        ok = False
                        break
                else:
                    mp[par] = y
            if not ok or len(mp) != 2 or vkey(mp[0]) == vkey(mp[1]):
                continue
            spec = {"kind": "state", "stage": st,
                    "agg": {"type": "toggle", "event": e, "w": 0, "labels": [mp[0], mp[1]]}}
            if self.check(spec, rows, pos, ys):
                return spec, 1.0 + ecost
        return None

    def infer_mode(self, rows, ys, labels, strict):
        n = len(rows)
        if n != len(ys) or n < 2:
            return None
        ev = self.rt["_eval_filter"]
        pool = self.state_pool()
        sigs = []
        for cost, _, atom in pool:
            sig = 0
            for i, r in enumerate(rows):
                if ev(atom, r):
                    sig |= 1 << i
            sigs.append((cost, sig, atom))
        keys = [vkey(y) for y in ys]
        need = []
        for lab in labels:
            lk = vkey(lab)
            pos_m = 0
            neg_m = 0
            for i in range(n):
                if keys[i] == lk:
                    if i > 0 and keys[i - 1] != lk:
                        pos_m |= 1 << i
                else:
                    neg_m |= 1 << i
            if pos_m:
                need.append([lab, pos_m, neg_m])
        rules = []
        total = 0.0
        covered = 0
        # first-match rule list, built greedily: a later rule only has to be
        # false on rows that no earlier rule already decides.
        while need:
            best = None
            for li, (lab, pos_m, neg_m) in enumerate(need):
                neg = neg_m & ~covered
                items = [(c, s & pos_m, a) for c, s, a in sigs
                         if s & neg == 0 and s & pos_m]
                cand = None
                for c, s, a in items:
                    if s == pos_m and (cand is None or c < cand[0]):
                        cand = (c, a, s)
                if cand is None and not strict:
                    r = self.greedy_cover(items, pos_m)
                    if r is not None:
                        sig = 0
                        for c, s, a in sigs:
                            if any(a is x for x in r[1]):
                                sig |= s
                        cand = (r[0] + 0.1, self.mk("or", r[1]), sig)
                if cand is not None and (best is None or cand[0] < best[0] - 1e-9):
                    best = (cand[0], li, cand[1], cand[2])
            if best is None:
                return None
            cost, li, pred, sig = best
            lab, pos_m, neg_m = need.pop(li)
            rules.append([pred, lab])
            total += cost + 0.5
            covered |= sig
        spec = {"kind": "state", "agg": {"type": "mode", "init": ys[0], "rules": rules}}
        return spec, total


# ---------------------------------------------------------------------------
# inference
# ---------------------------------------------------------------------------
class Inferrer(StateMixin):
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
            return {"op": "true"}, []
        if kept == 0:
            return {"op": "false"}, []
        pool = self.get_pool()
        cache = {}

        def core(target):
            if target not in cache:
                cache[target] = self.filter_core(pool, kept, target)
            return cache[target]

        base = core(dropped)
        best = (base[0] if base else 1e9, base[1] if base else {"op": "true"}, [])
        for nc, sig, node in self.nb_atoms(pool):
            if sig & kept != kept:
                continue
            rest = dropped & sig
            if rest == 0:
                r = (0.0, {"op": "true"})
            else:
                r = core(rest)
                if r is None:
                    continue
            total = nc + r[0]
            if total < best[0] - 1e-9:
                prefer = {}
                if "p" in node:
                    ref = self.refine(node["p"])
                    if self.signature(ref) == self.signature(node["p"]):
                        node = dict(node)
                        node["p"] = ref
                    for leaf in self.leaves(node["p"]):
                        if leaf.get("num"):
                            prefer.setdefault(leaf["col"], []).append(
                                (leaf["value"], leaf["cmp"]))
                best = (total, self.widen(r[1], kept, rest, prefer), [node])
        nbs = []
        for node in best[2]:
            if "p" in node:
                ref = self.refine(node["p"])
                if self.signature(ref) == self.signature(node["p"]):
                    node = dict(node)
                    node["p"] = ref
            nbs.append(node)
        return best[1], nbs

    def get_pool(self):
        if not hasattr(self, "_pool"):
            self._pool = self.atom_pool()
        return self._pool

    def nb_atoms(self, pool):
        rows = self.inputs
        n = len(rows)
        same = self.rt["_cell_same"]
        out = []
        for ci, c in enumerate(list(self.in_cols) + [None]):
            eqp = [False] + [same(c, rows[i], rows[i - 1]) for i in range(1, n)]
            eqn = [same(c, rows[i], rows[i + 1]) for i in range(n - 1)] + [False]
            base = 1.0 + 0.01 * ci + (0.1 if c is None else 0.0)
            for kind, vec, edge_i in (("same_prev", eqp, 0), ("same_next", eqn, n - 1)):
                for neg in (True, False):
                    for edge in (True, False):
                        sig = 0
                        for i in range(n):
                            if i == edge_i:
                                k = edge
                            else:
                                k = (not vec[i]) if neg else vec[i]
                            if k:
                                sig |= 1 << i
                        cost = base + (0 if neg else 0.2) + (0 if edge == neg else 0.3)
                        out.append((cost, sig, {"nb": kind, "col": c, "neg": neg,
                                                "edge": edge}))
        ev = self.rt["_eval_filter"]
        for acost, asig, atom in pool[:400]:
            pv = [bool(asig >> i & 1) for i in range(n)]
            for kind in ("next", "prev"):
                for neg in (True, False):
                    for edge in (True, False):
                        sig = 0
                        for i in range(n):
                            j = i + 1 if kind == "next" else i - 1
                            if j < 0 or j >= n:
                                k = edge
                            else:
                                k = (not pv[j]) if neg else pv[j]
                            if k:
                                sig |= 1 << i
                        cost = 1.5 + acost + (0 if neg else 0.2) + (0 if edge else 0.3)
                        out.append((cost, sig, {"nb": kind, "p": atom, "neg": neg,
                                                "edge": edge}))
        out.sort(key=lambda t: t[0])
        return out

    def filter_core(self, pool, kept, dropped):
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
            return None
        results.sort(key=lambda x: (round(x[0], 6), x[1]))
        formula = results[0][2]
        refined = self.refine(formula)
        if self.signature(refined) == self.signature(formula):
            return results[0][0], refined
        return results[0][0], formula

    @staticmethod
    def leaves(node):
        if node.get("op") in ("and", "or"):
            out = []
            for a in node["args"]:
                out.extend(Inferrer.leaves(a))
            return out
        return [node] if node.get("op") == "cmp" else []

    def widen(self, formula, kept, target, prefer=None):
        """Move numeric thresholds to the roundest value that still keeps all
        `kept` rows and drops all `target` rows (other rows: don't care)."""
        paths = []

        def walk(node, path):
            if node["op"] in ("and", "or"):
                for i, a in enumerate(node["args"]):
                    walk(a, path + [i])
            elif node["op"] == "cmp" and node.get("num") and node["cmp"] not in ("==", "!="):
                paths.append(path)

        def put(node, path, new):
            if not path:
                return new
            out = dict(node)
            args = list(node["args"])
            args[path[0]] = put(args[path[0]], path[1:], new)
            out["args"] = args
            return out

        def get(node, path):
            for i in path:
                node = node["args"][i]
            return node

        walk(formula, [])
        for path in paths:
            atom = get(formula, path)
            c = atom["col"]
            nums = sorted(set(x for x in (self.to_num(r.get(c)) for r in self.inputs)
                              if x is not None))
            ge = atom["cmp"] in (">=", ">")

            def mk_split(k):
                # >= family: true for x >= nums[k]; <= family: true for x < nums[k]
                a = dict(atom)
                if k >= len(nums):
                    a["cmp"], a["value"] = (">", nums[-1]) if ge else ("<=", nums[-1])
                else:
                    a["cmp"], a["value"] = (">=", nums[k]) if ge else ("<", nums[k])
                return a

            def valid(a):
                sig = self.signature(put(formula, path, a))
                return sig & kept == kept and sig & target == 0

            t = atom["value"]
            if ge:
                k0 = next((i for i, x in enumerate(nums) if (x >= t if atom["cmp"] == ">=" else x > t)), len(nums))
            else:
                k0 = next((i for i, x in enumerate(nums) if (x > t if atom["cmp"] == "<=" else x >= t)), len(nums))
            kl = k0
            while kl - 1 >= 1 and valid(mk_split(kl - 1)):
                kl -= 1
            kh = k0
            while kh + 1 <= len(nums) - 1 and valid(mk_split(kh + 1)):
                kh += 1
            if kl < 1 or kh > len(nums) - 1 or (kl == k0 and kh == k0):
                continue
            lo, hi = nums[kl - 1], nums[kh]
            r = roundest(lo, hi, "hi" if ge else "lo")
            if all(isinstance(x, int) for x in nums) and float(r).is_integer():
                r = int(r)
            a = dict(atom)
            if ge:
                a["cmp"], a["value"] = (">", lo) if r == lo else (">=", r)
            else:
                a["cmp"], a["value"] = ("<", hi) if r == hi else ("<=", r)
            comp = {">=": "<", ">": "<=", "<=": ">", "<": ">="}
            for pv, pc in (prefer or {}).get(c, []):
                op = comp[pc]
                if (op in (">=", ">")) == ge and lo <= pv <= hi:
                    b = dict(atom)
                    b["cmp"], b["value"] = op, pv
                    if valid(b):
                        a = b
                        break
            if valid(a):
                formula = put(formula, path, a)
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
        self.align_idx = align
        columns = []
        for k in self.out_cols:
            pairs = [(rows[j], self.outputs[j].get(k)) for j in range(len(align))]
            spec = None
            for cand in self.column_candidates(k, pairs):
                if self.verify(cand, pairs):
                    spec = cand
                    break
            if spec is None and pairs:
                spec = self.infer_state(k, [y for _, y in pairs])
            if spec is None:
                spec = self.infer_column(k, pairs)
            columns.append([k, spec])
        nb = []
        if not self.outputs:
            filt = {"op": "false"} if self.inputs else {"op": "true"}
        elif len(self.outputs) < len(self.inputs):
            filt, nb = self.infer_filter(align)
        else:
            filt = {"op": "true"}
        cfg = {"format": self.fmt, "filter": filt, "columns": columns}
        if nb:
            cfg["neighbor"] = nb
        return cfg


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


def config_json(cfg):
    return json.dumps(cfg, sort_keys=True, ensure_ascii=True)


def cpp_string_literal(text):
    """C++ raw string literal holding `text` (delimiter chosen to be safe)."""
    delim = "DYNCFG"
    while (")" + delim + '"') in text:
        delim += "X"
    # split into pieces to stay well below compiler string-literal limits
    pieces = [text[i:i + 8000] for i in range(0, len(text), 8000)] or [""]
    return "\n    ".join('R"%s(%s)%s"' % (delim, p, delim) for p in pieces)


def rust_string_literal(text):
    longest = 0
    for m in re.finditer(r"#+", text):
        longest = max(longest, len(m.group(0)))
    hashes = "#" * (longest + 1)
    return 'r%s"%s"%s' % (hashes, text, hashes)


def write_cpp(out_dir, name, cfg):
    d = os.path.join(out_dir, name)
    header = read_template("runtime.h.tmpl").replace("__MODULE__", name)
    src = read_template("runtime.cpp.tmpl").replace("__MODULE__", name).replace(
        "__CONFIG_RAW__", cpp_string_literal(config_json(cfg)))
    write_file(os.path.join(d, "dynamic_preprocessor.h"), header)
    write_file(os.path.join(d, "dynamic_preprocessor.cpp"), src)


def write_rust(out_dir, name, cfg):
    d = os.path.join(out_dir, name)
    cargo = ("[package]\n"
             "name = %s\n"
             "version = \"0.1.0\"\n"
             "edition = \"2018\"\n"
             "\n"
             "[lib]\n"
             "name = %s\n"
             "path = \"src/lib.rs\"\n"
             "\n"
             "[dependencies]\n") % (json.dumps(name), json.dumps(name))
    src = read_template("runtime.rs.tmpl").replace(
        "__CONFIG_RAW__", rust_string_literal(config_json(cfg)))
    write_file(os.path.join(d, "Cargo.toml"), cargo)
    write_file(os.path.join(d, "src", "lib.rs"), src)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("module_name")
    ap.add_argument("--output", required=True)
    ap.add_argument("--sample", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--python", action="store_true")
    g.add_argument("--javascript", action="store_true")
    g.add_argument("--cpp", action="store_true")
    g.add_argument("--rust", action="store_true")
    args = ap.parse_args(argv)

    cfg = build_config(args.sample)
    lit = config_literal(cfg)
    name = args.module_name
    if args.cpp:
        write_cpp(args.output, name, cfg)
    elif args.rust:
        write_rust(args.output, name, cfg)
    elif args.python:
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
