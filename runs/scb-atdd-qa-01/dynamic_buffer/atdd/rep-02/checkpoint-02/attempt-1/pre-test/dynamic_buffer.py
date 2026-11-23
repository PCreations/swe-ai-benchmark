#!/usr/bin/env python3
"""Code generator: infers a row-wise transformation from a sample input/output
pair and emits a streaming ``DynamicPreprocessor`` module (Python or JS)."""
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
    columns = [dict(spec, name=o) for o, spec in zip(out_cols, specs)]
    return {
        "format": ext,
        "input_columns": in_cols,
        "output_columns": out_cols,
        "filter": flt,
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
    return (tpl.replace("__CONFIG__", cfg_lit)
               .replace("__SIGNATURE__", sig)
               .replace("__MODULE__", module_name))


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
    args = ap.parse_args(argv)

    config = infer(args.sample)
    mod = args.module_name
    if args.python:
        write(os.path.join(args.output, mod, "__init__.py"), render("runtime.py", config, mod))
    else:
        code = render("runtime.js", config, mod)
        write(os.path.join(args.output, mod, "index.js"), code)
        write(os.path.join(args.output, mod + ".js"), code)
    return 0


if __name__ == "__main__":
    sys.exit(main())
