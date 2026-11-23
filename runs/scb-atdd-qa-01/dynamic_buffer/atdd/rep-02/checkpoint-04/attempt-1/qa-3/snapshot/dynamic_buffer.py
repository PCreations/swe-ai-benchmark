#!/usr/bin/env python3
"""Code generator: infers a row-wise transformation from a sample input/output
pair and emits a streaming ``DynamicPreprocessor`` module (Python, JavaScript,
C++ or Rust)."""
import argparse
import csv
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.path.join(HERE, "templates")
EXTS = ("csv", "tsv", "jsonl", "json")
NUM_RE = re.compile(r"^\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\s*$")
INT_RE = re.compile(r"^\s*[+-]?\d+\s*$")
STR_OPS = [[], ["strip"], ["lower"], ["upper"], ["strip", "lower"], ["strip", "upper"]]
SPLIT_SEPS = [" ", ",", ";", "|", "-", "_", "/", ":", "@", ".", "\t"]
CORE_PATH = os.path.join(TEMPLATES, "stateful_core.py")
MAX_WINDOW = 64
MAX_LABELS = 16


def _load_core():
    with open(CORE_PATH, encoding="utf-8") as f:
        code = f.read()
    ns = {"re": re, "json": json}
    exec(compile(code, CORE_PATH, "exec"), ns)
    return code, ns


CORE_SRC, SC = _load_core()


# --------------------------------------------------------------------------- io

def read_rows(path, ext):
    """Return (columns, rows) for a sample file."""
    if ext in ("csv", "tsv"):
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f, delimiter="," if ext == "csv" else "\t")
            header = None
            rows = []
            for rec in reader:
                if not rec:
                    continue
                if header is None:
                    header = rec
                    continue
                row = {}
                for i, h in enumerate(header):
                    row[h] = rec[i] if i < len(rec) else ""
                rows.append(row)
            return list(header or []), rows
    with open(path, encoding="utf-8-sig") as f:
        if ext == "jsonl":
            rows = [json.loads(l) for l in f if l.strip()]
        else:
            text = f.read().strip()
            rows = json.loads(text) if text else []
    cols = []
    seen = set()
    for r in rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    return cols, rows


# --------------------------------------------------------------- value helpers

def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return float(v)
    if isinstance(v, str) and NUM_RE.match(v):
        return float(v)
    return None


def to_s(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    return v


def strict_eq(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if a is None or b is None:
        return a is None and b is None
    if is_num(a) and is_num(b):
        return a == b
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    return False


def apply_ops(v, ops):
    for op in ops:
        if op == "str":
            v = to_s(v)
        elif isinstance(v, str):
            if op == "strip":
                v = v.strip()
            elif op == "lower":
                v = v.lower()
            elif op == "upper":
                v = v.upper()
    return v


def vkey(v):
    if isinstance(v, bool):
        return ("b", v)
    if v is None:
        return ("z",)
    if is_num(v):
        return ("n", float(v))
    return ("s", v)


def sort_key(v):
    if v is None:
        return (0, 0, "")
    if isinstance(v, bool):
        return (1, int(v), "")
    if is_num(v):
        return (2, float(v), "")
    return (3, 0, str(v))


def clean_float(x):
    return float("%.12g" % x)


# ------------------------------------------------------------ column transforms

class Ctx:
    def __init__(self, fmt, in_cols, out_cols, pairs):
        self.fmt = fmt
        self.textual = fmt in ("csv", "tsv")
        self.in_cols = in_cols
        self.out_cols = out_cols
        self.pairs = pairs  # list of (in_row, out_row)


def eval_spec(spec, row, textual):
    """Evaluate a column spec on an input row (generator-side mirror of runtime)."""
    k = spec["kind"]
    if k == "const":
        return spec["value"]
    if k == "missing":
        return None
    if k == "copy":
        return apply_ops(row.get(spec["src"]), spec["ops"])
    if k == "affix":
        v = row.get(spec["src"])
        if v is None:
            return None
        return spec["prefix"] + apply_ops(to_s(v), spec["ops"]) + spec["suffix"]
    if k == "split":
        v = row.get(spec["src"])
        if v is None:
            return None
        parts = apply_ops(to_s(v), spec["ops"]).split(spec["sep"])
        i = spec["index"]
        if -len(parts) <= i < len(parts):
            return parts[i]
        return None
    if k == "concat":
        a, b = row.get(spec["srcs"][0]), row.get(spec["srcs"][1])
        return to_s(a) + spec["sep"] + to_s(b)
    if k == "linear":
        x = to_num(row.get(spec["src"]))
        if x is None:
            return None
        y = clean_float(spec["a"] * x + spec["b"])
        if spec["int_out"] and y.is_integer() and abs(y) < 1e15:
            y = int(y)
        if textual:
            return to_s(y)
        return y
    raise ValueError(k)


def fits(spec, ctx, o):
    for ir, orow in ctx.pairs:
        got = eval_spec(spec, ir, ctx.textual)
        exp = orow.get(o)
        if spec["kind"] == "linear":
            gx, ex = to_num(got), to_num(exp)
            if gx is None or ex is None or isinstance(exp, bool):
                return False
            if abs(gx - ex) > 1e-6 * max(1.0, abs(ex)):
                return False
        elif not strict_eq(got, exp):
            return False
    return True


def name_rank(src, o):
    s, t = src.lower(), o.lower()
    if s == t:
        return 0
    if s in t or t in s:
        return 1
    return 2


def linear_spec(src, o, ctx):
    pts = []
    for ir, orow in ctx.pairs:
        xv, yv = ir.get(src), orow.get(o)
        if isinstance(xv, bool) or isinstance(yv, bool):
            return None
        if not ctx.textual and not (is_num(xv) and is_num(yv)):
            return None
        x, y = to_num(xv), to_num(yv)
        if x is None or y is None:
            return None
        pts.append((x, y))
    if not pts:
        return None
    x1, y1 = pts[0]
    x2 = y2 = None
    for x, y in pts[1:]:
        if x != x1:
            x2, y2 = x, y
            break
    if x2 is None:
        a, b = 1.0, y1 - x1
    else:
        a = (y2 - y1) / (x2 - x1)
        b = y1 - a * x1
    a, b = clean_float(a), clean_float(b)
    if a == 0:
        return None
    if ctx.textual:
        int_out = all(INT_RE.match(orow.get(o) or "") for _, orow in ctx.pairs)
    else:
        int_out = all(isinstance(orow.get(o), int) for _, orow in ctx.pairs)
    return {"kind": "linear", "src": src, "a": a, "b": b, "int_out": int_out}


def affix_specs(src, o, ctx):
    if not ctx.pairs:
        return []
    out = []
    for ops in STR_OPS:
        for ir, orow in ctx.pairs:
            v, ov = ir.get(src), orow.get(o)
            if v is None or not isinstance(ov, str):
                break
            s = apply_ops(to_s(v), ops)
            if not s:
                continue
            for idx in (ov.find(s), ov.rfind(s)):
                if idx < 0:
                    continue
                p, sf = ov[:idx], ov[idx + len(s):]
                if p or sf:
                    out.append({"kind": "affix", "src": src, "ops": ops, "prefix": p, "suffix": sf})
            break
    return out


def split_specs(src, o, ctx):
    if not ctx.pairs:
        return []
    ir, orow = ctx.pairs[0]
    v, ov = ir.get(src), orow.get(o)
    if v is None or not isinstance(ov, str):
        return []
    out = []
    for ops in STR_OPS[:2]:
        s = apply_ops(to_s(v), ops)
        for sep in SPLIT_SEPS:
            parts = s.split(sep)
            if len(parts) < 2:
                continue
            for i in list(range(len(parts))) + [-1]:
                if parts[i] == ov:
                    out.append({"kind": "split", "src": src, "ops": ops, "sep": sep, "index": i})
    return out


def concat_specs(o, ctx):
    if not ctx.pairs:
        return []
    ir, orow = ctx.pairs[0]
    ov = orow.get(o)
    if not isinstance(ov, str):
        return []
    out = []
    for c1 in ctx.in_cols:
        for c2 in ctx.in_cols:
            if c1 == c2:
                continue
            s1, s2 = to_s(ir.get(c1)), to_s(ir.get(c2))
            if not s1 or not s2:
                continue
            if len(ov) >= len(s1) + len(s2) and ov.startswith(s1) and ov.endswith(s2):
                out.append({"kind": "concat", "srcs": [c1, c2], "sep": ov[len(s1):len(ov) - len(s2)]})
    return out


def infer_column(o, ctx):
    in_cols = ctx.in_cols
    ordered = sorted(in_cols, key=lambda c: (name_rank(c, o), in_cols.index(c)))
    same = [c for c in in_cols if c == o]
    vals = [orow.get(o) for _, orow in ctx.pairs]

    def try_src(srcs, include_param):
        for c in srcs:
            for ops in STR_OPS + ([["str"]] if not ctx.textual else []):
                spec = {"kind": "copy", "src": c, "ops": ops}
                if fits(spec, ctx, o):
                    return spec
        if include_param:
            for c in srcs:
                spec = linear_spec(c, o, ctx)
                if spec and fits(spec, ctx, o):
                    return spec
            for c in srcs:
                for spec in affix_specs(c, o, ctx) + split_specs(c, o, ctx):
                    if fits(spec, ctx, o):
                        return spec
        return None

    if same:
        spec = try_src(same, False)
        if spec:
            return spec
    if len(vals) >= 2 and all(strict_eq(v, vals[0]) for v in vals) and not same:
        return {"kind": "const", "value": vals[0]}
    if same:
        spec = try_src(same, True)
        if spec:
            return spec
    spec = try_src(ordered, False)
    if spec:
        return spec
    spec = try_src(ordered, True)
    if spec:
        return spec
    for spec in concat_specs(o, ctx):
        if fits(spec, ctx, o):
            return spec
    if vals and all(strict_eq(v, vals[0]) for v in vals):
        return {"kind": "const", "value": vals[0]}
    if same:
        return {"kind": "copy", "src": o, "ops": []}
    return {"kind": "missing"}


# ------------------------------------------------------------------- alignment

def row_tokens(row):
    toks = set()
    for v in row.values():
        for ops in STR_OPS:
            toks.add(vkey(apply_ops(v, ops)))
    return toks


def align(in_rows, out_rows, score):
    """Order-preserving assignment of every output row to an input row
    maximising total score. Returns list of input indices (len == len(out))."""
    n, m = len(in_rows), len(out_rows)
    if m == 0:
        return []
    if m > n:
        return None
    if n * m > 3_000_000:
        res, p = [], 0
        for j in range(m):
            best, bi = -1, None
            hi = min(n - (m - j) + 1, p + 2000)
            for i in range(p, hi):
                s = score(i, j)
                if s > best:
                    best, bi = s, i
            res.append(bi)
            p = bi + 1
        return res
    NEG = float("-inf")
    # dp[j][i]: best score matching first j outputs within first i inputs
    prev = [0.0] * (n + 1)
    choice = []
    for j in range(1, m + 1):
        cur = [NEG] * (n + 1)
        ch = bytearray(n + 1)
        for i in range(j, n + 1):
            skip = cur[i - 1]
            take = prev[i - 1]
            if take != NEG:
                take = take + score(i - 1, j - 1)
            if take >= skip and take != NEG:
                cur[i] = take
                ch[i] = 1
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


# --------------------------------------------------------------------- filters

def column_atoms(c, in_rows):
    vals = [r.get(c) for r in in_rows]
    n = len(vals)
    distinct = []
    seen = set()
    for v in sorted(vals, key=sort_key):
        k = vkey(v)
        if k not in seen:
            seen.add(k)
            distinct.append(v)
    is_bool = all(isinstance(v, bool) or v is None for v in distinct) or all(
        isinstance(v, str) and v.strip().lower() in ("true", "false") for v in distinct)
    low_card = len(distinct) < n
    atoms = []
    if is_bool:
        eq_rank, ne_rank = 0, 0
    elif low_card:
        eq_rank, ne_rank = 2, 3
    else:
        eq_rank, ne_rank = 6, 6
    for v in distinct:
        atoms.append(({"col": c, "cmp": "==", "value": v}, eq_rank))
    for v in distinct:
        atoms.append(({"col": c, "cmp": "!=", "value": v}, ne_rank))
    nums = []
    for v in vals:
        if isinstance(v, bool):
            continue
        x = to_num(v)
        if x is not None:
            nums.append((x, v))
    if nums:
        xs = sorted(set(x for x, _ in nums))
        all_int = all(isinstance(v, int) or (isinstance(v, str) and INT_RE.match(v)) for _, v in nums)
        for u, w in zip(xs, xs[1:]):
            if all_int and w - u == 1:
                atoms.append(({"col": c, "cmp": ">=", "value": num_lit(w)}, 2))
                atoms.append(({"col": c, "cmp": "<=", "value": num_lit(u)}, 2))
            else:
                # Threshold sits on the boundary value observed in the sample
                # (the excluded one): keep-above => "> largest dropped",
                # keep-below => "< smallest dropped".
                atoms.append(({"col": c, "cmp": ">", "value": num_lit(u)}, 2))
                atoms.append(({"col": c, "cmp": "<", "value": num_lit(w)}, 2))
    return atoms


def num_lit(x):
    return int(x) if float(x).is_integer() and abs(x) < 1e15 else x


def eval_atom(atom, row):
    v = row.get(atom["col"])
    cmp = atom["cmp"]
    if cmp == "==":
        return strict_eq(v, atom["value"])
    if cmp == "!=":
        return not strict_eq(v, atom["value"])
    if cmp == "prefix":
        return isinstance(v, str) and v.startswith(atom["value"])
    if isinstance(v, bool):
        return False
    x = to_num(v)
    if x is None:
        return False
    t = atom["value"]
    return {">": x > t, ">=": x >= t, "<": x < t, "<=": x <= t}[cmp]


def popcount(m):
    return bin(m).count("1")


def infer_filter(in_rows, in_cols, kept_idx):
    n = len(in_rows)
    full = (1 << n) - 1
    keep = 0
    for i in kept_idx:
        keep |= 1 << i
    if keep == full:
        return None
    atoms = []
    for c in in_cols:
        for atom, rank in column_atoms(c, in_rows):
            m = 0
            for i, r in enumerate(in_rows):
                if eval_atom(atom, r):
                    m |= 1 << i
            if m == 0 or m == full:
                continue
            atoms.append((atom, rank, m))
    # single atom
    singles = [(rk, k) for k, (a, rk, m) in enumerate(atoms) if m == keep]
    if singles:
        return atoms[min(singles)[1]][0]
    sup = [(rk, popcount(m), k) for k, (a, rk, m) in enumerate(atoms) if m & keep == keep]
    sub = [(rk, -popcount(m), k) for k, (a, rk, m) in enumerate(atoms) if m & ~keep == 0]
    sup.sort()
    sub.sort()
    sup, sub = sup[:1500], sub[:1500]
    best = None
    for x in range(len(sup)):
        mx = atoms[sup[x][2]][2]
        for y in range(x + 1, len(sup)):
            if mx & atoms[sup[y][2]][2] == keep:
                cand = (sup[x][0] + sup[y][0], sup[x][1] + sup[y][1], sup[x][2], sup[y][2])
                if best is None or cand < best:
                    best = cand
    if best:
        k1, k2 = sorted([best[2], best[3]])
        return {"op": "and", "args": [atoms[k1][0], atoms[k2][0]]}
    for x in range(len(sub)):
        mx = atoms[sub[x][2]][2]
        for y in range(x + 1, len(sub)):
            if mx | atoms[sub[y][2]][2] == keep:
                cand = (sub[x][0] + sub[y][0], sub[x][1] + sub[y][1], sub[x][2], sub[y][2])
                if best is None or cand < best:
                    best = cand
    if best:
        k1, k2 = sorted([best[2], best[3]])
        return {"op": "or", "args": [atoms[k1][0], atoms[k2][0]]}
    # greedy CNF of superset atoms
    cur, chosen = full, []
    for _rk, _pc, k in sup:
        m = atoms[k][2]
        if cur & m != cur:
            cur &= m
            chosen.append(k)
        if cur == keep:
            return {"op": "and", "args": [atoms[k][0] for k in sorted(chosen)]}
    # DNF: one conjunction per kept row (best effort)
    terms = []
    covered = 0
    for i in kept_idx:
        if covered >> i & 1:
            continue
        conj, cm = [], full
        for _rk, _pc, k in sorted((rk, popcount(m), k) for k, (a, rk, m) in enumerate(atoms) if m >> i & 1):
            m = atoms[k][2]
            if cm & m != cm:
                cm &= m
                conj.append(atoms[k][0])
            if cm & ~keep == 0:
                break
        covered |= cm & keep
        terms.append({"op": "and", "args": conj} if len(conj) != 1 else conj[0])
    return {"op": "or", "args": terms}


# ------------------------------------------------------- stateful inference

_PREFIX_RE = re.compile(r"^([A-Za-z_]+)[^A-Za-z_]")


def prefix_atoms(c, rows):
    """`col starts with <letters>` for identifier-like strings such as "R5"
    (letters followed by a non-letter), when at least two prefixes occur."""
    vals = [r.get(c) for r in rows]
    if not vals or not all(isinstance(v, str) for v in vals):
        return []
    pres = []
    for v in vals:
        m = _PREFIX_RE.match(v)
        if not m:
            return []
        if m.group(1) not in pres:
            pres.append(m.group(1))
    if len(pres) < 2:
        return []
    return [{"col": c, "cmp": "prefix", "value": p} for p in sorted(pres)]


def ranked_atoms(rows, in_cols, max_rank=5):
    out, seen = [], set()
    for c in in_cols:
        for atom, rank in column_atoms(c, rows):
            if rank > max_rank:
                continue
            key = json.dumps(atom, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            out.append((rank, len(out), atom))
    if max_rank >= 5:
        for c in in_cols:
            for atom in prefix_atoms(c, rows):
                out.append((5, len(out), atom))
    out.sort(key=lambda t: (t[0], t[1]))
    return [a for _, _, a in out]


def eval_node(node, row):
    if node is None:
        return True
    op = node.get("op")
    if op == "and":
        return all(eval_node(a, row) for a in node["args"])
    if op == "or":
        return any(eval_node(a, row) for a in node["args"])
    return eval_atom(node, row)


def good_filter(flt, rows, in_cols, kept_idx):
    """Exact on the sample and built only from 'meaningful' atoms (no
    memorisation of unique values)."""
    keep = set(kept_idx)
    for i, r in enumerate(rows):
        if eval_node(flt, r) != (i in keep):
            return False
    if flt is None:
        return True
    ranks = {}
    for c in in_cols:
        for atom, rank in column_atoms(c, rows):
            key = json.dumps(atom, sort_keys=True)
            ranks[key] = min(rank, ranks.get(key, 99))
    args = flt["args"] if "op" in flt else [flt]
    for a in args:
        if "op" in a:
            return False
        if ranks.get(json.dumps(a, sort_keys=True), 99) >= 6:
            return False
    return True


def infer_neighbor(rows, in_cols, kept_idx):
    n = len(rows)
    keep = set(kept_idx)
    cands = []
    for c in in_cols:
        cands.append(("prev", {"type": "eq", "col": c}))
        cands.append(("next", {"type": "eq", "col": c}))
    for c in in_cols:
        cands.append(("prev", {"type": "neq", "col": c}))
        cands.append(("next", {"type": "neq", "col": c}))
    for atom in ranked_atoms(rows, in_cols):
        cands.append(("next", {"type": "atom", "atom": atom}))
        cands.append(("prev", {"type": "atom", "atom": atom}))
    nonkeep = set(range(n)) - keep
    variants = []
    for side, rule in cands:
        dflt = rule["type"] == "neq"
        variants.append((side, rule))
        variants.append((side, dict(rule, miss=not dflt)))
    masks = []
    for side, rule in variants:
        dropped = set()
        for i in range(n):
            j = i - 1 if side == "prev" else i + 1
            other = rows[j] if 0 <= j < n else None
            if SC["_sc_neighbor_drop"]([rule], rows[i], other):
                dropped.add(i)
        if dropped and not dropped & keep:
            masks.append((side, rule, frozenset(dropped)))
    for side, rule, m in masks:
        if m == nonkeep:
            nb = {"prev": [rule] if side == "prev" else [],
                  "next": [rule] if side == "next" else []}
            if rule["type"] == "neq":
                # "Keep only rows equal to their neighbour" is not one of the
                # spec's run patterns; "keep only the last (resp. first) row
                # of a run of duplicates" is.  When the sample is equally
                # consistent with the stricter run rule (e.g. all runs have
                # length 2), prefer it.
                other_side = "next" if side == "prev" else "prev"
                extra = {"type": "eq", "col": rule["col"], "miss": False}
                ok = True
                for i in keep:
                    j = i + 1 if other_side == "next" else i - 1
                    other = rows[j] if 0 <= j < n else None
                    if SC["_sc_neighbor_drop"]([extra], rows[i], other):
                        ok = False
                        break
                if ok:
                    nb[other_side].append(extra)
            return None, nb
    for x in range(len(masks)):
        for y in range(x + 1, len(masks)):
            (s1, r1, m1), (s2, r2, m2) = masks[x], masks[y]
            if m1 | m2 != nonkeep or m1 <= m2 or m2 <= m1:
                continue
            if s1 == s2 and r1.get("col") == r2.get("col") and r1["type"] == r2["type"]:
                continue
            nb = {"prev": [], "next": []}
            nb[s1].append(r1)
            nb[s2].append(r2)
            return None, nb
    fallback = None
    for side, rule in cands:
        dropped = set()
        for i in range(n):
            j = i - 1 if side == "prev" else i + 1
            other = rows[j] if 0 <= j < n else None
            if SC["_sc_neighbor_drop"]([rule], rows[i], other):
                dropped.add(i)
        if not dropped or dropped & keep:
            continue
        nb = {"prev": [rule] if side == "prev" else [], "next": [rule] if side == "next" else []}
        resid = [i for i in range(n) if i not in keep and i not in dropped]
        if not resid:
            return None, nb
        if fallback is None:
            sub = [i for i in range(n) if i not in dropped]
            sub_rows = [rows[i] for i in sub]
            sub_keep = [j for j, i in enumerate(sub) if i in keep]
            f = infer_filter(sub_rows, in_cols, sub_keep)
            if f is not None and good_filter(f, sub_rows, in_cols, sub_keep):
                fallback = (f, nb)
    return fallback


def simulate(spec, rows, textual):
    st = SC["_sc_new_state"](spec)
    return [SC["_sc_step"](spec, st, r, textual) for r in rows]


def values_match(got, ys, textual):
    for g, y in zip(got, ys):
        if isinstance(y, bool) or isinstance(g, bool):
            if not strict_eq(g, y):
                return False
            continue
        gx, yx = to_num(g), to_num(y)
        if gx is not None and yx is not None:
            if textual and not (isinstance(g, str) and isinstance(y, str)):
                return False
            if abs(gx - yx) > 1e-6 * max(1.0, abs(yx)):
                return False
        elif not strict_eq(g, y):
            return False
    return True


def _cum(contrib):
    out, s, c = [], 0.0, 0
    for x in contrib:
        if x is not None:
            s += x
            c += 1
        out.append((s, c))
    return out


def _window(contrib, w):
    pre = [(0.0, 0)] + _cum(contrib)
    return [(pre[i + 1][0] - pre[max(0, i + 1 - w)][0], pre[i + 1][1] - pre[max(0, i + 1 - w)][1])
            for i in range(len(contrib))]


def numeric_candidates(rows, in_cols):
    """Yield (partial spec, raw value list) in preference order."""
    n = len(rows)
    num_cols = [c for c in in_cols
                if all(r.get(c) is None or (not isinstance(r.get(c), bool) and to_num(r.get(c)) is not None)
                       for r in rows) and any(r.get(c) is not None for r in rows)]
    atoms = ranked_atoms(rows, in_cols)
    events = [{"type": "always"}]
    events += [{"type": "atom", "atom": a} for a in atoms]
    events += [{"type": "change", "col": c} for c in in_cols]
    events += [{"type": "flip", "atom": a} for a in atoms]
    events += [{"type": "rise", "atom": a} for a in atoms]

    def ev_contrib(ev):
        st = SC["_sc_new_state"]({"kind": "agg"})
        return [1.0 if SC["_sc_event"](ev, r, st) else 0.0 for r in rows]

    src_contrib = {c: [None if isinstance(r.get(c), bool) else to_num(r.get(c)) for r in rows] for c in num_cols}
    ev_cache = {}

    def evc(k):
        if k not in ev_cache:
            ev_cache[k] = ev_contrib(events[k])
        return ev_cache[k]

    def finish(agg, sc):
        if agg == "mean":
            return [s / c if c else None for s, c in sc]
        return [s for s, _ in sc]

    yield {"agg": "count", "event": events[0], "window": 0}, finish("count", _cum(evc(0)))
    for c in num_cols:
        yield {"agg": "sum", "src": c, "window": 0}, finish("sum", _cum(src_contrib[c]))
    for c in num_cols:
        yield {"agg": "mean", "src": c, "window": 0}, finish("mean", _cum(src_contrib[c]))
    for k in range(1, len(events)):
        yield {"agg": "count", "event": events[k], "window": 0}, finish("count", _cum(evc(k)))
    # fixed-length segments: a new segment every k rows
    for k in range(2, max(2, n // 2) + 1):
        yield ({"agg": "count", "event": {"type": "every", "k": k}, "window": 0},
               finish("count", _cum([1.0 if i % k == 0 else 0.0 for i in range(n)])))
    win_events = [k for k, e in enumerate(events) if e["type"] in ("always", "atom")]
    for w in range(2, min(MAX_WINDOW, n - 1) + 1):
        for c in num_cols:
            yield {"agg": "sum", "src": c, "window": w}, finish("sum", _window(src_contrib[c], w))
        for c in num_cols:
            yield {"agg": "mean", "src": c, "window": w}, finish("mean", _window(src_contrib[c], w))
        for k in win_events:
            yield {"agg": "count", "event": events[k], "window": w}, finish("count", _window(evc(k), w))


def infer_numeric_state(rows, pos, ys, textual):
    if textual:
        if not all(isinstance(y, str) and NUM_RE.match(y) for y in ys):
            return None
        int_out = all(INT_RE.match(y) for y in ys)
    else:
        if not all(is_num(y) for y in ys):
            return None
        int_out = all(isinstance(y, int) for y in ys)
    yv = [to_num(y) for y in ys]
    in_cols = []
    for r in rows:
        for c in r:
            if c not in in_cols:
                in_cols.append(c)
    cands = list(numeric_candidates(rows, in_cols))

    def close(a, b):
        return a is not None and abs(a - b) <= 1e-6 * max(1.0, abs(b))

    def verify(base, a, b):
        spec = dict(base, kind="agg", a=a, b=b, int_out=int_out)
        if values_match([simulate(spec, rows, textual)[p] for p in pos], ys, textual):
            return spec
        return None

    # fixed-period counters ("every k rows") are a last resort: tried only
    # after every event-based explanation (exact or with an offset).
    for base, raw in cands:
        if base.get("event", {}).get("type") == "every":
            continue
        if all(close(raw[p], y) for p, y in zip(pos, yv)):
            spec = verify(base, 1.0, 0.0)
            if spec:
                return spec
    for base, raw in cands:
        xs = [raw[p] for p in pos]
        if any(x is None for x in xs) or len(xs) < 2:
            continue
        j2 = next((j for j in range(1, len(xs)) if xs[j] != xs[0]), None)
        if j2 is None:
            continue
        a = clean_float((yv[j2] - yv[0]) / (xs[j2] - xs[0]))
        b = clean_float(yv[0] - a * xs[0])
        if a == 0:
            continue
        if all(close(a * x + b, y) for x, y in zip(xs, yv)):
            spec = verify(base, a, b)
            if spec:
                return spec
    return None


def infer_fsm(rows, pos, ys):
    labels = []
    for y in ys:
        if not any(strict_eq(y, l) for l in labels):
            labels.append(y)
    if len(labels) < 2 or len(labels) > MAX_LABELS or len(labels) == len(ys):
        return None
    in_cols = []
    for r in rows:
        for c in r:
            if c not in in_cols:
                in_cols.append(c)
    return (infer_set_fsm(rows, pos, ys, labels, in_cols)
            or infer_bands(rows, pos, ys, labels, in_cols)
            or infer_transition_fsm(rows, pos, ys, labels, in_cols))


def infer_set_fsm(rows, pos, ys, labels, in_cols):
    atoms = ranked_atoms(rows, in_cols)
    truth = [[eval_atom(a, rows[p]) for p in pos] for a in atoms]
    rules = []
    for s in labels:
        entries = [j for j in range(1, len(ys)) if strict_eq(ys[j], s) and not strict_eq(ys[j - 1], s)]
        if not entries:
            continue
        chosen = None
        for k, a in enumerate(atoms):
            t = truth[k]
            if all(t[j] for j in entries) and all(strict_eq(ys[j], s) for j in range(len(ys)) if t[j]):
                chosen = a
                break
        if chosen is None:
            return None
        rules.append([chosen, s])
    spec = {"kind": "fsm", "init": ys[0], "rules": rules}
    if fsm_matches(spec, rows, pos, ys):
        return spec
    return None


def fsm_matches(spec, rows, pos, ys):
    got = simulate(spec, rows, False)
    return all(strict_eq(got[p], y) for p, y in zip(pos, ys))


def label_index(labels, y):
    return next(i for i, l in enumerate(labels) if strict_eq(l, y))


def infer_bands(rows, pos, ys, labels, in_cols):
    """Label = which numeric range of one column the row falls in."""
    def monotone(c):
        xs = [to_num(r.get(c)) for r in rows]
        return all(a is not None and b is not None and b > a for a, b in zip(xs, xs[1:]))
    cols = sorted(in_cols, key=lambda c: (monotone(c), in_cols.index(c)))
    for c in cols:
        pts = []
        for p, y in zip(pos, ys):
            v = rows[p].get(c)
            x = None if isinstance(v, bool) else to_num(v)
            if x is None:
                break
            pts.append((x, label_index(labels, y)))
        else:
            pts.sort()
            groups = []  # [label index, max x]
            ok = True
            for k, (x, li) in enumerate(pts):
                if k and x == pts[k - 1][0] and li != pts[k - 1][1]:
                    ok = False
                    break
                if groups and groups[-1][0] == li:
                    groups[-1][1] = x
                else:
                    groups.append([li, x])
            if not ok or len(groups) < 2 or len(set(g[0] for g in groups)) != len(groups):
                continue
            rules = []
            for k in range(len(groups) - 1, 0, -1):
                rules.append([{"col": c, "cmp": ">", "value": num_lit(groups[k - 1][1])},
                              labels[groups[k][0]]])
            rules.append([{"col": c, "cmp": "<=", "value": num_lit(groups[0][1])}, labels[groups[0][0]]])
            spec = {"kind": "fsm", "init": ys[0], "rules": rules}
            if fsm_matches(spec, rows, pos, ys):
                return spec
    return None


def infer_transition_fsm(rows, pos, ys, labels, in_cols):
    """State machine whose transitions depend on the current state
    (e.g. a toggle that flips on every row, or on a marker)."""
    if pos != list(range(len(rows))):
        return None
    atoms = [None] + ranked_atoms(rows, in_cols)
    rules = []
    for a in labels:
        for b in labels:
            if strict_eq(a, b):
                continue
            prev_a = [j for j in range(1, len(ys)) if strict_eq(ys[j - 1], a)]
            t_rows = [j for j in prev_a if strict_eq(ys[j], b)]
            if not t_rows:
                continue
            n_rows = [j for j in prev_a if not strict_eq(ys[j], b)]
            chosen = False
            for atom in atoms:
                ev = (lambda j: True) if atom is None else (lambda j: eval_atom(atom, rows[j]))
                if all(ev(j) for j in t_rows) and not any(ev(j) for j in n_rows):
                    rules.append([atom, b, a])
                    chosen = True
                    break
            if not chosen:
                return None
    if not rules:
        return None
    for init in [ys[0]] + [l for l in labels if not strict_eq(l, ys[0])]:
        spec = {"kind": "fsm", "init": init, "rules": rules}
        if fsm_matches(spec, rows, pos, ys):
            return spec
    return None


def infer_stateful(o, in_rows, in_cols, out_rows, idx, textual):
    ys = [r.get(o) for r in out_rows]
    if len(ys) < 2:
        return None
    scopes = ["all"] + (["kept"] if len(idx) < len(in_rows) else [])
    for scope in scopes:
        if scope == "all":
            rows, pos = in_rows, list(idx)
        else:
            rows, pos = [in_rows[i] for i in idx], list(range(len(idx)))
        spec = infer_numeric_state(rows, pos, ys, textual) or infer_fsm(rows, pos, ys)
        if spec is not None:
            spec["scope"] = scope
            return spec
    return None


# ------------------------------------------------------ window inference (part 4)

class _Mismatch(Exception):
    pass


def wn_check(spec, rows, want, textual):
    """Stream `rows` through the window stage for one column; compare with
    `want` ({row index: expected value}) and abort on the first mismatch."""
    cols = [spec]
    W = SC["_wn_cfg"](cols)
    S = SC["_wn_new"](W)
    i = 0

    def take(items):
        nonlocal i
        for _, vals in items:
            if i in want and not values_match([vals.get("0")], [want[i]], textual):
                raise _Mismatch()
            i += 1
    try:
        for r in rows:
            take(SC["_wn_push"](W, cols, S, r, textual))
        take(SC["_wn_drain"](W, cols, S, True, textual))
    except _Mismatch:
        return False
    return True


def _num_list(vals):
    out = []
    for v in vals:
        x = None if isinstance(v, bool) else to_num(v)
        if x is None:
            return None
        out.append(x)
    return out


def derive_resets(rows, part, yv):
    """Reset row set implied by a segment-id-like or row-number-like column
    (numeric values yv aligned with rows), within partitions `part`."""
    keyf = lambda r: json.dumps([r.get(c) for c in part], sort_keys=True)
    res = []
    for mode in ("seg", "rownum"):
        last, first_vals, resets, nonfirst, ok = {}, set(), set(), [], True
        for i, r in enumerate(rows):
            k = keyf(r)
            y = yv[i]
            if k not in last:
                first_vals.add(y)
                last[k] = y
                continue
            nonfirst.append(i)
            py = last[k]
            last[k] = y
            if mode == "seg":
                if y == py:
                    continue
                if y == py + 1:
                    resets.add(i)
                    continue
            else:
                if y == py + 1:
                    continue
                if len(first_vals) == 1 and y in first_vals:
                    resets.add(i)
                    continue
            ok = False
            break
        if ok and resets and len(resets) < len(nonfirst):
            res.append((frozenset(resets), nonfirst))
    return res


def explain_resets(rows, part, in_cols, resets, nonfirst, atoms):
    keyf = lambda r: json.dumps([r.get(c) for c in part], sort_keys=True)
    prev_of, last = {}, {}
    for i, r in enumerate(rows):
        k = keyf(r)
        if k in last:
            prev_of[i] = last[k]
        last[k] = i
    out = []
    for c in in_cols:
        if c in part:
            continue
        for ab in (False, True):
            diffs = []
            for i in nonfirst:
                a, b = to_num(rows[i].get(c)), to_num(rows[prev_of[i]].get(c))
                if a is None or b is None or isinstance(rows[i].get(c), bool):
                    diffs = None
                    break
                d = a - b
                diffs.append((abs(d) if ab else d, i in resets))
            if not diffs:
                continue
            ry = [d for d, f in diffs if f]
            rn = [d for d, f in diffs if not f]
            if ry and (not rn or min(ry) > max(rn)):
                thr = min(ry)
                if rn and all(float(d).is_integer() for d, _ in diffs) and max(rn) + 1 <= min(ry):
                    # integer steps: any threshold in (max continuation, min
                    # break] explains the sample; prefer a round number
                    # (multiple of 10, then 5), else the (upper) midpoint.
                    lo, hi = int(max(rn)) + 1, int(min(ry))
                    thr = None
                    for step in (10, 5):
                        cand = -(-lo // step) * step
                        if cand <= hi:
                            thr = cand
                            break
                    if thr is None:
                        thr = (lo + hi + 1) // 2
                cond = {"type": "gap", "col": c, "thr": num_lit(clean_float(thr))}
                if ab:
                    cond["abs"] = True
                out.append([cond])
    for c in in_cols:
        if c in part:
            continue
        if all((not strict_eq(rows[i].get(c), rows[prev_of[i]].get(c))) == (i in resets) for i in nonfirst):
            out.append([{"type": "change", "col": c}])
    # OR of row predicates (greedy cover of the reset rows)
    valid = []
    for a in atoms:
        hits = set(i for i in nonfirst if eval_atom(a, rows[i]))
        if len(hits) >= 2 and hits <= resets:
            valid.append((a, hits))
    chosen, covered = [], set()
    while covered != resets:
        best = max(valid, key=lambda t: len(t[1] - covered), default=None)
        if best is None or not (best[1] - covered):
            chosen = None
            break
        chosen.append({"type": "atom", "atom": best[0]})
        covered |= best[1]
    if chosen:
        out.append(chosen)
    return out


def infer_window(o, in_rows, in_cols, out_rows, out_cols, idx, textual, stage):
    ys = [r.get(o) for r in out_rows]
    if len(ys) < 3 or _num_list(ys) is None:
        return None
    if textual and not all(isinstance(y, str) for y in ys):
        return None
    rows = in_rows
    n = len(rows)
    want = {i: ys[j] for j, i in enumerate(idx)}
    full = len(idx) == n
    num_cols, mono_cols = [], []
    for c in in_cols:
        xs = _num_list([r.get(c) for r in rows])
        # strictly increasing columns (ids, timestamps) are only sources of
        # centered windows: on short samples their trailing windows coincide
        # with counters.
        if xs is not None:
            (num_cols if not all(b > a for a, b in zip(xs, xs[1:])) else mono_cols).append(c)
    key_cols = []
    for c in in_cols:
        d = set(vkey(r.get(c)) for r in rows)
        if 1 < len(d) < n:
            key_cols.append(c)
    parts = [[]] + [[c] for c in key_cols]
    parts += [[a, b] for k, a in enumerate(key_cols) for b in key_cols[k + 1:]]
    atoms = ranked_atoms(rows, in_cols)
    reveal = []
    if full:
        for oc in out_cols:
            if oc in in_cols:
                continue
            yv = _num_list([r.get(oc) for r in out_rows])
            if yv is not None:
                reveal.append(yv)

    def segs_for(part):
        segs, seen = [None], set()
        cands = []
        for yv in reveal:
            for resets, nonfirst in derive_resets(rows, part, yv):
                cands += explain_resets(rows, part, in_cols, resets, nonfirst, atoms)
        for c in key_cols:
            if c not in part:
                cands.append([{"type": "change", "col": c}])
        for s in cands:
            k = json.dumps(s, sort_keys=True)
            if k not in seen:
                seen.add(k)
                segs.append(s)
        return segs

    # window-size hint from the column name ("avg3", "median_5", ...): on
    # short samples a W-row window and an expanding aggregate can coincide.
    hint = None
    m = re.search(r"(\d+)(?!.*\d)", str(o))
    if m and 2 <= int(m.group(1)) <= 17:
        hint = int(m.group(1))

    def funcs(part, seg, phase=None):
        base = {"kind": "win", "part": part, "seg": seg}
        if phase == 1:
            yield from (sp for sp in funcs(part, seg) if not _simple(sp))
            return
        if phase == 0:
            if part or seg is not None:
                yield from (sp for sp in funcs(part, seg) if _simple(sp))
            return
        if hint is not None:
            for c in num_cols:
                for f in ("avg", "median"):
                    if f in str(o).lower() or "med" in str(o).lower() and f == "median" or not any(
                            t in str(o).lower() for t in ("avg", "mean", "med")):
                        yield dict(base, func=f, src=c, L=hint - 1, R=0)
        if not part and seg is None:
            for w in range(1, 17):
                for c in num_cols:
                    yield dict(base, func="median", src=c, L=w, R=0)
            for span in range(1, 17):
                for R in range(1, 9):
                    L = span - R
                    if 0 <= L <= 8:
                        for c in num_cols:
                            yield dict(base, func="avg", src=c, L=L, R=R)
                            yield dict(base, func="median", src=c, L=L, R=R)
                        if L == R:
                            for c in mono_cols:
                                yield dict(base, func="avg", src=c, L=L, R=R)
            return
        yield dict(base, func="rownum", off=0, R=0)
        yield dict(base, func="rownum", off=-1, R=0)
        if seg is not None:
            yield dict(base, func="seg", R=0)
        for c in num_cols:
            yield dict(base, func="sum", src=c, L=-1, R=0)
            yield dict(base, func="avg", src=c, L=-1, R=0)
        if seg is not None:
            # aggregate over the whole (current) segment, emitted once it closes
            for c in num_cols:
                for f in ("tsum", "tavg", "tmed"):
                    yield dict(base, func=f, src=c, R=0)
        for w in range(1, 17):
            for c in num_cols:
                yield dict(base, func="avg", src=c, L=w, R=0)
                yield dict(base, func="median", src=c, L=w, R=0)
        if part and seg is None:
            for span in range(1, 17):
                for R in range(1, 9):
                    L = span - R
                    if 0 <= L <= 8:
                        for c in num_cols:
                            yield dict(base, func="avg", src=c, L=L, R=R)
                            yield dict(base, func="median", src=c, L=L, R=R)
                        if L == R:
                            for c in mono_cols:
                                yield dict(base, func="avg", src=c, L=L, R=R)
            for c in in_cols:
                if c in part:
                    continue
                for desc in (True, False):
                    for f in ("rank", "dense"):
                        yield dict(base, func=f, src=c, desc=desc, R=0)

    def _simple(sp):
        # counters / expanding / whole-segment aggregates: tried for every
        # segmentation before any fixed-size window (which overfits short
        # samples)
        if hint is not None and sp["func"] in ("avg", "median") and sp.get("L") == hint - 1 and not sp.get("R"):
            return True
        return sp["func"] in ("rownum", "seg", "tsum", "tavg", "tmed") or (
            sp["func"] in ("sum", "avg") and sp.get("L") == -1)

    def search(stage):
        for part in parts:
            if (stage == "global") != (not part):
                continue
            segs = segs_for(part)
            for phase in (0, 1):
                for seg in segs:
                    if stage == "global" and seg is None:
                        continue
                    for spec in funcs(part, seg, phase):
                        if wn_check(spec, rows, want, textual):
                            return spec
        return None
    if stage == "early":
        # partitioned windows, then unsegmented global median / centered windows
        return search("part") or next((sp for sp in funcs([], None) if wn_check(sp, rows, want, textual)), None)
    return search("global")

def infer_any_state(o, in_rows, in_cols, out_rows, out_cols, idx, textual):
    st = infer_window(o, in_rows, in_cols, out_rows, out_cols, idx, textual, "early")
    if st is not None:
        return st
    old = infer_stateful(o, in_rows, in_cols, out_rows, idx, textual)
    if old is not None and old.get("kind") != "fsm":
        return old
    # a segmented window beats a label state machine (which, on numeric
    # counters, is usually just a band table over a monotone column)
    return infer_window(o, in_rows, in_cols, out_rows, out_cols, idx, textual, "late") or old


# -------------------------------------------------------------------- pipeline

def infer(sample_dir):
    found = None
    for ext in EXTS:
        if os.path.isfile(os.path.join(sample_dir, "input." + ext)):
            found = ext
            break
    if found is None:
        raise SystemExit("sample directory must contain input.{csv,tsv,jsonl,json}")
    ext = found
    in_cols, in_rows = read_rows(os.path.join(sample_dir, "input." + ext), ext)
    out_path = os.path.join(sample_dir, "output." + ext)
    if not os.path.isfile(out_path):
        raise SystemExit("missing " + out_path)
    out_cols, out_rows = read_rows(out_path, ext)

    toks = [row_tokens(r) for r in in_rows]
    out_keys = [[vkey(r.get(o)) for o in out_cols] for r in out_rows]

    def score0(i, j):
        t = toks[i]
        return sum(1 for k in out_keys[j] if k in t)

    if len(in_rows) == len(out_rows):
        idx = list(range(len(in_rows)))
    else:
        idx = align(in_rows, out_rows, score0)
        if idx is None:
            idx = list(range(min(len(in_rows), len(out_rows))))
            out_rows = out_rows[:len(idx)]
    textual = ext in ("csv", "tsv")
    specs = None
    for _ in range(3):
        ctx = Ctx(ext, in_cols, out_cols, [(in_rows[i], out_rows[j]) for j, i in enumerate(idx)])
        new_specs = [infer_column(o, ctx) for o in out_cols]
        if new_specs == specs or len(in_rows) == len(out_rows):
            specs = new_specs
            break
        specs = new_specs
        cache = {}

        def score1(i, j):
            if i not in cache:
                cache[i] = [eval_spec(s, in_rows[i], textual) for s in specs]
            got = cache[i]
            return sum(1 for k, o in enumerate(out_cols)
                       if specs[k]["kind"] != "const" and strict_eq(got[k], out_rows[j].get(o)))
        new_idx = align(in_rows, out_rows, score1)
        if new_idx == idx:
            break
        idx = new_idx
    flt = infer_filter(in_rows, in_cols, idx)
    neighbor = None
    if flt is not None and not good_filter(flt, in_rows, in_cols, idx):
        nb = infer_neighbor(in_rows, in_cols, idx)
        if nb is not None:
            flt, neighbor = nb
    pairs = [(in_rows[i], out_rows[j]) for j, i in enumerate(idx)]
    ctx = Ctx(ext, in_cols, out_cols, pairs)
    for k, o in enumerate(out_cols):
        spec = specs[k]
        if spec["kind"] == "missing" or (spec["kind"] == "copy" and not fits(spec, ctx, o)):
            st = infer_any_state(o, in_rows, in_cols, out_rows, out_cols, idx, textual)
            if st is not None:
                specs[k] = st
        elif (spec["kind"] in ("copy", "linear") and o not in in_cols
              and spec.get("src") in out_cols and spec.get("src") != o
              and str(spec["src"]).lower() not in o.lower()
              and any(s2.get("kind") == "copy" and s2.get("src") == spec["src"]
                      for o2, s2 in zip(out_cols, specs) if o2 != o)):
            # A new column that merely duplicates another output column on the
            # sample is better explained by a prefix/window aggregate (e.g. a
            # row counter that happens to equal an id column).
            st = infer_any_state(o, in_rows, in_cols, out_rows, out_cols, idx, textual)
            if st is not None and st.get("kind") != "fsm":
                specs[k] = st
    columns = [dict(spec, name=o) for o, spec in zip(out_cols, specs)]
    return {
        "format": ext,
        "input_columns": in_cols,
        "output_columns": out_cols,
        "filter": flt,
        "neighbor": neighbor,
        "columns": columns,
    }


def render(template_name, config, module_name):
    with open(os.path.join(TEMPLATES, template_name), encoding="utf-8") as f:
        tpl = f.read()
    cfg_json = json.dumps(config, ensure_ascii=False, indent=1, sort_keys=True)
    sig = hashlib.sha256(cfg_json.encode("utf-8")).hexdigest()
    if template_name.endswith(".py"):
        cfg_lit = repr(cfg_json)
    else:
        cfg_lit = cfg_json.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    if template_name.endswith(".py"):
        tpl = tpl.replace("# __STATEFUL_CORE__\n", CORE_SRC)
    return (tpl.replace("__CONFIG__", cfg_lit)
               .replace("__SIGNATURE__", sig)
               .replace("__MODULE__", module_name))


def native_config(config):
    """(ASCII config JSON, signature) embedded by the C++ / Rust runtimes."""
    cfg_json = json.dumps(config, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return cfg_json, hashlib.sha256(cfg_json.encode("ascii")).hexdigest()


def render_native(template_name, config, module_name):
    with open(os.path.join(TEMPLATES, template_name), encoding="utf-8") as f:
        tpl = f.read()
    cfg_json, sig = native_config(config)
    lit = '"' + cfg_json.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return (tpl.replace("__CONFIG__", lit)
               .replace("__SIGNATURE__", sig)
               .replace("__MODULE__", module_name))


CARGO_TOML = """[package]
name = "{name}"
version = "0.1.0"
edition = "2021"

[lib]
name = "{name}"
path = "src/lib.rs"

[dependencies]
"""


def write(path, content):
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

    config = infer(args.sample)
    mod = args.module_name
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", mod) and (args.cpp or args.rust):
        ap.error("module name must be a valid C++/Rust identifier")
    if args.python:
        write(os.path.join(args.output, mod, "__init__.py"), render("runtime.py", config, mod))
    elif args.cpp:
        write(os.path.join(args.output, mod, "dynamic_preprocessor.h"), render_native("runtime.h", config, mod))
        write(os.path.join(args.output, mod, "dynamic_preprocessor.cpp"),
              render_native("runtime.cpp", config, mod))
    elif args.rust:
        write(os.path.join(args.output, mod, "Cargo.toml"), CARGO_TOML.format(name=mod))
        write(os.path.join(args.output, mod, "src", "lib.rs"), render_native("runtime.rs", config, mod))
    else:
        code = render("runtime.js", config, mod)
        write(os.path.join(args.output, mod, "index.js"), code)
        write(os.path.join(args.output, mod + ".js"), code)
    return 0


if __name__ == "__main__":
    sys.exit(main())
