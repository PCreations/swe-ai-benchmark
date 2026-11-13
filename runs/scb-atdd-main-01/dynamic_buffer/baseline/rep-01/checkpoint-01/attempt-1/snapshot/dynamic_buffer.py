#!/usr/bin/env python3
"""dynamic_buffer.py -- infer a row transformation from a sample and generate
a streaming ``DynamicPreprocessor`` module (Python package or Node.js module).

Usage:
    python dynamic_buffer.py <module_name> --output <dir> --sample <dir> (--python | --javascript)
"""
import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(HERE, 'templates')
EXTS = ('csv', 'tsv', 'jsonl', 'json')

FNS_LIST = [
    ['strip'], ['lower'], ['upper'],
    ['strip', 'lower'], ['strip', 'upper'],
    ['lstrip'], ['rstrip'],
]
SPLIT_SEPS = [' ', ',', ', ', ';', '|', '-', '_', '/', ':', '@', '.', '\t', '+', '#', '=']

# ---------------------------------------------------------------------------
# runtime helpers (loaded from the template so inference == generated semantics)
# ---------------------------------------------------------------------------


def _load_runtime():
    with open(os.path.join(TEMPLATE_DIR, 'runtime.py'), 'r', encoding='utf-8') as f:
        src = f.read()
    src = src.replace('__SPEC_JSON__', repr('null')).replace('__SPEC_HASH__', repr(''))
    ns = {'__name__': '_dynamic_buffer_runtime'}
    exec(compile(src, 'runtime.py', 'exec'), ns)
    return ns


RT = _load_runtime()
is_num = RT['_is_num']
to_num = RT['_num']
same = RT['_eq']
apply_fns = RT['_apply_fns']
eval_expr = RT['_eval']
apply_col = RT['_apply_col']


# ---------------------------------------------------------------------------
# sample loading
# ---------------------------------------------------------------------------


def load_file(path, fmt):
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        text = f.read()
    if fmt in ('csv', 'tsv'):
        if fmt == 'tsv':
            reader = csv.reader(io.StringIO(text), delimiter='\t', quoting=csv.QUOTE_NONE)
        else:
            reader = csv.reader(io.StringIO(text))
        header = None
        rows = []
        for rec in reader:
            if not rec:
                continue
            if header is None:
                header = rec
                continue
            rows.append({h: (rec[i] if i < len(rec) else None) for i, h in enumerate(header)})
        return (header or []), rows
    if fmt == 'jsonl':
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        data = json.loads(text) if text.strip() else []
        rows = data if isinstance(data, list) else [data]
    rows = [r for r in rows if isinstance(r, dict)]
    cols = []
    seen = set()
    for r in rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    return cols, rows


# ---------------------------------------------------------------------------
# alignment of output rows to input rows (output is a subsequence)
# ---------------------------------------------------------------------------


def canon(v):
    if v is None:
        return ('z',)
    if isinstance(v, bool):
        return ('b', v)
    if isinstance(v, (int, float)):
        return ('n', float(v))
    return ('s', str(v))


def align(inp, out, in_cols, out_cols):
    n, m = len(inp), len(out)
    if m == 0:
        return []
    if m >= n:
        return list(range(min(m, n)))
    sets = []
    strs = []
    for r in inp:
        s = set()
        ss = []
        for c in in_cols:
            v = r.get(c)
            s.add(canon(v))
            if isinstance(v, str):
                for fns in FNS_LIST:
                    s.add(canon(apply_fns(v, fns)))
                if len(v.strip()) >= 2:
                    ss.append(v.strip())
            elif v is not None and not isinstance(v, bool):
                ss.append(str(v))
        sets.append(s)
        strs.append(ss)
    out_keys = []
    for o in out:
        keys = []
        for c in out_cols:
            v = o.get(c)
            keys.append((canon(v), v.strip() if isinstance(v, str) else None))
        out_keys.append(keys)

    def score(i, j):
        s = 0.0
        st = sets[i]
        for k, sv in out_keys[j]:
            if k in st:
                s += 1.0
            elif sv is not None and len(sv) >= 2:
                for x in strs[i]:
                    if (len(x) >= 2 and x in sv) or sv in x:
                        s += 0.5
                        break
        return s

    W = n - m + 1
    best_prev = None
    back = []
    for j in range(m):
        cur = [0.0] * W
        arg = [0] * W
        if j == 0:
            for t in range(W):
                cur[t] = score(t, 0)
        else:
            pm = -1.0
            pa = 0
            for t in range(W):
                if best_prev[t] > pm:
                    pm = best_prev[t]
                    pa = t
                cur[t] = score(j + t, j) + pm
                arg[t] = pa
        back.append(arg)
        best_prev = cur
    t = 0
    bm = -1.0
    for tt in range(W):
        if best_prev[tt] > bm:
            bm = best_prev[tt]
            t = tt
    res = [0] * m
    for j in range(m - 1, -1, -1):
        res[j] = j + t
        t = back[j][t]
    return res


# ---------------------------------------------------------------------------
# column inference
# ---------------------------------------------------------------------------


def decimals_of(s):
    s = s.strip()
    if 'e' in s or 'E' in s:
        return None
    if '.' not in s:
        return 0
    return len(s.split('.', 1)[1])


def num_decimals(v):
    if isinstance(v, str):
        return decimals_of(v)
    if isinstance(v, int):
        return 0
    return decimals_of(repr(float(v)))


def check_col(spec, pairs):
    for row, ov in pairs:
        if not same(apply_col(spec, row), ov):
            return False
    return True


def fit_copy(src, pairs):
    spec = {'op': 'copy', 'src': src}
    return spec if check_col(spec, pairs) else None


def fit_fns(src, pairs):
    if not any(isinstance(r.get(src), str) for r, _ in pairs):
        return None
    for fns in FNS_LIST:
        spec = {'op': 'fns', 'src': src, 'fns': fns}
        if check_col(spec, pairs):
            return spec
    return None


def _snap_candidates(x):
    out = []
    for d in range(0, 13):
        r = round(x, d)
        if r == int(r):
            r = int(r)
        if not out or out[-1][1] != r:
            out.append((d, r))
    return out


def fit_linear(src, pairs, fmt):
    pts = []
    for row, ov in pairs:
        iv = row.get(src)
        if is_num(iv):
            if not is_num(ov):
                return None
            pts.append((float(to_num(iv)), float(to_num(ov)), ov))
        elif not same(iv, ov):
            return None
    if not pts:
        return None
    if fmt in ('json', 'jsonl'):
        if any(isinstance(r.get(src), str) or isinstance(ov, str) for r, ov in pairs):
            return None
    xs = sorted(set(p[0] for p in pts))
    seeds = []
    if len(xs) >= 2:
        p1 = min(pts, key=lambda p: p[0])
        p2 = max(pts, key=lambda p: p[0])
        a = (p2[1] - p1[1]) / (p2[0] - p1[0])
        seeds.append((a, p1[1] - a * p1[0]))
    else:
        x, y = pts[0][0], pts[0][1]
        if x != 0:
            seeds.append((y / x, 0.0))
        seeds.append((1.0, y - x))
    dmax = 0
    for p in pts:
        d = num_decimals(p[2])
        if d is not None:
            dmax = max(dmax, d)

    def fits(a, b, tol_out):
        for x, y, _ in pts:
            yy = a * x + b
            tol = max(1e-9 * max(1.0, abs(y)), tol_out)
            if abs(yy - y) > tol:
                return False
        return True

    best = None
    for tol_out in (0.0, 0.5 * 10 ** (-dmax) + 1e-12):
        for a0, b0 in seeds:
            for da, a in _snap_candidates(a0):
                bseeds = [b0, pts[0][1] - a * pts[0][0]]
                for bs in bseeds:
                    for db, b in _snap_candidates(bs):
                        if fits(a, b, tol_out):
                            cand = (da + db, a, b)
                            if best is None or cand[0] < best[0]:
                                best = cand
                            break
            if best is not None:
                break
        if best is not None:
            break
    if best is None:
        return None
    _, a, b = best
    if a == 0:
        return None  # constant, handled elsewhere
    # output formatting
    outs = [p[2] for p in pts]
    if fmt in ('csv', 'tsv'):
        fmts = []
        if all(re.match(r'^\s*[+-]?\d+\s*$', o) for o in outs):
            fmts.append('int')
        fmts.append('float')
        decs = set(decimals_of(o) for o in outs)
        if len(decs) == 1:
            d = decs.pop()
            if d is not None and d >= 1:
                fmts.append('fixed:%d' % d)
        if 'int' not in fmts:
            fmts.append('int')
    else:
        if all(isinstance(o, int) and not isinstance(o, bool) for o in outs):
            fmts = ['json_int', 'json_float']
        else:
            fmts = ['json_float', 'json_int']
    rounds = [None, dmax] if dmax is not None else [None]
    for rnd in rounds:
        for f in fmts:
            spec = {'op': 'linear', 'src': src, 'a': a, 'b': b, 'round': rnd, 'fmt': f}
            if check_col(spec, pairs):
                return spec
    return None


def fit_affix(src, pairs):
    vals = [(r.get(src), ov) for r, ov in pairs]
    if any(not isinstance(ov, str) for _, ov in vals):
        return None
    if any(v is None for v, _ in vals):
        return None
    for fns in [[]] + FNS_LIST:
        first = None
        for v, ov in vals:
            s = RT['_to_str'](apply_fns(v, fns))
            if s:
                first = (s, ov)
                break
        if first is None:
            continue
        s, ov = first
        start = ov.find(s)
        while start != -1:
            pre, suf = ov[:start], ov[start + len(s):]
            if pre or suf:
                spec = {'op': 'affix', 'src': src, 'fns': fns, 'prefix': pre, 'suffix': suf}
                if check_col(spec, pairs):
                    return spec
            start = ov.find(s, start + 1)
    return None


def fit_split(src, pairs, fmt):
    vals = [(r.get(src), ov) for r, ov in pairs]
    if not any(isinstance(v, str) for v, _ in vals):
        return None
    missing_opts = ['', None] if fmt in ('csv', 'tsv') else [None, '']
    for fns in [[]] + FNS_LIST[:3]:
        for sep in SPLIT_SEPS:
            strs = [RT['_to_str'](apply_fns(v, fns)) for v, _ in vals if v is not None]
            if not any(sep in s for s in strs):
                continue
            maxp = max(len(s.split(sep)) for s in strs)
            for idx in list(range(maxp)) + [-1]:
                for strip in (False, True):
                    for miss in missing_opts:
                        spec = {'op': 'split', 'src': src, 'fns': fns, 'sep': sep,
                                'index': idx, 'strip': strip, 'missing': miss}
                        if check_col(spec, pairs):
                            return spec
    return None


def fit_concat(in_cols, pairs):
    if not pairs or any(not isinstance(ov, str) for _, ov in pairs):
        return None
    to_str = RT['_to_str']
    row0, ov0 = pairs[0]
    for c1 in in_cols:
        for c2 in in_cols:
            if c1 == c2:
                continue
            for f1 in [[]] + FNS_LIST[:3]:
                a = to_str(apply_fns(row0.get(c1), f1))
                if not a:
                    continue
                pos = ov0.find(a)
                if pos == -1:
                    continue
                for f2 in [[]] + FNS_LIST[:3]:
                    b = to_str(apply_fns(row0.get(c2), f2))
                    if not b:
                        continue
                    end = ov0.rfind(b)
                    if end == -1 or end < pos + len(a):
                        continue
                    spec = {'op': 'concat', 'srcs': [c1, c2], 'fns': [f1, f2],
                            'prefix': ov0[:pos], 'sep': ov0[pos + len(a):end],
                            'suffix': ov0[end + len(b):]}
                    if check_col(spec, pairs):
                        return spec
    return None


def const_value(pairs):
    if not pairs:
        return None, False
    v0 = pairs[0][1]
    for _, ov in pairs:
        if not same(ov, v0) or type(ov) is not type(v0):
            return v0, False
    return v0, True


def infer_column(oc, pairs, in_cols, absent, fmt):
    in_set = set(in_cols)
    if oc in in_set:
        for fn in (lambda: fit_copy(oc, pairs), lambda: fit_fns(oc, pairs),
                   lambda: fit_linear(oc, pairs, fmt), lambda: fit_affix(oc, pairs),
                   lambda: fit_split(oc, pairs, fmt)):
            r = fn()
            if r:
                return r
    if not pairs:
        return {'op': 'copy', 'src': oc} if oc in in_set else {'op': 'const', 'value': None}
    absent_l = [c for c in in_cols if c in absent and c != oc]
    present_l = [c for c in in_cols if c not in absent and c != oc]
    ordered = absent_l + present_l
    for c in absent_l:
        r = fit_copy(c, pairs)
        if r:
            return r
    cv, is_const = const_value(pairs)
    if is_const and len(pairs) >= 2:
        return {'op': 'const', 'value': cv}
    for c in present_l:
        r = fit_copy(c, pairs)
        if r:
            return r
    for fitter in (lambda c: fit_fns(c, pairs), lambda c: fit_linear(c, pairs, fmt),
                   lambda c: fit_affix(c, pairs), lambda c: fit_split(c, pairs, fmt)):
        for c in ordered:
            r = fitter(c)
            if r:
                return r
    r = fit_concat(in_cols, pairs)
    if r:
        return r
    if is_const:
        return {'op': 'const', 'value': cv}
    if oc in in_set:
        return {'op': 'copy', 'src': oc}
    return {'op': 'const', 'value': cv}


# ---------------------------------------------------------------------------
# filter inference
# ---------------------------------------------------------------------------


def _dec(x):
    return Decimal(repr(float(x)))


def roundest(lo, hi):
    """Roundest number within [lo, hi] (lo < hi)."""
    dlo, dhi = _dec(lo), _dec(hi)
    mid = (dlo + dhi) / 2
    for k in range(16, -12, -1):
        for step in (Decimal(10) ** k, Decimal(5) * Decimal(10) ** (k - 1)):
            m_lo = (dlo / step).to_integral_value(rounding=ROUND_CEILING)
            m_hi = (dhi / step).to_integral_value(rounding=ROUND_FLOOR)
            if m_lo <= m_hi:
                if m_hi - m_lo > 1000:
                    continue
                best = None
                m = m_lo
                while m <= m_hi:
                    v = m * step
                    key = (abs(v - mid), v)
                    if best is None or key < best[0]:
                        best = (key, v)
                    m += 1
                v = best[1]
                if v == v.to_integral_value():
                    return int(v)
                return float(v)
    return float(lo)


def _num_value(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return int(v)
    return v


class MaskIndex(object):
    """Fast bitmask evaluation of filter expressions over the sample rows."""

    def __init__(self, rows, cols):
        import bisect
        self._bisect = bisect
        self.n = len(rows)
        self.ALL = (1 << self.n) - 1
        self.cols = {}
        for c in cols:
            eq = {}
            nums = {}
            for i, r in enumerate(rows):
                v = r.get(c)
                k = canon(v)
                eq[k] = eq.get(k, 0) | (1 << i)
                if is_num(v):
                    x = float(to_num(v))
                    nums[x] = nums.get(x, 0) | (1 << i)
            sv = sorted(nums)
            masks = [nums[x] for x in sv]
            suffix = [0] * (len(sv) + 1)
            for i in range(len(sv) - 1, -1, -1):
                suffix[i] = suffix[i + 1] | masks[i]
            self.cols[c] = (eq, sv, suffix)

    def atom(self, a):
        info = self.cols.get(a['col'])
        if info is None:
            eq, sv, suffix = {}, [], [0]
        else:
            eq, sv, suffix = info
        op, v = a['op'], a['value']
        if op == '==':
            return eq.get(canon(v), 0)
        if op == '!=':
            return self.ALL & ~eq.get(canon(v), 0)
        allnum = suffix[0]
        bl, br = self._bisect.bisect_left, self._bisect.bisect_right
        if op == '>=':
            return suffix[bl(sv, v)]
        if op == '>':
            return suffix[br(sv, v)]
        if op == '<':
            return allnum & ~suffix[bl(sv, v)]
        if op == '<=':
            return allnum & ~suffix[br(sv, v)]
        return 0

    def expr(self, e):
        if e is None:
            return self.ALL
        if 'and' in e:
            m = self.ALL
            for x in e['and']:
                m &= self.expr(x)
            return m
        if 'or' in e:
            m = 0
            for x in e['or']:
                m |= self.expr(x)
            return m
        if 'not' in e:
            return self.ALL & ~self.expr(e['not'])
        if 'const' in e:
            return self.ALL if e['const'] else 0
        return self.atom(e)


def build_atoms(rows, cols, fmt, mi):
    """Return list of (cost, order, atom, mask, kind, col_index, low_card)."""
    atoms = []
    n = len(rows)
    order = 0
    for ci, c in enumerate(cols):
        vals = [r.get(c) for r in rows]
        distinct = []
        seen = set()
        for v in vals:
            k = canon(v)
            if k not in seen:
                seen.add(k)
                distinct.append(v)
        nonempty = [v for v in vals if v is not None and v != '']
        numeric_col = bool(nonempty) and all(is_num(v) for v in nonempty)
        low_card = len(distinct) <= max(2, n // 2)
        eq_cost = 1.5 if (numeric_col and not low_card) else 1.0
        if n >= 3 and len(distinct) == n:
            eq_cost += 0.5  # identifier-like column: equality is a poor explanation
        for v in distinct:
            for op, cost in (('==', eq_cost), ('!=', eq_cost + 0.25)):
                atom = {'col': c, 'op': op, 'value': v}
                atoms.append((cost, order, atom, mi.atom(atom), op, ci, low_card))
                order += 1
        nums = mi.cols[c][1]
        if len(nums) >= 2:
            for gi in range(len(nums) - 1):
                lo, hi = nums[gi], nums[gi + 1]
                r = roundest(lo, hi)
                up_op = '>' if r == lo else '>='
                dn_op = '<=' if r == lo else '<'
                for op in (up_op, dn_op):
                    atom = {'col': c, 'op': op, 'value': _num_value(r)}
                    atoms.append((1.0, order, atom, mi.atom(atom), 'thr', ci, low_card))
                    order += 1
    return atoms


def popcount(x):
    return bin(x).count('1')


def _atoms_of(e, acc):
    if e is None:
        return acc
    for k in ('and', 'or'):
        if k in e:
            for x in e[k]:
                _atoms_of(x, acc)
            return acc
    if 'not' in e:
        return _atoms_of(e['not'], acc)
    if 'col' in e:
        acc.append(e)
    return acc


def refine_thresholds(expr, rows, K, mi):
    """Widen each threshold to the full range consistent with the sample and
    pick the roundest value inside that range."""
    if expr is None:
        return expr
    expr = json.loads(json.dumps(expr))

    target = {'e': expr}

    def consistent():
        return mi.expr(target['e']) == K

    for atom in _atoms_of(expr, []):
        op = atom['op']
        if op not in ('<', '<=', '>', '>='):
            continue
        orig = (op, atom['value'])
        up = op in ('>', '>=')
        # an atom that alone explains the sample is refined on its own, so a
        # redundant conjunct cannot be widened into a no-op
        target['e'] = atom if mi.atom(atom) == K else expr
        vals = mi.cols[atom['col']][1]
        good = []
        for gi in range(len(vals) - 1):
            atom['op'] = '>' if up else '<='
            atom['value'] = vals[gi]
            if consistent():
                good.append(gi)
        atom['op'], atom['value'] = orig
        if not good:
            continue
        # contiguous block containing the original cut
        ov = float(orig[1])
        cur = None
        for gi in good:
            if vals[gi] <= ov <= vals[gi + 1]:
                cur = gi
                break
        if cur is None:
            continue
        lo_i = hi_i = cur
        gs = set(good)
        while lo_i - 1 in gs:
            lo_i -= 1
        while hi_i + 1 in gs:
            hi_i += 1
        r = roundest(vals[lo_i], vals[hi_i + 1])
        for cand in (('>=', '>') if up else ('<', '<=')):
            atom['op'] = cand
            atom['value'] = _num_value(r)
            if consistent():
                break
        else:
            atom['op'], atom['value'] = orig
    return expr


def infer_filter(rows, cols, kept, fmt):
    K = 0
    for i in kept:
        K |= 1 << i
    mi = MaskIndex(rows, cols)
    expr = _infer_filter(rows, cols, kept, fmt, mi)
    expr = refine_thresholds(expr, rows, K, mi)
    # safety: the generated runtime must agree with the mask evaluation
    m = mi.expr(expr)
    for i, r in enumerate(rows):
        if bool(eval_expr(expr, r)) != bool(m >> i & 1):
            sys.stderr.write('warning: filter mask mismatch on sample row %d\n' % i)
            break
    return expr


def _infer_filter(rows, cols, kept, fmt, mi):
    n = len(rows)
    ALL = (1 << n) - 1
    K = 0
    for i in kept:
        K |= 1 << i
    if K == ALL:
        return None
    if K == 0:
        return {'const': False}
    raw_atoms = build_atoms(rows, cols, fmt, mi)
    # dedupe by mask, keeping the cheapest (then earliest) atom
    by_mask = {}
    for a in raw_atoms:
        if a[3] == 0 or a[3] == ALL:
            continue
        cur = by_mask.get(a[3])
        if cur is None or (a[0], a[1]) < (cur[0], cur[1]):
            by_mask[a[3]] = a
    pool = sorted(by_mask.values(), key=lambda a: a[1])

    def key(atoms_):
        return (sum(a[0] for a in atoms_), [a[1] for a in atoms_])

    def mk_and(atoms_):
        atoms_ = sorted(atoms_, key=lambda a: a[1])
        if len(atoms_) == 1:
            return atoms_[0][2]
        return {'and': [a[2] for a in atoms_]}

    def mk_or(atoms_):
        atoms_ = sorted(atoms_, key=lambda a: a[1])
        if len(atoms_) == 1:
            return atoms_[0][2]
        return {'or': [a[2] for a in atoms_]}

    sup = [a for a in pool if a[3] & K == K]      # true on every kept row
    sub = [a for a in pool if a[3] & ~K == 0]     # true only on kept rows

    result = None
    conj_atoms = None
    # size 1
    singles = [a for a in pool if a[3] == K]
    if singles:
        best = min(singles, key=lambda a: (a[0], a[1]))
        conj_atoms = [best]
    # size 2
    if conj_atoms is None:
        cands = []
        for i in range(len(sup)):
            for j in range(i + 1, len(sup)):
                if sup[i][3] & sup[j][3] == K:
                    cands.append(('and', [sup[i], sup[j]]))
        for i in range(len(sub)):
            for j in range(i + 1, len(sub)):
                if sub[i][3] | sub[j][3] == K:
                    cands.append(('or', [sub[i], sub[j]]))
        if cands:
            kind, ats = min(cands, key=lambda c: key(c[1]))
            if kind == 'and':
                conj_atoms = ats
            else:
                result = mk_or(ats)
    # size 3
    if conj_atoms is None and result is None:
        cands = []
        LIM = 120
        S, T = sup[:LIM], sub[:LIM]
        for i in range(len(S)):
            for j in range(i + 1, len(S)):
                mij = S[i][3] & S[j][3]
                for k in range(j + 1, len(S)):
                    if mij & S[k][3] == K:
                        cands.append(('and', [S[i], S[j], S[k]]))
        for i in range(len(T)):
            for j in range(i + 1, len(T)):
                mij = T[i][3] | T[j][3]
                for k in range(j + 1, len(T)):
                    if mij | T[k][3] == K:
                        cands.append(('or', [T[i], T[j], T[k]]))
        # (A and B) or C
        for c in T:
            need = K & ~c[3]
            P = [a for a in pool if a[3] & need == need][:LIM]
            for i in range(len(P)):
                for j in range(i + 1, len(P)):
                    m = P[i][3] & P[j][3]
                    if m & ~K == 0 and (m | c[3]) == K:
                        cands.append(('aoc', [P[i], P[j], c]))
        # (A or B) and C
        for c in S:
            P = [a for a in pool if a[3] & c[3] & ~K == 0][:LIM]
            for i in range(len(P)):
                for j in range(i + 1, len(P)):
                    if (P[i][3] | P[j][3]) & c[3] == K:
                        cands.append(('oac', [P[i], P[j], c]))
        if cands:
            kind, ats = min(cands, key=lambda c: key(c[1]))
            if kind == 'and':
                conj_atoms = ats
            elif kind == 'or':
                result = mk_or(ats)
            elif kind == 'aoc':
                result = {'or': [mk_and(ats[:2]), ats[2][2]]}
            else:
                result = {'and': [mk_or(ats[:2]), ats[2][2]]}
    if conj_atoms is not None:
        # Augment with other atoms that explain the data equally well, and
        # low-cardinality equality conditions shared by every kept row.
        chosen = list(conj_atoms)
        chosen_ids = set(a[1] for a in chosen)
        chosen_cols = set(a[5] for a in chosen)
        for a in raw_atoms:
            if a[1] in chosen_ids or a[4] == '!=':
                continue
            if a[3] & K != K:
                continue
            if a[4] == '==' and not a[6]:
                continue
            exact = a[3] == K and len(conj_atoms) == 1
            if exact or (a[4] == '==' and a[6] and a[3] != ALL):
                if a[5] in chosen_cols and not exact:
                    continue
                if a[5] in chosen_cols and any(c[5] == a[5] for c in chosen):
                    continue
                chosen.append(a)
                chosen_ids.add(a[1])
                chosen_cols.add(a[5])
        return mk_and(chosen)
    if result is not None:
        return result
    # greedy DNF fallback
    terms = []
    R = K
    guard = 0
    while R and guard < 64:
        guard += 1
        best = None
        for a in sub:
            g = popcount(a[3] & R)
            if g and (best is None or (g, -a[0]) > (best[0], -best[1])):
                best = (g, a[0], [a])
        if best is None or best[0] < popcount(R):
            for i in range(len(pool)):
                if not pool[i][3] & R:
                    continue
                for j in range(i + 1, len(pool)):
                    m = pool[i][3] & pool[j][3]
                    if m & ~K or not m & R:
                        continue
                    g = popcount(m & R)
                    c = pool[i][0] + pool[j][0]
                    if best is None or (g, -c) > (best[0], -best[1]):
                        best = (g, c, [pool[i], pool[j]])
        if best is None:
            break
        terms.append(mk_and(best[2]))
        m = ALL
        for a in best[2]:
            m &= a[3]
        R &= ~m
    if not terms:
        return None
    return terms[0] if len(terms) == 1 else {'or': terms}


# ---------------------------------------------------------------------------
# main inference
# ---------------------------------------------------------------------------


def infer(sample_dir):
    found = None
    for ext in EXTS:
        ip = os.path.join(sample_dir, 'input.' + ext)
        op = os.path.join(sample_dir, 'output.' + ext)
        if os.path.isfile(ip) and os.path.isfile(op):
            found = (ext, ip, op)
            break
    if found is None:
        raise SystemExit('error: sample dir must contain input.{ext} and output.{ext} '
                         'with ext in csv, tsv, jsonl, json')
    fmt, ip, op = found
    in_cols, inp = load_file(ip, fmt)
    out_cols, out = load_file(op, fmt)
    mapping = align(inp, out, in_cols, out_cols)
    absent = set(c for c in in_cols if c not in set(out_cols))
    columns = []
    for oc in out_cols:
        pairs = [(inp[mapping[j]], out[j].get(oc)) for j in range(len(mapping))]
        spec = infer_column(oc, pairs, in_cols, absent, fmt)
        spec = dict([('name', oc)] + list(spec.items()))
        columns.append(spec)
    flt = infer_filter(inp, in_cols, mapping, fmt)
    return {
        'version': 1,
        'format': fmt,
        'input_columns': in_cols,
        'filter': flt,
        'columns': columns,
    }


def render(template_name, spec):
    spec_json = json.dumps(spec, ensure_ascii=True, sort_keys=False, separators=(',', ':'))
    spec_hash = hashlib.sha256(spec_json.encode('utf-8')).hexdigest()
    with open(os.path.join(TEMPLATE_DIR, template_name), 'r', encoding='utf-8') as f:
        src = f.read()
    if template_name.endswith('.py'):
        src = src.replace('__SPEC_JSON__', repr(spec_json))
        src = src.replace('__SPEC_HASH__', repr(spec_hash))
    else:
        src = src.replace('__SPEC_JSON__', spec_json)
        src = src.replace('__SPEC_HASH__', json.dumps(spec_hash))
    return src


def write_file(path, content):
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(content)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('module_name')
    ap.add_argument('--output', required=True)
    ap.add_argument('--sample', required=True)
    lang = ap.add_mutually_exclusive_group(required=True)
    lang.add_argument('--python', action='store_true')
    lang.add_argument('--javascript', action='store_true')
    args = ap.parse_args(argv)

    name = args.module_name
    if not name or '/' in name or '\\' in name:
        ap.error('invalid module name')
    spec = infer(args.sample)
    os.makedirs(args.output, exist_ok=True)
    if args.python:
        pkg = os.path.join(args.output, name)
        os.makedirs(pkg, exist_ok=True)
        write_file(os.path.join(pkg, 'core.py'), render('runtime.py', spec))
        write_file(os.path.join(pkg, '__init__.py'),
                   '# Generated by dynamic_buffer.py\n'
                   'from .core import DynamicPreprocessor\n\n'
                   "__all__ = ['DynamicPreprocessor']\n")
    else:
        src = render('runtime.js', spec)
        pkg = os.path.join(args.output, name)
        os.makedirs(pkg, exist_ok=True)
        write_file(os.path.join(pkg, 'index.js'), src)
        write_file(os.path.join(pkg, 'package.json'),
                   json.dumps({'name': name, 'version': '1.0.0', 'main': 'index.js',
                               'private': True}, indent=2) + '\n')
        write_file(os.path.join(args.output, name + '.js'), src)
    return 0


if __name__ == '__main__':
    sys.exit(main())
