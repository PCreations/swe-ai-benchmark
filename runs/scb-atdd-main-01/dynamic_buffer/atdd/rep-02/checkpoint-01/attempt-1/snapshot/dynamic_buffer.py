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
        for _, f in candidate_fits(oc, in_cols, pairs):
            fit = f
            break
        if fit is None:
            if oc in in_cols:
                fit = {"kind": "col", "col": oc, "op": "id"}
            else:
                fit = {"kind": "const", "value": pairs[0][1] if pairs else None}
        specs.append({"name": oc, "fn": fit})
    return specs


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


def infer_filter(in_rows, in_cols, mapping):
    kept = sorted(set(mapping))
    dropped = [i for i in range(len(in_rows)) if i not in set(kept)]
    if not dropped:
        return None
    atoms = gen_atoms(in_rows, in_cols)
    truth = [[eval_atom(a, r) for r in in_rows] for a, _ in atoms]
    def cost(term_lists):
        return sum(1 + atoms[k][1] for t in term_lists for k in t)

    conj = build_conjunction(atoms, truth, kept, dropped, kept)
    dnf = infer_dnf(atoms, truth, kept, dropped)
    if conj is not None and (dnf is None or cost([conj]) <= cost(dnf)):
        return [[atoms[k][0] for k in conj]]
    if dnf:
        return [[atoms[k][0] for k in t] for t in dnf]
    return None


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


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("module")
    p.add_argument("--output", required=True)
    p.add_argument("--sample", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--python", action="store_true")
    g.add_argument("--javascript", action="store_true")
    args = p.parse_args(argv)

    spec = infer_spec(args.sample)
    spec_json = json.dumps(spec, sort_keys=True, ensure_ascii=True)
    if args.python:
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
