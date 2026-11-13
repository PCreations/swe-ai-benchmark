#!/usr/bin/env python3
"""dynamic_buffer.py -- infer a row transformation from a sample and generate
a streaming ``DynamicPreprocessor`` module (Python package or Node.js module).

Usage:
    python dynamic_buffer.py <module_name> --output <dir> --sample <dir>
        (--python | --javascript | --cpp | --rust)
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

    # Anchors: an output column whose values identify input rows through a
    # unique-valued input column, in increasing order (e.g. an id column).
    anchors = []
    for ic in in_cols:
        index = {}
        dup = False
        for i, r in enumerate(inp):
            k = canon(r.get(ic))
            if k in index or k == ('z',) or k == ('s', ''):
                dup = True
                break
            index[k] = i
        if dup:
            continue
        for oc in out_cols:
            res = []
            for o in out:
                i = index.get(canon(o.get(oc)))
                if i is None or (res and i <= res[-1]):
                    res = None
                    break
                res.append(i)
            if res is not None:
                tot = sum(score(i, j) for j, i in enumerate(res))
                anchors.append(((0 if oc == ic else 1), -tot, res))
    if anchors:
        anchors.sort(key=lambda a: (a[0], a[1]))
        return anchors[0][2]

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


def build_atoms(rows, cols, fmt, mi, penalty=None):
    penalty = penalty or {}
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
        extra = penalty.get(c, 0.0)
        eq_cost += extra
        seq = [float(to_num(v)) for v in vals if is_num(v)]
        mono = len(seq) >= 3 and len(seq) == len(nonempty) and (
            all(seq[k] < seq[k + 1] for k in range(len(seq) - 1)) or
            all(seq[k] > seq[k + 1] for k in range(len(seq) - 1)))
        thr_cost = 1.0 + extra + (0.75 if mono else 0.0)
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
                    atoms.append((thr_cost, order, atom, mi.atom(atom), 'thr', ci, low_card))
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


def infer_filter(rows, cols, kept, fmt, penalty=None, info=None, max_size=None):
    K = 0
    for i in kept:
        K |= 1 << i
    mi = MaskIndex(rows, cols)
    st = {}
    st['max_size'] = max_size
    expr = _infer_filter(rows, cols, kept, fmt, mi, penalty or {}, st)
    if info is not None:
        info['cost'] = st.get('cost', float('inf'))
        info['exact'] = None
    expr = refine_thresholds(expr, rows, K, mi)
    # safety: the generated runtime must agree with the mask evaluation
    m = mi.expr(expr)
    for i, r in enumerate(rows):
        if bool(eval_expr(expr, r)) != bool(m >> i & 1):
            sys.stderr.write('warning: filter mask mismatch on sample row %d\n' % i)
            break
    if info is not None:
        info['exact'] = (m == K)
    return expr


def _infer_filter(rows, cols, kept, fmt, mi, penalty, st):
    n = len(rows)
    ALL = (1 << n) - 1
    K = 0
    for i in kept:
        K |= 1 << i
    st['cost'] = 0.0
    if K == ALL:
        return None
    if K == 0:
        return {'const': False}
    raw_atoms = build_atoms(rows, cols, fmt, mi, penalty)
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
        st['cost'] = best[0]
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
            st['cost'] = key(ats)[0]
            if kind == 'and':
                conj_atoms = ats
            else:
                result = mk_or(ats)
    if conj_atoms is None and result is None and st.get('max_size') == 2:
        st['cost'] = float('inf')
        return None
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
            st['cost'] = key(ats)[0]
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
            if a[1] in chosen_ids or a[4] == '!=' or cols[a[5]] in penalty:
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
    st['cost'] = float('inf')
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
# neighbor / cross-column pseudo columns
# ---------------------------------------------------------------------------

PSEUDO_PENALTY = {'p': 0.3, 'n': 0.3, 'ep': 0.3, 'en': 0.3, 'eq': 0.3}
PK = RT['_PK']


def pseudo_defs(cols, kinds, cross=False):
    defs = []
    for k in kinds:
        for c in cols:
            defs.append({'name': '\u0001%s:%s' % (k, c), 'k': k, 'a': c})
    if cross and len(cols) <= 16:
        for i in range(len(cols)):
            for j in range(i + 1, len(cols)):
                defs.append({'name': '\u0001eq:%s\u0001%s' % (cols[i], cols[j]), 'k': 'eq',
                             'a': cols[i], 'b': cols[j]})
    return defs


def expr_cols(e, acc):
    if e is None or not isinstance(e, dict):
        return acc
    for k in ('and', 'or'):
        if k in e:
            for x in e[k]:
                expr_cols(x, acc)
            return acc
    if 'not' in e:
        return expr_cols(e['not'], acc)
    if 'edge' in e:
        return expr_cols(e['e'], acc)
    if 'col' in e:
        acc.add(e['col'])
    return acc


def _neighbor_filter(rows, in_cols, kept, fmt, max_size=None):
    """Filter over the current row plus its previous / next row in `rows`."""
    n = len(rows)
    defs = pseudo_defs(in_cols, ['p', 'n', 'ep', 'en'], cross=True)
    aug = [RT['_aug'](rows[i], rows[i - 1] if i else None, rows[i + 1] if i + 1 < n else None,
                      defs) for i in range(n)]
    names = [d['name'] for d in defs]
    penalty = dict((d['name'], PSEUDO_PENALTY[d['k']]) for d in defs)
    info = {}
    expr = infer_filter(aug, in_cols + names, kept, fmt, penalty=penalty, info=info,
                        max_size=max_size)
    used = expr_cols(expr, set())
    return expr, [d for d in defs if d['name'] in used], info


def infer_row_filter(inp, in_cols, mapping, fmt):
    """Returns (prefilter, filter, pseudo_defs).  `prefilter` is a per-row
    filter applied first; `filter` may also look at the neighbors (previous /
    next row) within the stream of rows that passed the prefilter."""
    n = len(inp)
    plain_info = {}
    plain = infer_filter(inp, in_cols, mapping, fmt, info=plain_info)
    if len(mapping) == n or n < 2:
        return None, plain, []
    expr, used, info = _neighbor_filter(inp, in_cols, mapping, fmt)
    if not used:
        return None, expr, []
    if plain_info.get('exact') and plain_info.get('cost', 99) <= 2.0:
        return None, plain, []
    best = None
    if info.get('exact'):
        best = (info['cost'], None, expr, used)
    elif plain_info.get('exact'):
        return None, plain, []
    # two-stage: a simple per-row prefilter, then a neighbor filter over the
    # surviving rows
    K = 0
    for i in mapping:
        K |= 1 << i
    ALL = (1 << n) - 1
    mi = MaskIndex(inp, in_cols)
    by_mask = {}
    for a in build_atoms(inp, in_cols, fmt, mi):
        if a[3] & K != K or a[3] == ALL:
            continue
        cur = by_mask.get(a[3])
        if cur is None or (a[0], a[1]) < (cur[0], cur[1]):
            by_mask[a[3]] = a
    vals = list(by_mask.values())
    tight = sorted(vals, key=lambda a: (popcount(a[3]), a[0], a[1]))[:12]
    cheap = sorted(vals, key=lambda a: (a[0], a[1]))[:6]
    cands = []
    for a in tight + cheap:
        if a not in cands:
            cands.append(a)
    for a in cands:
        sub_idx = [i for i in range(n) if a[3] >> i & 1]
        pos = dict((i, k) for k, i in enumerate(sub_idx))
        sub_kept = [pos[i] for i in mapping]
        e2, u2, inf2 = _neighbor_filter([inp[i] for i in sub_idx], in_cols, sub_kept, fmt,
                                        max_size=2)
        if not inf2.get('exact') or not u2:
            continue
        cost = a[0] + inf2['cost']
        if best is None or cost < best[0] - 1e-9:
            best = (cost, a[2], e2, u2)
    if best is None:
        if info.get('cost', 99) >= plain_info.get('cost', 99):
            return None, plain, []
        return None, expr, used
    return best[1], best[2], best[3]


# ---------------------------------------------------------------------------
# stateful column inference
# ---------------------------------------------------------------------------


def _short_num(x):
    d = num_decimals(x)
    return d is not None and d <= 6


def quick_linear(pts, partial=False):
    """Cheap pre-check: do the (S, y) points lie on a non-constant line?
    With partial=True (a prefix of the points), an undetermined line passes."""
    xs = []
    ys = []
    dmax = 0
    for s, y in pts:
        if not is_num(y) or isinstance(s, bool):
            return False
        xs.append(float(s))
        ys.append(float(to_num(y)))
        d = num_decimals(y)
        if d is not None:
            dmax = max(dmax, d)
    i0 = 0
    j0 = None
    for j in range(1, len(xs)):
        if xs[j] != xs[i0]:
            j0 = j
            break
    if j0 is None:
        return partial and all(y == ys[0] for y in ys)
    a = (ys[j0] - ys[i0]) / (xs[j0] - xs[i0])
    if a == 0:
        return partial and all(y == ys[0] for y in ys)
    b = ys[i0] - a * xs[i0]
    tol = 0.5 * 10 ** (-dmax) + 1e-9
    for x, y in zip(xs, ys):
        if abs(a * x + b - y) > 2 * tol + 1e-9 * max(1.0, abs(y)):
            return False
    return True


def fit_post(raws, ys, fmt):
    """Fit output = a * raw + b (with formatting); raw None -> fixed null value."""
    nulls = [y for s, y in zip(raws, ys) if s is None]
    nv = None if fmt in ('json', 'jsonl') else ''
    if nulls:
        nv = nulls[0]
        for y in nulls:
            if not same(y, nv) or type(y) is not type(nv):
                return None
    pts = [(s, y) for s, y in zip(raws, ys) if s is not None]
    if len(pts) < 3 or not quick_linear(pts):
        return None
    post = fit_linear('__v', [({'__v': s}, y) for s, y in pts], fmt)
    if post is None or not (_short_num(post['a']) and _short_num(post['b'])):
        return None
    return post, nv


class Scope(object):
    def __init__(self, name, rows, obs, ys, defs, in_cols, fmt):
        self.name = name
        self.rows = rows
        self.obs = obs
        self.ys = ys
        self.fmt = fmt
        self.ctx = []
        prev = None
        for r in rows:
            c = RT['_aug'](r, prev, None, defs)
            c[PK] = prev
            self.ctx.append(c)
            prev = r
        self.cols = in_cols + [d['name'] for d in defs]
        self.mi = MaskIndex(self.ctx, self.cols)
        self.penalty = dict((d['name'], PSEUDO_PENALTY[d['k']]) for d in defs)
        n = len(rows)
        self.ALL = (1 << n) - 1
        raw = build_atoms(self.ctx, self.cols, fmt, self.mi, self.penalty)
        by_mask = {}
        for a in raw:
            if a[3] == 0 or a[3] == self.ALL:
                continue
            cur = by_mask.get(a[3])
            if cur is None or (a[0], a[1]) < (cur[0], cur[1]):
                by_mask[a[3]] = a
        self.pool = sorted(by_mask.values(), key=lambda a: (a[0], a[1]))
        self.cur_pool = [a for a in self.pool if self.cols[a[5]] not in self.penalty]

    def simulate(self, c, limit=None):
        st = RT['_new_state'](c)
        step = RT['_step']
        ctxs = self.ctx if limit is None else self.ctx[:limit]
        out = [step(c, st, ctx) for ctx in ctxs]
        return [out[i] for i in self.obs if i < len(out)]

    def prefix_ok(self, c, limit=16):
        if len(self.ctx) <= limit * 2:
            return True
        raws = self.simulate(c, limit)
        ys = self.ys[:len(raws)]
        nulls = [y for r, y in zip(raws, ys) if r is None]
        if nulls and any(not same(y, nulls[0]) for y in nulls):
            return False
        pts = [(r, y) for r, y in zip(raws, ys) if r is not None]
        return quick_linear(pts, partial=True) if pts else True

    def try_spec(self, c, strict=False):
        if not self.prefix_ok(c):
            return None
        raws = self.simulate(c)
        r = fit_post(raws, self.ys, self.fmt)
        if r is None:
            return None
        if strict and not (r[0]['a'] == 1 and (r[0]['b'] == 0 or c['kind'] == 'count')):
            return None
        spec = dict(c)
        spec['post'], spec['null'] = r
        # final verification through the runtime's own finishing step
        for raw, y in zip(self.simulate(spec), self.ys):
            if not same(RT['_finish'](spec, raw), y):
                return None
        return spec


def refine_atom_in(holder, key, scope, test):
    """Widen a threshold atom (holder[key]) to the full consistent range and
    move it to the roundest value."""
    atom = holder[key]
    if not isinstance(atom, dict) or atom.get('op') not in ('<', '<=', '>', '>='):
        return
    vals = scope.mi.cols[atom['col']][1]
    up = atom['op'] in ('>', '>=')
    orig = dict(atom)
    good = []
    for gi in range(len(vals) - 1):
        holder[key] = dict(orig, op='>' if up else '<=', value=vals[gi])
        if test():
            good.append(gi)
    holder[key] = orig
    ov = float(orig['value'])
    cur = None
    for gi in good:
        if vals[gi] <= ov <= vals[gi + 1]:
            cur = gi
            break
    if cur is None:
        return
    gs = set(good)
    lo = hi = cur
    while lo - 1 in gs:
        lo -= 1
    while hi + 1 in gs:
        hi += 1
    r = roundest(vals[lo], vals[hi + 1])
    for cand in (('>=', '>') if up else ('<', '<=')):
        holder[key] = dict(orig, op=cand, value=_num_value(r))
        if test():
            return
    holder[key] = orig


def _counter_candidates(scope, in_cols):
    yield {'kind': 'count', 'cond': {'const': True}}, None
    for a in scope.cur_pool:
        yield {'kind': 'count', 'cond': a[2]}, ('cond',)
    for c in in_cols:
        yield {'kind': 'count', 'cond': {'chg': c}}, None
    for k in ('rise', 'flip', 'fall'):
        for a in scope.cur_pool:
            yield {'kind': 'count', 'cond': {'edge': k, 'e': a[2]}}, ('cond', 'e')


def _agg_candidates(scope, num_cols):
    n = len(scope.rows)
    for fn in ('sum',):
        for c in num_cols:
            yield {'kind': 'agg', 'fn': fn, 'src': c, 'window': None}
    for fn in ('mean', 'max', 'min'):
        for c in num_cols:
            yield {'kind': 'agg', 'fn': fn, 'src': c, 'window': None}
    for W in range(2, min(64, n) + 1):
        for fn in ('sum', 'mean', 'max', 'min'):
            for partial in (True, False):
                if not partial and W >= n:
                    continue
                for c in num_cols:
                    yield {'kind': 'agg', 'fn': fn, 'src': c, 'window': W, 'partial': partial}
    for W in (1, 2, 3):
        if W >= n - 1:
            break
        for fn in ('diff', 'lag'):
            for c in num_cols:
                yield {'kind': 'agg', 'fn': fn, 'src': c, 'window': W}


def infer_wcount(scope):
    """Count of rows satisfying a predicate within the last W rows."""
    n = len(scope.rows)
    if scope.obs != list(range(n)) or n < 4:
        return None
    ys = []
    for y in scope.ys:
        if not is_num(y):
            return None
        v = float(to_num(y))
        if v != int(v):
            return None
        ys.append(int(v))
    by_mask = {}
    for a in scope.cur_pool:
        by_mask.setdefault(a[3], a)
    for W in range(2, min(64, n - 1) + 1):
        for partial in (True,):
            P = []
            ok = True
            for i in range(n):
                p = ys[i] - (ys[i - 1] if i else 0) + (P[i - W] if i - W >= 0 else 0)
                if p not in (0, 1):
                    ok = False
                    break
                P.append(p)
            if not ok:
                continue
            m = 0
            for i, p in enumerate(P):
                if p:
                    m |= 1 << i
            a = by_mask.get(m)
            if a is None:
                continue
            c = {'kind': 'wcount', 'cond': a[2], 'window': W, 'partial': partial}
            spec = scope.try_spec(c)
            if spec is not None:
                return spec
    return None


def find_pred(scope, must1, must0, test):
    """Cheapest expression true on every row of must1, false on every row of must0."""
    pool = scope.pool
    ok = [a for a in pool if a[3] & must1 == must1 and a[3] & must0 == 0]
    expr = None
    if ok:
        expr = min(ok, key=lambda a: (a[0], a[1]))[2]
    else:
        best = None
        sup = [a for a in pool if a[3] & must1 == must1][:150]
        sub = [a for a in pool if a[3] & must0 == 0][:150]
        for i in range(len(sup)):
            for j in range(i + 1, len(sup)):
                if sup[i][3] & sup[j][3] & must0 == 0:
                    k = (sup[i][0] + sup[j][0], sup[i][1], sup[j][1])
                    if best is None or k < best[0]:
                        best = (k, {'and': [sup[i][2], sup[j][2]]})
        for i in range(len(sub)):
            for j in range(i + 1, len(sub)):
                if (sub[i][3] | sub[j][3]) & must1 == must1:
                    k = (sub[i][0] + sub[j][0], sub[i][1], sub[j][1])
                    if best is None or k < best[0]:
                        best = (k, {'or': [sub[i][2], sub[j][2]]})
        if best is None:
            return None
        expr = best[1]
    holder = {'e': expr}
    if 'col' in expr:
        refine_atom_in(holder, 'e', scope, lambda: test(holder['e']))
    else:
        key = 'and' if 'and' in expr else 'or'
        lst = expr[key]
        for idx in range(len(lst)):
            refine_atom_in(lst, idx, scope, lambda: test(holder['e']))
    return holder['e']


def infer_fsm(scope):
    n = len(scope.rows)
    if scope.obs != list(range(n)) or n < 3:
        return None
    L = scope.ys
    labels = []
    for y in L:
        if not any(same(y, x) and type(x) is type(y) for x in labels):
            labels.append(y)
    if len(labels) < 2 or len(labels) > min(16, n // 2):
        return None

    def eqlab(a, b):
        return same(a, b) and type(a) is type(b)

    rules = []
    for lab in labels:
        E = 0
        N = 0
        for i in range(n):
            if not eqlab(L[i], lab):
                N |= 1 << i
            elif i > 0 and not eqlab(L[i - 1], lab):
                E |= 1 << i
        if E == 0:
            continue
        mi = scope.mi

        def test(e, E=E, N=N):
            m = mi.expr(e)
            return m & E == E and m & N == 0
        e = find_pred(scope, E, N, test)
        if e is None:
            return None
        rules.append([lab, e])
    spec = {'kind': 'fsm', 'init': L[0], 'rules': rules}
    st = RT['_new_state'](spec)
    for ctx, y in zip(scope.ctx, L):
        if not eqlab(RT['_step'](spec, st, ctx), y):
            return None
    return spec


def infer_stateful_in(scope, in_cols, num_cols):
    for strict in (True, False):
        spec = _infer_numeric(scope, in_cols, num_cols, strict)
        if spec is not None:
            return spec
    spec = infer_wcount(scope)
    if spec is not None:
        return spec
    return infer_fsm(scope)


def _infer_numeric(scope, in_cols, num_cols, strict):
    if not all(is_num(y) for y in scope.ys if y is not None and y != ''):
        return None
    for c, path in _counter_candidates(scope, in_cols):
        spec = scope.try_spec(c, strict)
        if spec is None:
            continue
        if path:
            # widen / round the threshold of the condition, then refit
            cand = json.loads(json.dumps(c))
            holder = cand
            for k in path[:-1]:
                holder = holder[k]
            refine_atom_in(holder, path[-1], scope,
                           lambda: scope.try_spec(cand, strict) is not None)
            spec = scope.try_spec(cand, strict) or spec
        return spec
    for c in _agg_candidates(scope, num_cols):
        spec = scope.try_spec(c, strict)
        if spec is not None:
            return spec
    return None


def numeric_cols(rows, cols):
    res = []
    for c in cols:
        vals = [r.get(c) for r in rows if r.get(c) is not None and r.get(c) != '']
        if vals and all(is_num(v) for v in vals):
            res.append(c)
    return res


def make_scopes(inp, mapping, in_cols, fmt, ys_by_col):
    """Lazily-built scope descriptions (kept rows first, then all rows)."""
    scopes = [('kept', [inp[k] for k in mapping], list(range(len(mapping))))]
    if len(mapping) != len(inp):
        scopes.append(('all', inp, list(mapping)))
    return scopes


STATE_DEFS_KINDS = ['p', 'ep']


def infer_stateful(oc, ys, inp, mapping, in_cols, fmt, cache):
    if len(ys) < 3:
        return None, []
    defs = pseudo_defs(in_cols, STATE_DEFS_KINDS)
    for name, rows, obs in make_scopes(inp, mapping, in_cols, fmt, None):
        key = name
        if key not in cache:
            cache[key] = Scope(name, rows, obs, None, defs, in_cols, fmt)
            cache[key + ':num'] = numeric_cols(rows, in_cols)
        scope = cache[key]
        scope.ys = ys
        spec = infer_stateful_in(scope, in_cols, cache[key + ':num'])
        if spec is not None:
            used = set()
            if spec['kind'] == 'fsm':
                for _, e in spec['rules']:
                    expr_cols(e, used)
            pdefs = [d for d in defs if d['name'] in used]
            out = {'op': 'state', 'scope': name}
            out.update(spec)
            return out, pdefs
    return None, []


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
    pseudo = []
    cache = {}
    for oc in out_cols:
        pairs = [(inp[mapping[j]], out[j].get(oc)) for j in range(len(mapping))]
        spec = infer_column(oc, pairs, in_cols, absent, fmt)
        weak = spec.get('op') == 'linear' and spec.get('round') is not None
        if weak or not check_col(spec, pairs):
            st, pdefs = infer_stateful(oc, [p[1] for p in pairs], inp, mapping, in_cols, fmt,
                                       cache)
            if st is not None and not (weak and st['kind'] == 'fsm'):
                spec = st
                pseudo.extend(pdefs)
        spec = dict([('name', oc)] + list(spec.items()))
        columns.append(spec)
    pre, flt, fdefs = infer_row_filter(inp, in_cols, mapping, fmt)
    pseudo.extend(fdefs)
    uniq = []
    seen = set()
    for d in pseudo:
        if d['name'] not in seen:
            seen.add(d['name'])
            uniq.append(d)
    spec = {
        'version': 2,
        'format': fmt,
        'input_columns': in_cols,
        'filter': flt,
        'columns': columns,
    }
    if pre is not None:
        spec['prefilter'] = pre
    if uniq:
        spec['pseudo'] = uniq
    return spec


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


def spec_json_and_hash(spec):
    spec_json = json.dumps(spec, ensure_ascii=True, sort_keys=False, separators=(',', ':'))
    return spec_json, hashlib.sha256(spec_json.encode('utf-8')).hexdigest()


def render_native(template_name, spec, module):
    """Render a C++ / Rust template.  The spec JSON is embedded as a raw string
    literal whose delimiter is chosen so that it cannot occur in the JSON."""
    spec_json, spec_hash = spec_json_and_hash(spec)
    with open(os.path.join(TEMPLATE_DIR, template_name), 'r', encoding='utf-8') as f:
        src = f.read()
    if template_name.endswith('.rs'):
        n = 1
        while '"' + '#' * n in spec_json:
            n += 1
        hashes = '#' * n
        literal = 'r%s"%s"%s' % (hashes, spec_json, hashes)
    else:
        k = 0
        delim = 'SPEC'
        while ')' + delim + '"' in spec_json:
            k += 1
            delim = 'SPEC%d' % k
        literal = 'R"%s(%s)%s"' % (delim, spec_json, delim)
    repl = {
        '__SPEC_LITERAL__': literal,
        '__SPEC_HASH__': spec_hash,
        '__MODULE__': module,
    }
    return re.sub('|'.join(re.escape(k) for k in repl), lambda m: repl[m.group(0)], src)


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
    lang.add_argument('--cpp', action='store_true')
    lang.add_argument('--rust', action='store_true')
    args = ap.parse_args(argv)

    name = args.module_name
    if not name or '/' in name or '\\' in name:
        ap.error('invalid module name')
    if (args.cpp or args.rust) and not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', name):
        ap.error('module name must be a valid C++/Rust identifier')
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
    elif args.cpp:
        pkg = os.path.join(args.output, name)
        os.makedirs(pkg, exist_ok=True)
        write_file(os.path.join(pkg, 'dynamic_preprocessor.h'),
                   render_native('dynamic_preprocessor.h', spec, name))
        write_file(os.path.join(pkg, 'dynamic_preprocessor.cpp'),
                   render_native('dynamic_preprocessor.cpp', spec, name))
    elif args.rust:
        pkg = os.path.join(args.output, name)
        os.makedirs(os.path.join(pkg, 'src'), exist_ok=True)
        write_file(os.path.join(pkg, 'Cargo.toml'),
                   '[package]\n'
                   'name = "%s"\n'
                   'version = "0.1.0"\n'
                   'edition = "2018"\n'
                   'publish = false\n'
                   '\n'
                   '[lib]\n'
                   'name = "%s"\n'
                   'path = "src/lib.rs"\n'
                   '\n'
                   '[dependencies]\n' % (name, name))
        write_file(os.path.join(pkg, 'src', 'lib.rs'), render_native('lib.rs', spec, name))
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
