#!/usr/bin/env python3
"""dynamic_buffer.py - infer a row transformation from a sample and generate a
streaming ``DynamicPreprocessor`` module (Python package or Node.js module).

Usage:
    python dynamic_buffer.py <module_name> --output <dir> --sample <dir> (--python | --javascript | --cpp | --rust)
"""
import argparse
import json
import math
import os
import sys
import re
from collections import Counter

# ---------------------------------------------------------------------------
# Python runtime (embedded verbatim into the generated package, and also
# exec'd by the generator so inference uses the exact same semantics).
# ---------------------------------------------------------------------------
RUNTIME_PY = r'''
import csv as _csv
import hashlib as _hashlib
import json as _json
import os as _os
import re as _re
import struct as _struct

_NUM_RE = _re.compile(r'^\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?\s*$')
_CHUNK = 1 << 16


def _to_num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        if isinstance(v, float) and (v != v or v in (float('inf'), float('-inf'))):
            return None
        return v
    if isinstance(v, str) and _NUM_RE.match(v):
        return float(v)
    return None


def _tostr(v):
    if v is None:
        return ''
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, float):
        if v == v and v not in (float('inf'), float('-inf')) and v.is_integer() and abs(v) < 1e21:
            return str(int(v))
        return repr(v)
    return str(v)


def _eq(a, b):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, str) or isinstance(b, str):
        return isinstance(a, str) and isinstance(b, str) and a == b
    return a == b


def _apply_steps(s, steps):
    for st in steps:
        k = st[0]
        if k == 'strip':
            s = s.strip()
        elif k == 'lower':
            s = s.lower()
        elif k == 'upper':
            s = s.upper()
        elif k == 'split':
            parts = s.split(st[1])
            i = st[2]
            s = parts[i] if -len(parts) <= i < len(parts) else ''
        elif k == 'affix':
            s = st[1] + s + st[2]
    return s


def _py_round(v, d):
    return round(v, d)


def _fmt_num(v, fmt):
    d = fmt.get('round')
    if d is not None:
        v = _py_round(v, d)
    kind = fmt['kind']
    if kind == 'int':
        return int(round(v))
    if kind == 'num':
        return float(v)
    if kind == 'auto':
        if float(v).is_integer() and abs(v) < 1e21:
            return str(int(v))
        return repr(float(v))
    if kind == 'float':
        return repr(float(v))
    if kind == 'fixed':
        return '%.*f' % (fmt.get('digits', 0), v)
    return v


def _build_column(spec, fmt_name):
    op = spec['op']
    textual = fmt_name in ('csv', 'tsv')
    if op == 'copy':
        src = spec['src']
        return lambda r, fv=None: r.get(src)
    if op == 'const':
        val = spec['value']
        return lambda r, fv=None: val
    if op == 'str':
        src = spec['src']
        steps = spec['steps']

        def f(r, fv=None):
            v = r.get(src)
            if v is None:
                return None
            return _apply_steps(_tostr(v), steps)
        return f
    if op == 'linear':
        src = spec['src']
        a = spec['a']
        b = spec['b']
        nf = spec['format']
        missing = '' if textual else None

        def f(r, fv=None):
            x = _to_num(r.get(src))
            if x is None:
                return missing
            return _fmt_num(a * x + b, nf)
        return f
    if op == 'concat':
        parts = spec['parts']

        def f(r, fv=None):
            out = []
            for p in parts:
                if 'lit' in p:
                    out.append(p['lit'])
                else:
                    out.append(_apply_steps(_tostr(r.get(p['col'])), p['steps']))
            return ''.join(out)
        return f
    if op == 'feat':
        k = spec['feat']
        mode = spec['mode']
        if mode == 'linear':
            a = spec['a']
            b = spec['b']
            nf = spec['format']
            missing = '' if textual else None

            def f(r, fv=None):
                x = None if fv is None else _to_num(fv[k])
                if x is None:
                    return missing
                return _fmt_num(a * x + b, nf)
            return f
        if mode == 'affix':
            pre = spec['p']
            suf = spec['q']
            return lambda r, fv=None: None if fv is None else pre + _tostr(fv[k]) + suf
        return lambda r, fv=None: None if fv is None else fv[k]
    raise ValueError('unknown column op %r' % op)


def _cmp_num(x, cmp, val):
    if x is None:
        return False
    if cmp == '<':
        return x < val
    if cmp == '<=':
        return x <= val
    if cmp == '>':
        return x > val
    if cmp == '>=':
        return x >= val
    if cmp == '==':
        return x == val
    return x != val


def _build_filter(node):
    """Build a predicate f(row, prev_row, next_row, prev_state)."""
    if node is None:
        return None
    t = node['type']
    if t == 'const':
        val = bool(node['value'])
        return lambda r, p=None, n=None, s=None: val
    if t == 'and':
        fs = [_build_filter(a) for a in node['args']]
        return lambda r, p=None, n=None, s=None: all(f(r, p, n, s) for f in fs)
    if t == 'or':
        fs = [_build_filter(a) for a in node['args']]
        return lambda r, p=None, n=None, s=None: any(f(r, p, n, s) for f in fs)
    if t == 'not':
        g = _build_filter(node['arg'])
        return lambda r, p=None, n=None, s=None: not g(r, p, n, s)
    if t == 'same':
        col = node['col']
        rel = node['rel']
        neg = bool(node.get('neg'))
        miss = bool(node['miss']) if 'miss' in node else neg

        def f(r, p=None, n=None, s=None):
            o = p if rel < 0 else n
            if o is None:
                return miss
            res = _eq(r.get(col), o.get(col))
            return (not res) if neg else res
        return f
    if t == 'edge':
        g = _build_filter(node['pred'])
        d = node['dir']

        def f(r, p=None, n=None, s=None):
            if p is None:
                return False
            a = bool(g(p))
            b = bool(g(r))
            if d == 'rise':
                return b and not a
            if d == 'fall':
                return a and not b
            return a != b
        return f
    if t == 'delta':
        dcol = node['col']
        dcmp = node['cmp']

        def f(r, p=None, n=None, s=None):
            if p is None:
                return False
            a = _to_num(r.get(dcol))
            b = _to_num(p.get(dcol))
            if a is None or b is None:
                return False
            return _cmp_num(a, dcmp, b)
        return f
    if t == 'gap':
        gcol = node['col']
        gcmp = node['cmp']
        gval = node['value']
        gabs = bool(node.get('abs'))

        def f(r, p=None, n=None, s=None):
            if p is None:
                return False
            a = _to_num(r.get(gcol))
            b = _to_num(p.get(gcol))
            if a is None or b is None:
                return False
            d = a - b
            if gabs:
                d = abs(d)
            return _cmp_num(d, gcmp, gval)
        return f
    if t == 'state':
        sval = node['value']
        if node['cmp'] == '==':
            return lambda r, p=None, n=None, s=None: _eq(s, sval)
        return lambda r, p=None, n=None, s=None: not _eq(s, sval)
    col = node['col']
    cmp = node['cmp']
    val = node['value']
    rel = node.get('rel', 0)
    if rel == 0:
        def get(r, p, n):
            return r.get(col)
    elif rel < 0:
        def get(r, p, n):
            return None if p is None else p.get(col)
    else:
        def get(r, p, n):
            return None if n is None else n.get(col)
    if node.get('num'):
        return lambda r, p=None, n=None, s=None: _cmp_num(_to_num(get(r, p, n)), cmp, val)
    if cmp == '==':
        return lambda r, p=None, n=None, s=None: _eq(get(r, p, n), val)
    return lambda r, p=None, n=None, s=None: not _eq(get(r, p, n), val)


def _nsum(xs):
    """Compensated (Neumaier) summation; identical in the JS runtime."""
    s = 0
    c = 0
    for x in xs:
        t = s + x
        if abs(s) >= abs(x):
            c += (s - t) + x
        else:
            c += (x - t) + s
        s = t
    return s + c


class _Feature(object):
    """A stateful per-sequence computation (prefix aggregate, sliding window,
    segment counter or finite-state label). State is a JSON-able dict."""

    def __init__(self, spec):
        self.kind = spec['kind']
        self.stage = spec.get('stage', 'post')
        self.src = spec.get('src')
        self.agg = spec.get('agg')
        self.W = int(spec.get('W') or 1)
        self.partial = bool(spec.get('partial', True))
        self.pred = _build_filter(spec.get('pred'))
        self.cond = _build_filter(spec.get('cond'))
        self.init_v = spec.get('init')
        self.step_v = spec.get('step', 1)
        self.rules = [(_build_filter(c), lab) for c, lab in spec.get('rules', [])]
        self.part = spec.get('part', [])
        self.L = int(spec.get('L', 0))
        self.R = int(spec.get('R', 0))
        self.desc = bool(spec.get('desc'))
        self.pre_n = int(spec.get('pre', -1))
        self.first_v = spec.get('first', 0)

    def key(self, rec, fv, n=None):
        ks = self.part if n is None else self.part[:n]
        return _json.dumps([fv[x['feat']] if 'feat' in x else rec.get(x['col']) for x in ks],
                           separators=(',', ':'))

    def value(self, rec):
        if self.src is None:
            return None
        x = rec.get(self.src)
        v = _to_num(x)
        if v is None and isinstance(x, str) and x != '':
            return x
        return v

    def init(self):
        k = self.kind
        if k in ('pseg', 'pcum', 'cwin', 'pctr'):
            return {}
        if k == 'grp':
            return {'g': {}, 'c': {}}
        if k == 'cum':
            return {'s': 0, 'c': 0}
        if k == 'win':
            return {'q': []}
        return {'v': self.init_v}

    def step(self, st, r, p):
        k = self.kind
        if k == 'cum':
            if self.agg == 'count':
                if self.pred is None or self.pred(r, p, None, None):
                    st['c'] += 1
                return st['c']
            x = _to_num(r.get(self.src))
            if x is not None:
                st['s'] += x
                st['c'] += 1
            if self.agg == 'sum':
                return st['s']
            return st['s'] / st['c'] if st['c'] else None
        if k == 'win':
            q = st['q']
            if self.agg == 'count':
                v = 1 if (self.pred is None or self.pred(r, p, None, None)) else 0
            else:
                v = _to_num(r.get(self.src))
            q.append(v)
            if len(q) > self.W:
                del q[0]
            if not self.partial and len(q) < self.W:
                return None
            nums = [x for x in q if x is not None]
            if self.agg == 'mean':
                return _nsum(nums) / len(nums) if nums else None
            return _nsum(nums)
        if k == 'seg':
            if self.cond(r, p, None, st['v']):
                st['v'] += self.step_v
            return st['v']
        if k == 'mode':
            cur = st['v']
            for f, lab in self.rules:
                if f(r, p, None, cur):
                    st['v'] = lab
                    break
            return st['v']
        raise ValueError('unknown feature kind %r' % k)


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _wagg(agg, vals, i, desc):
    """Aggregate a window/group value list; i is the index of the current row."""
    if agg == 'rn':
        return i + 1
    if agg == 'rn_end':
        return len(vals) - i
    if agg == 'rank' or agg == 'dense_rank':
        c = vals[i]
        if c is None:
            return None
        cn = _isnum(c)
        better = []
        for v in vals:
            if v is None or _isnum(v) != cn:
                continue
            if (v > c) if desc else (v < c):
                better.append(v)
        if agg == 'rank':
            return len(better) + 1
        return len(set(better)) + 1
    nums = [v for v in vals if _isnum(v)]
    if agg == 'count':
        return len(nums)
    if not nums:
        return None
    if agg == 'sum':
        return _nsum(nums)
    if agg == 'mean':
        return _nsum(nums) / len(nums)
    if agg == 'min':
        return min(nums)
    if agg == 'max':
        return max(nums)
    if agg == 'median':
        return sorted(nums)[(len(nums) - 1) // 2]
    raise ValueError('unknown aggregate %r' % agg)


class _Engine(object):
    """Sequential row processor with one row of lookahead.

    All cross-row state lives in ``self.st`` (JSON-serialisable) so it can be
    checkpointed and restored exactly."""

    def __init__(self, spec):
        fmt = spec['format']
        self.filter = _build_filter(spec.get('filter'))
        self.feats = [_Feature(f) for f in spec.get('features', [])]
        self.pre = [k for k, f in enumerate(self.feats) if f.stage == 'pre']
        self.post = [k for k, f in enumerate(self.feats) if f.stage not in ('pre', 'look')]
        self.look = [k for k, f in enumerate(self.feats) if f.stage == 'look']
        self.columns = [(c['name'], _build_column(c, fmt)) for c in spec['columns']]
        self.reset()

    def reset(self):
        # a: raw row before the pending row; pend: [raw row, pre-stage values]
        # lk: last kept row (previous row for post-stage features); fs: feature states
        self.st = {'a': None, 'pend': None, 'lk': None, 'fs': [f.init() for f in self.feats],
                   'n': 0, 'h0': 0, 'H': []}

    def push(self, rec):
        """Feed one input record; returns the list of output rows completed."""
        st = self.st
        pend = st['pend']
        prev = pend[0] if pend is not None else None
        fv = [None] * len(self.feats)
        fs = st['fs']
        for k in self.pre:
            fv[k] = self.feats[k].step(fs[k], rec, prev)
        out = []
        if pend is not None:
            out = self._final(pend, rec)
        st['a'] = prev
        st['pend'] = [rec, fv]
        return out

    def finish(self):
        st = self.st
        pend = st['pend']
        out = []
        if pend is not None:
            out = self._final(pend, None)
            st['a'] = pend[0]
            st['pend'] = None
        if self.look and st['H']:
            self._look_finish()
            out.extend(self._drain())
        return out

    def _resolve(self, seq, k, val):
        e = self.st['H'][seq - self.st['h0']]
        e[1][k] = val
        e[2] -= 1

    def _cwin_eval(self, f, q, j):
        lo = max(0, j - f.L)
        win = q[lo:j + f.R + 1]
        if not f.partial and len(win) < f.L + f.R + 1:
            return None
        return _wagg(f.agg, [x[1] for x in win], j - lo, f.desc)

    def _grp_close(self, f, k, ls, key):
        lst = ls['g'].pop(key)
        vals = [x[1] for x in lst]
        for i, x in enumerate(lst):
            self._resolve(x[0], k, _wagg(f.agg, vals, i, f.desc))

    def _look_push(self, rec, fv):
        st = self.st
        seq = st['n']
        st['n'] = seq + 1
        ent = [rec, fv, 0]
        st['H'].append(ent)
        fs = st['fs']
        for k in self.look:
            f = self.feats[k]
            ls = fs[k]
            kind = f.kind
            if kind == 'pseg':
                key = f.key(rec, fv)
                e = ls.get(key)
                if e is None:
                    v = f.init_v
                else:
                    v = e[0]
                    if f.cond is not None and f.cond(rec, e[1], None, v):
                        v = v + f.step_v
                ls[key] = [v, rec]
                fv[k] = v
            elif kind == 'pctr':
                key = f.key(rec, fv)
                e = ls.get(key)
                if f.cond(rec, None if e is None else e[1], None, None if e is None else e[0]):
                    v = f.init_v
                elif e is None:
                    v = f.first_v
                else:
                    v = e[0] + f.step_v
                ls[key] = [v, rec]
                fv[k] = v
            elif kind == 'pcum':
                key = f.key(rec, fv)
                e = ls.get(key)
                if e is None:
                    e = ls[key] = [0, 0]
                if f.agg == 'count':
                    e[1] += 1
                    fv[k] = e[1]
                else:
                    x = _to_num(rec.get(f.src))
                    if x is not None:
                        e[0] += x
                        e[1] += 1
                    if f.agg == 'sum':
                        fv[k] = e[0]
                    else:
                        fv[k] = e[0] / e[1] if e[1] else None
            elif kind == 'cwin':
                key = f.key(rec, fv)
                e = ls.get(key)
                if e is None:
                    e = ls[key] = [[], 0]
                q = e[0]
                q.append([seq, f.value(rec)])
                e[1] += 1
                ent[2] += 1
                if e[1] > f.R:
                    j = len(q) - e[1]
                    e[1] -= 1
                    self._resolve(q[j][0], k, self._cwin_eval(f, q, j))
                drop = len(q) - e[1] - f.L
                if drop > 0:
                    del q[:drop]
            elif kind == 'grp':
                key = f.key(rec, fv)
                if f.pre_n >= 0:
                    pk = f.key(rec, fv, f.pre_n)
                    old = ls['c'].get(pk)
                    if old is not None and old != key and old in ls['g']:
                        self._grp_close(f, k, ls, old)
                    ls['c'][pk] = key
                g = ls['g'].get(key)
                if g is None:
                    g = ls['g'][key] = []
                g.append([seq, f.value(rec)])
                ent[2] += 1
        return self._drain()

    def _look_finish(self):
        fs = self.st['fs']
        for k in self.look:
            f = self.feats[k]
            ls = fs[k]
            if f.kind == 'cwin':
                for e in ls.values():
                    q = e[0]
                    while e[1] > 0:
                        j = len(q) - e[1]
                        e[1] -= 1
                        self._resolve(q[j][0], k, self._cwin_eval(f, q, j))
            elif f.kind == 'grp':
                for key in list(ls['g'].keys()):
                    self._grp_close(f, k, ls, key)
                ls['c'] = {}

    def _drain(self):
        st = self.st
        H = st['H']
        m = 0
        while m < len(H) and H[m][2] == 0:
            m += 1
        if m == 0:
            return []
        done = H[:m]
        del H[:m]
        st['h0'] += m
        return [{name: fn(rec, fv) for name, fn in self.columns} for rec, fv, _ in done]

    def _final(self, pend, nxt):
        st = self.st
        rec, fv = pend
        if self.filter is not None and not self.filter(rec, st['a'], nxt):
            return []
        if self.post:
            fv = list(fv)
            fs = st['fs']
            for k in self.post:
                fv[k] = self.feats[k].step(fs[k], rec, st['lk'])
            st['lk'] = rec
        if self.look:
            return self._look_push(rec, list(fv))
        return [{name: fn(rec, fv) for name, fn in self.columns}]


def _iter_lines(f, pos):
    for line in f:
        pos += len(line)
        s = line.decode('utf-8').rstrip('\r\n')
        if s == '':
            continue
        yield s, pos


def _iter_records(path, fmt, start=0):
    """Yield (record_dict, byte_offset_after_record)."""
    if fmt in ('csv', 'tsv'):
        delim = ',' if fmt == 'csv' else '\t'
        with open(path, 'rb') as f:
            first = f.readline()
            header_end = len(first)
            hl = first.decode('utf-8')
            if hl.startswith('\ufeff'):
                hl = hl[1:]
            hl = hl.rstrip('\r\n')
            header = next(_csv.reader([hl], delimiter=delim)) if hl else []
            nh = len(header)
            pos = max(start, header_end)
            f.seek(pos)
            for s, end in _iter_lines(f, pos):
                vals = next(_csv.reader([s], delimiter=delim))
                nv = len(vals)
                yield {header[k]: (vals[k] if k < nv else '') for k in range(nh)}, end
    elif fmt == 'jsonl':
        with open(path, 'rb') as f:
            pos = start
            if start == 0:
                head = f.read(3)
                if head == b'\xef\xbb\xbf':
                    pos = 3
            f.seek(pos)
            for s, end in _iter_lines(f, pos):
                if s.strip() == '':
                    continue
                yield _json.loads(s), end
    elif fmt == 'json':
        yield from _iter_json_array(path, start)
    else:
        raise ValueError('unsupported format %r' % fmt)


_JSON_SKIP = frozenset(b' \t\r\n,[')


def _iter_json_array(path, start):
    with open(path, 'rb') as f:
        base = start
        f.seek(start)
        buf = b''
        if start == 0:
            head = f.read(3)
            if head == b'\xef\xbb\xbf':
                base = 3
            else:
                buf = head
        pos = 0
        eof = False
        while True:
            while True:
                n = len(buf)
                while pos < n and buf[pos] in _JSON_SKIP:
                    pos += 1
                if pos < n or eof:
                    break
                chunk = f.read(_CHUNK)
                if not chunk:
                    eof = True
                else:
                    buf = buf[pos:] + chunk
                    base += pos
                    pos = 0
            if pos >= len(buf):
                return
            c = buf[pos]
            if c == 0x5D:
                return
            if c != 0x7B:
                raise ValueError('unexpected data in JSON array at byte %d' % (base + pos))
            j = pos + 1
            while True:
                k = buf.find(b'}', j)
                if k < 0:
                    chunk = f.read(_CHUNK)
                    if not chunk:
                        raise ValueError('truncated JSON array')
                    j = len(buf) - pos
                    buf = buf[pos:] + chunk
                    base += pos
                    pos = 0
                    continue
                try:
                    obj = _json.loads(buf[pos:k + 1].decode('utf-8'))
                except ValueError:
                    j = k + 1
                    continue
                break
            pos = k + 1
            yield obj, base + pos


class _Progress(object):
    """Checkpoint file: status, delivered row count, input byte offset, and a
    length-prefixed JSON snapshot of the engine state."""
    _FMT = '<qqqq'

    def __init__(self, cache_dir, path, signature):
        ap = _os.path.abspath(path)
        key = _hashlib.sha256((signature + '\0' + ap).encode('utf-8')).hexdigest()[:40]
        d = _os.path.join(cache_dir, key)
        _os.makedirs(d, exist_ok=True)
        self.dir = d
        st = _os.stat(path)
        with open(path, 'rb') as f:
            head = _hashlib.sha256(f.read(1 << 16)).hexdigest()
        fp = {'path': ap, 'size': st.st_size, 'head': head, 'module': signature}
        meta_path = _os.path.join(d, 'meta.json')
        prog_path = _os.path.join(d, 'progress.bin')
        valid = False
        try:
            with open(meta_path, 'r', encoding='utf-8') as mf:
                valid = _json.load(mf) == fp
        except (OSError, ValueError):
            valid = False
        if not valid:
            with open(meta_path, 'w', encoding='utf-8') as mf:
                _json.dump(fp, mf, sort_keys=True)
            try:
                _os.remove(prog_path)
            except OSError:
                pass
        self.fd = _os.open(prog_path, _os.O_RDWR | _os.O_CREAT, 0o644)
        self.n = 0

    def read(self):
        """Return (status, count, offset, state_or_None)."""
        _os.lseek(self.fd, 0, 0)
        data = _os.read(self.fd, 32)
        if len(data) < 32:
            return 0, 0, 0, None
        status, count, offset, n = _struct.unpack(self._FMT, data)
        self.n = n
        state = None
        if n > 0:
            blob = b''
            while len(blob) < n:
                chunk = _os.read(self.fd, n - len(blob))
                if not chunk:
                    break
                blob += chunk
            if len(blob) != n:
                return 0, 0, 0, None
            try:
                state = _json.loads(blob.decode('utf-8'))
            except ValueError:
                return 0, 0, 0, None
        return status, count, offset, state

    def write(self, status, count, offset, state=None):
        blob = b'' if state is None else _json.dumps(state, separators=(',', ':')).encode('utf-8')
        self.n = len(blob)
        data = _struct.pack(self._FMT, status, count, offset, len(blob)) + blob
        if hasattr(_os, 'pwrite'):
            _os.pwrite(self.fd, data, 0)
        else:
            _os.lseek(self.fd, 0, 0)
            _os.write(self.fd, data)

    def write_count(self, count, offset):
        """Update only the header (the state blob on disk stays valid)."""
        data = _struct.pack(self._FMT, 0, count, offset, self.n)
        if hasattr(_os, 'pwrite'):
            _os.pwrite(self.fd, data, 0)
        else:
            _os.lseek(self.fd, 0, 0)
            _os.write(self.fd, data)

    def close(self):
        if self.fd is not None:
            _os.close(self.fd)
            self.fd = None


class DynamicPreprocessor(object):
    """Streams a data file, applying the inferred (possibly stateful) transform.

    buffer    -- maximum number of input rows read into memory at once.
    cache_dir -- optional directory used to checkpoint progress (including all
                 cross-row state) so an interrupted iteration resumes exactly
                 where it stopped.
    """

    def __init__(self, buffer=1024, cache_dir=None):
        try:
            buffer = int(buffer)
        except (TypeError, ValueError):
            buffer = 1024
        self.buffer = max(1, buffer)
        self.cache_dir = None if cache_dir is None else str(cache_dir)
        self._format = SPEC['format']

    def transform(self, row):
        """Transform a single row in isolation (no neighbours, fresh state).
        Returns None if it is filtered out."""
        eng = _Engine(SPEC)
        out = eng.push(row) + eng.finish()
        return out[0] if out else None

    def __call__(self, path):
        return self._run(_os.fspath(path))

    process = __call__

    # a full state checkpoint is written at most every _CKPT delivered rows;
    # resuming replays the (deterministic) engine from the last checkpoint and
    # skips rows that were already delivered
    _CKPT = 64

    def _run(self, path):
        eng = _Engine(SPEC)
        prog = None
        count, offset, skip = 0, 0, 0
        oq = []
        if self.cache_dir is not None:
            prog = _Progress(self.cache_dir, path, SPEC_SIGNATURE)
            status, count, offset, state = prog.read()
            if status != 0:
                count, offset, state = 0, 0, None
                prog.write(0, 0, 0)
            if state is not None:
                oq = state.pop('oq', None) or []
                ob = int(state.pop('ob', count))
                offset = int(state.pop('off', offset))
                skip = max(0, count - ob)
                eng.st = state
            else:
                skip, offset = count, 0
        base = count - skip  # rows covered by the last checkpoint
        last = offset
        ck = self._CKPT
        try:
            for row in oq:
                if skip > 0:
                    skip -= 1
                    continue
                count += 1
                prog.write_count(count, offset)
                yield row
            records = _iter_records(path, self._format, offset)
            done = False
            while not done:
                batch = []
                for item in records:
                    batch.append(item)
                    if len(batch) >= self.buffer:
                        break
                if not batch:
                    rows = eng.finish()
                    end = last
                    done = True
                    batch = [(None, last)]
                for rec, end in batch:
                    if rec is not None:
                        last = end
                        rows = eng.push(rec)
                    if not rows:
                        continue
                    if prog is not None and skip == 0 and count - base >= ck:
                        st = eng.st
                        st['oq'] = rows
                        st['ob'] = count
                        st['off'] = end
                        prog.write(0, count, end, st)
                        del st['oq'], st['ob'], st['off']
                        base = count
                    for row in rows:
                        if skip > 0:
                            skip -= 1
                            continue
                        count += 1
                        if prog is not None:
                            prog.write_count(count, end)
                        yield row
            if prog is not None:
                prog.write(1, count, 0)
        finally:
            if prog is not None:
                prog.close()
'''

# ---------------------------------------------------------------------------
# JavaScript runtime (embedded into the generated Node.js module).
# ---------------------------------------------------------------------------
RUNTIME_JS = r'''
const fs = require('fs');
const pathMod = require('path');
const crypto = require('crypto');

const NUM_RE = /^\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?\s*$/;
const CHUNK = 1 << 16;

function toNum(v) {
  if (v === null || v === undefined || typeof v === 'boolean') return null;
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  if (typeof v === 'string' && NUM_RE.test(v)) return Number(v);
  return null;
}

function toStr(v) {
  if (v === null || v === undefined) return '';
  if (typeof v === 'boolean') return v ? 'true' : 'false';
  return String(v);
}

function eq(a, b) {
  if (a === undefined) a = null;
  if (b === undefined) b = null;
  return a === b;
}

function applySteps(s, steps) {
  for (const st of steps) {
    const k = st[0];
    if (k === 'strip') s = s.trim();
    else if (k === 'lower') s = s.toLowerCase();
    else if (k === 'upper') s = s.toUpperCase();
    else if (k === 'split') {
      const parts = s.split(st[1]);
      let i = st[2];
      if (i < 0) i += parts.length;
      s = (i >= 0 && i < parts.length) ? parts[i] : '';
    } else if (k === 'affix') s = st[1] + s + st[2];
  }
  return s;
}

// Python-compatible round(v, d): exact decimal rounding of the binary value,
// ties (only possible when the expansion terminates in 5) go to even.
function pyRound(v, d) {
  if (!Number.isFinite(v) || d < 0 || d > 70) return v;
  const a = Math.abs(v);
  if (a >= 1e21) return v;
  const s = a.toFixed(d + 25);
  const dot = s.indexOf('.');
  const tail = s.slice(dot + 1 + d);
  if (/^50*$/.test(tail)) {
    let head = s.slice(0, dot + 1 + d);
    if (head.endsWith('.')) head = head.slice(0, -1);
    let r = Number(head);
    if ((head.charCodeAt(head.length - 1) - 48) % 2 === 1) r = Number((r + Math.pow(10, -d)).toFixed(d));
    return v < 0 ? -r : r;
  }
  return Number(v.toFixed(d));
}

function fmtNum(v, fmt) {
  if (fmt.round !== null && fmt.round !== undefined) v = pyRound(v, fmt.round);
  switch (fmt.kind) {
    case 'int': return Math.round(v);
    case 'num': return v;
    case 'auto': return String(v);
    case 'float': return Number.isInteger(v) ? v.toFixed(1) : String(v);
    case 'fixed': return v.toFixed(fmt.digits || 0);
    default: return v;
  }
}

function buildColumn(spec, fmtName) {
  const textual = fmtName === 'csv' || fmtName === 'tsv';
  switch (spec.op) {
    case 'copy': { const src = spec.src; return (r) => (r[src] === undefined ? null : r[src]); }
    case 'const': { const val = spec.value; return () => val; }
    case 'str': {
      const src = spec.src, steps = spec.steps;
      return (r) => {
        const v = r[src];
        if (v === null || v === undefined) return null;
        return applySteps(toStr(v), steps);
      };
    }
    case 'linear': {
      const src = spec.src, a = spec.a, b = spec.b, nf = spec.format;
      const missing = textual ? '' : null;
      return (r) => {
        const x = toNum(r[src]);
        if (x === null) return missing;
        return fmtNum(a * x + b, nf);
      };
    }
    case 'concat': {
      const parts = spec.parts;
      return (r) => {
        let out = '';
        for (const p of parts) {
          if (Object.prototype.hasOwnProperty.call(p, 'lit')) out += p.lit;
          else out += applySteps(toStr(r[p.col]), p.steps);
        }
        return out;
      };
    }
    case 'feat': {
      const k = spec.feat;
      if (spec.mode === 'linear') {
        const a = spec.a, b = spec.b, nf = spec.format;
        const missing = textual ? '' : null;
        return (r, fv) => {
          const x = fv ? toNum(fv[k]) : null;
          if (x === null) return missing;
          return fmtNum(a * x + b, nf);
        };
      }
      if (spec.mode === 'affix') {
        const p = spec.p, q = spec.q;
        return (r, fv) => (fv ? p + toStr(fv[k]) + q : null);
      }
      return (r, fv) => (fv && fv[k] !== undefined ? fv[k] : null);
    }
    default: throw new Error('unknown column op ' + spec.op);
  }
}

function cmpNum(x, cmp, val) {
  if (x === null) return false;
  switch (cmp) {
    case '<': return x < val;
    case '<=': return x <= val;
    case '>': return x > val;
    case '>=': return x >= val;
    case '==': return x === val;
    default: return x !== val;
  }
}

function getField(o, col) {
  if (o === null || o === undefined) return null;
  const v = o[col];
  return v === undefined ? null : v;
}

// Predicate f(row, prevRow, nextRow, prevState)
function buildFilter(node) {
  if (node === null || node === undefined) return null;
  const t = node.type;
  if (t === 'const') { const v = !!node.value; return () => v; }
  if (t === 'and') { const fs_ = node.args.map(buildFilter); return (r, p, n, s) => fs_.every((f) => f(r, p, n, s)); }
  if (t === 'or') { const fs_ = node.args.map(buildFilter); return (r, p, n, s) => fs_.some((f) => f(r, p, n, s)); }
  if (t === 'not') { const g = buildFilter(node.arg); return (r, p, n, s) => !g(r, p, n, s); }
  if (t === 'same') {
    const col = node.col, rel = node.rel, neg = !!node.neg;
    const miss = ('miss' in node) ? !!node.miss : neg;
    return (r, p, n) => {
      const o = rel < 0 ? p : n;
      if (o === null || o === undefined) return miss;
      const res = eq(getField(r, col), getField(o, col));
      return neg ? !res : res;
    };
  }
  if (t === 'edge') {
    const g = buildFilter(node.pred), d = node.dir;
    return (r, p) => {
      if (p === null || p === undefined) return false;
      const a = !!g(p, null, null, null), b = !!g(r, null, null, null);
      if (d === 'rise') return b && !a;
      if (d === 'fall') return a && !b;
      return a !== b;
    };
  }
  if (t === 'delta') {
    const dcol = node.col, dcmp = node.cmp;
    return (r, p) => {
      if (p === null || p === undefined) return false;
      const a = toNum(getField(r, dcol)), b = toNum(getField(p, dcol));
      if (a === null || a === undefined || b === null || b === undefined) return false;
      return cmpNum(a, dcmp, b);
    };
  }
  if (t === 'gap') {
    const gcol = node.col, gcmp = node.cmp, gval = node.value, gabs = !!node.abs;
    return (r, p) => {
      if (p === null || p === undefined) return false;
      const a = toNum(getField(r, gcol)), b = toNum(getField(p, gcol));
      if (a === null || a === undefined || b === null || b === undefined) return false;
      let d = a - b;
      if (gabs) d = Math.abs(d);
      return cmpNum(d, gcmp, gval);
    };
  }
  if (t === 'state') {
    const sv = node.value;
    if (node.cmp === '==') return (r, p, n, s) => eq(s, sv);
    return (r, p, n, s) => !eq(s, sv);
  }
  const col = node.col, cmp = node.cmp, val = node.value, rel = node.rel || 0;
  const get = rel === 0 ? ((r) => getField(r, col)) : (rel < 0 ? ((r, p) => getField(p, col)) : ((r, p, n) => getField(n, col)));
  if (node.num) return (r, p, n) => cmpNum(toNum(get(r, p, n)), cmp, val);
  if (cmp === '==') return (r, p, n) => eq(get(r, p, n), val);
  return (r, p, n) => !eq(get(r, p, n), val);
}

function nsum(xs) {
  let s = 0, c = 0;
  for (const x of xs) {
    const t = s + x;
    if (Math.abs(s) >= Math.abs(x)) c += (s - t) + x;
    else c += (x - t) + s;
    s = t;
  }
  return s + c;
}

class Feature {
  constructor(spec) {
    this.kind = spec.kind;
    this.stage = spec.stage || 'post';
    this.src = spec.src;
    this.agg = spec.agg;
    this.W = Math.floor(spec.W || 1);
    this.partial = spec.partial === undefined ? true : !!spec.partial;
    this.pred = buildFilter(spec.pred);
    this.cond = buildFilter(spec.cond);
    this.initV = spec.init === undefined ? null : spec.init;
    this.stepV = spec.step === undefined ? 1 : spec.step;
    this.rules = (spec.rules || []).map((rl) => [buildFilter(rl[0]), rl[1]]);
    this.part = spec.part || [];
    this.L = Math.floor(spec.L || 0);
    this.R = Math.floor(spec.R || 0);
    this.desc = !!spec.desc;
    this.preN = spec.pre === undefined ? -1 : Math.floor(spec.pre);
    this.firstV = spec.first === undefined ? 0 : spec.first;
  }
  key(rec, fv, n) {
    const ks = n === undefined ? this.part : this.part.slice(0, n);
    return JSON.stringify(ks.map((x) => {
      const v = x.feat !== undefined ? fv[x.feat] : rec[x.col];
      return v === undefined ? null : v;
    }));
  }
  value(rec) {
    if (this.src === undefined || this.src === null) return null;
    const x = rec[this.src];
    const v = toNum(x);
    if (v === null && typeof x === 'string' && x !== '') return x;
    return v;
  }
  init() {
    if (this.kind === 'pseg' || this.kind === 'pcum' || this.kind === 'cwin' || this.kind === 'pctr') return {};
    if (this.kind === 'grp') return { g: {}, c: {} };
    if (this.kind === 'cum') return { s: 0, c: 0 };
    if (this.kind === 'win') return { q: [] };
    return { v: this.initV };
  }
  step(st, r, p) {
    const k = this.kind;
    if (k === 'cum') {
      if (this.agg === 'count') {
        if (this.pred === null || this.pred(r, p, null, null)) st.c += 1;
        return st.c;
      }
      const x = toNum(r[this.src]);
      if (x !== null) { st.s += x; st.c += 1; }
      if (this.agg === 'sum') return st.s;
      return st.c ? st.s / st.c : null;
    }
    if (k === 'win') {
      const q = st.q;
      let v;
      if (this.agg === 'count') v = (this.pred === null || this.pred(r, p, null, null)) ? 1 : 0;
      else v = toNum(r[this.src]);
      q.push(v);
      if (q.length > this.W) q.shift();
      if (!this.partial && q.length < this.W) return null;
      const nums = q.filter((x) => x !== null);
      if (this.agg === 'mean') return nums.length ? nsum(nums) / nums.length : null;
      return nsum(nums);
    }
    if (k === 'seg') {
      if (this.cond(r, p, null, st.v)) st.v += this.stepV;
      return st.v;
    }
    if (k === 'mode') {
      const cur = st.v;
      for (const [f, lab] of this.rules) {
        if (f(r, p, null, cur)) { st.v = lab; break; }
      }
      return st.v;
    }
    throw new Error('unknown feature kind ' + k);
  }
}

function wagg(agg, vals, i, desc) {
  if (agg === 'rn') return i + 1;
  if (agg === 'rn_end') return vals.length - i;
  if (agg === 'rank' || agg === 'dense_rank') {
    const c = vals[i];
    if (c === null || c === undefined) return null;
    const cn = typeof c === 'number';
    const better = [];
    for (const v of vals) {
      if (v === null || v === undefined || (typeof v === 'number') !== cn) continue;
      if (desc ? v > c : v < c) better.push(v);
    }
    if (agg === 'rank') return better.length + 1;
    return new Set(better).size + 1;
  }
  const nums = vals.filter((v) => typeof v === 'number');
  if (agg === 'count') return nums.length;
  if (!nums.length) return null;
  if (agg === 'sum') return nsum(nums);
  if (agg === 'mean') return nsum(nums) / nums.length;
  if (agg === 'min') return Math.min(...nums);
  if (agg === 'max') return Math.max(...nums);
  if (agg === 'median') return nums.slice().sort((a, b) => a - b)[Math.floor((nums.length - 1) / 2)];
  throw new Error('unknown aggregate ' + agg);
}

class Engine {
  constructor(spec) {
    const fmt = spec.format;
    this.filter = buildFilter(spec.filter);
    this.feats = (spec.features || []).map((f) => new Feature(f));
    this.pre = [];
    this.post = [];
    this.look = [];
    this.feats.forEach((f, k) => { (f.stage === 'pre' ? this.pre : (f.stage === 'look' ? this.look : this.post)).push(k); });
    this.columns = spec.columns.map((c) => [c.name, buildColumn(c, fmt)]);
    this.reset();
  }
  reset() {
    this.st = { a: null, pend: null, lk: null, fs: this.feats.map((f) => f.init()), n: 0, h0: 0, H: [] };
  }
  push(rec) {
    const st = this.st;
    const pend = st.pend;
    const prev = pend !== null ? pend[0] : null;
    const fv = new Array(this.feats.length).fill(null);
    for (const k of this.pre) fv[k] = this.feats[k].step(st.fs[k], rec, prev);
    let out = [];
    if (pend !== null) out = this.final(pend, rec);
    st.a = prev;
    st.pend = [rec, fv];
    return out;
  }
  finish() {
    const st = this.st;
    const pend = st.pend;
    let out = [];
    if (pend !== null) {
      out = this.final(pend, null);
      st.a = pend[0];
      st.pend = null;
    }
    if (this.look.length && st.H.length) {
      this.lookFinish();
      out = out.concat(this.drain());
    }
    return out;
  }
  resolve(seq, k, val) {
    const e = this.st.H[seq - this.st.h0];
    e[1][k] = val;
    e[2] -= 1;
  }
  cwinEval(f, q, j) {
    const lo = Math.max(0, j - f.L);
    const win = q.slice(lo, j + f.R + 1);
    if (!f.partial && win.length < f.L + f.R + 1) return null;
    return wagg(f.agg, win.map((x) => x[1]), j - lo, f.desc);
  }
  grpClose(f, k, ls, key) {
    const lst = ls.g[key];
    delete ls.g[key];
    const vals = lst.map((x) => x[1]);
    lst.forEach((x, i) => this.resolve(x[0], k, wagg(f.agg, vals, i, f.desc)));
  }
  lookPush(rec, fv) {
    const st = this.st;
    const seq = st.n;
    st.n = seq + 1;
    const ent = [rec, fv, 0];
    st.H.push(ent);
    for (const k of this.look) {
      const f = this.feats[k];
      const ls = st.fs[k];
      const kind = f.kind;
      if (kind === 'pseg') {
        const key = f.key(rec, fv);
        const e = ls[key];
        let v;
        if (e === undefined) v = f.initV;
        else {
          v = e[0];
          if (f.cond !== null && f.cond(rec, e[1], null, v)) v = v + f.stepV;
        }
        ls[key] = [v, rec];
        fv[k] = v;
      } else if (kind === 'pctr') {
        const key = f.key(rec, fv);
        const e = ls[key];
        let v;
        if (f.cond(rec, e === undefined ? null : e[1], null, e === undefined ? null : e[0])) v = f.initV;
        else if (e === undefined) v = f.firstV;
        else v = e[0] + f.stepV;
        ls[key] = [v, rec];
        fv[k] = v;
      } else if (kind === 'pcum') {
        const key = f.key(rec, fv);
        let e = ls[key];
        if (e === undefined) e = ls[key] = [0, 0];
        if (f.agg === 'count') {
          e[1] += 1;
          fv[k] = e[1];
        } else {
          const x = toNum(rec[f.src]);
          if (x !== null) { e[0] += x; e[1] += 1; }
          if (f.agg === 'sum') fv[k] = e[0];
          else fv[k] = e[1] ? e[0] / e[1] : null;
        }
      } else if (kind === 'cwin') {
        const key = f.key(rec, fv);
        let e = ls[key];
        if (e === undefined) e = ls[key] = [[], 0];
        const q = e[0];
        q.push([seq, f.value(rec)]);
        e[1] += 1;
        ent[2] += 1;
        if (e[1] > f.R) {
          const j = q.length - e[1];
          e[1] -= 1;
          this.resolve(q[j][0], k, this.cwinEval(f, q, j));
        }
        const drop = q.length - e[1] - f.L;
        if (drop > 0) q.splice(0, drop);
      } else if (kind === 'grp') {
        const key = f.key(rec, fv);
        if (f.preN >= 0) {
          const pk = f.key(rec, fv, f.preN);
          const old = ls.c[pk];
          if (old !== undefined && old !== key && ls.g[old] !== undefined) this.grpClose(f, k, ls, old);
          ls.c[pk] = key;
        }
        let g = ls.g[key];
        if (g === undefined) g = ls.g[key] = [];
        g.push([seq, f.value(rec)]);
        ent[2] += 1;
      }
    }
    return this.drain();
  }
  lookFinish() {
    for (const k of this.look) {
      const f = this.feats[k];
      const ls = this.st.fs[k];
      if (f.kind === 'cwin') {
        for (const key of Object.keys(ls)) {
          const e = ls[key];
          const q = e[0];
          while (e[1] > 0) {
            const j = q.length - e[1];
            e[1] -= 1;
            this.resolve(q[j][0], k, this.cwinEval(f, q, j));
          }
        }
      } else if (f.kind === 'grp') {
        for (const key of Object.keys(ls.g)) this.grpClose(f, k, ls, key);
        ls.c = {};
      }
    }
  }
  drain() {
    const st = this.st;
    const H = st.H;
    let m = 0;
    while (m < H.length && H[m][2] === 0) m++;
    if (m === 0) return [];
    const done = H.splice(0, m);
    st.h0 += m;
    return done.map(([rec, fv]) => {
      const out = {};
      for (const [name, fn] of this.columns) out[name] = fn(rec, fv);
      return out;
    });
  }
  final(pend, nxt) {
    const st = this.st;
    const rec = pend[0];
    let fv = pend[1];
    if (this.filter !== null && !this.filter(rec, st.a, nxt, null)) return [];
    if (this.post.length) {
      fv = fv.slice();
      for (const k of this.post) fv[k] = this.feats[k].step(st.fs[k], rec, st.lk);
      st.lk = rec;
    }
    if (this.look.length) return this.lookPush(rec, fv.slice());
    const out = {};
    for (const [name, fn] of this.columns) out[name] = fn(rec, fv);
    return [out];
  }
}

function parseDelimited(line, d) {
  const out = [];
  const n = line.length;
  let i = 0;
  for (;;) {
    let field = '';
    if (i < n && line[i] === '"') {
      i++;
      while (i < n) {
        const ch = line[i];
        if (ch === '"') {
          if (line[i + 1] === '"') { field += '"'; i += 2; }
          else { i++; break; }
        } else { field += ch; i++; }
      }
      while (i < n && line[i] !== d) { field += line[i]; i++; }
    } else {
      let j = line.indexOf(d, i);
      if (j < 0) j = n;
      field = line.slice(i, j);
      i = j;
    }
    out.push(field);
    if (i >= n) break;
    i++;
    if (i === n) { out.push(''); break; }
  }
  return out;
}

function stripEol(s) {
  let e = s.length;
  while (e > 0 && (s.charCodeAt(e - 1) === 10 || s.charCodeAt(e - 1) === 13)) e--;
  return s.slice(0, e);
}

// Yields [lineBuffer (including newline), byteOffsetAfterLine]
function* iterRawLines(fd, start) {
  let buf = Buffer.alloc(0);
  let base = start;
  let filePos = start;
  let eof = false;
  for (;;) {
    const nl = buf.indexOf(10);
    if (nl < 0) {
      if (eof) {
        if (buf.length > 0) { base += buf.length; yield [buf, base]; }
        return;
      }
      const chunk = Buffer.allocUnsafe(CHUNK);
      const r = fs.readSync(fd, chunk, 0, CHUNK, filePos);
      if (r === 0) { eof = true; continue; }
      filePos += r;
      buf = buf.length ? Buffer.concat([buf, chunk.subarray(0, r)]) : chunk.subarray(0, r);
      continue;
    }
    const line = buf.subarray(0, nl + 1);
    base += nl + 1;
    buf = buf.subarray(nl + 1);
    yield [line, base];
  }
}

function readFirstLine(fd) {
  const parts = [];
  let pos = 0;
  for (;;) {
    const chunk = Buffer.allocUnsafe(CHUNK);
    const r = fs.readSync(fd, chunk, 0, CHUNK, pos);
    if (r === 0) break;
    const nl = chunk.subarray(0, r).indexOf(10);
    if (nl >= 0) { parts.push(chunk.subarray(0, nl + 1)); pos += nl + 1; break; }
    parts.push(chunk.subarray(0, r));
    pos += r;
  }
  return [Buffer.concat(parts), pos];
}

function* iterRecords(file, fmt, start) {
  const fd = fs.openSync(file, 'r');
  try {
    if (fmt === 'csv' || fmt === 'tsv') {
      const delim = fmt === 'csv' ? ',' : '\t';
      const [first, headerEnd] = readFirstLine(fd);
      let hl = stripEol(first.toString('utf8'));
      if (hl.charCodeAt(0) === 0xFEFF) hl = hl.slice(1);
      const header = hl === '' ? [] : parseDelimited(hl, delim);
      const nh = header.length;
      for (const [line, end] of iterRawLines(fd, Math.max(start, headerEnd))) {
        const s = stripEol(line.toString('utf8'));
        if (s === '') continue;
        const vals = parseDelimited(s, delim);
        const rec = {};
        for (let k = 0; k < nh; k++) rec[header[k]] = k < vals.length ? vals[k] : '';
        yield [rec, end];
      }
    } else if (fmt === 'jsonl') {
      let pos = start;
      if (start === 0) {
        const h = Buffer.alloc(3);
        const r = fs.readSync(fd, h, 0, 3, 0);
        if (r === 3 && h[0] === 0xEF && h[1] === 0xBB && h[2] === 0xBF) pos = 3;
      }
      for (const [line, end] of iterRawLines(fd, pos)) {
        const s = stripEol(line.toString('utf8'));
        if (s.trim() === '') continue;
        yield [JSON.parse(s), end];
      }
    } else if (fmt === 'json') {
      yield* iterJsonArray(fd, start);
    } else {
      throw new Error('unsupported format ' + fmt);
    }
  } finally {
    fs.closeSync(fd);
  }
}

function isSkip(b) { return b === 32 || b === 9 || b === 13 || b === 10 || b === 44 || b === 91; }

function* iterJsonArray(fd, start) {
  let base = start;
  let filePos = start;
  let buf = Buffer.alloc(0);
  if (start === 0) {
    const h = Buffer.alloc(3);
    const r = fs.readSync(fd, h, 0, 3, 0);
    if (r === 3 && h[0] === 0xEF && h[1] === 0xBB && h[2] === 0xBF) { base = 3; filePos = 3; }
  }
  let pos = 0;
  let eof = false;
  const more = () => {
    const chunk = Buffer.allocUnsafe(CHUNK);
    const r = fs.readSync(fd, chunk, 0, CHUNK, filePos);
    if (r === 0) return false;
    filePos += r;
    buf = Buffer.concat([buf.subarray(pos), chunk.subarray(0, r)]);
    base += pos;
    pos = 0;
    return true;
  };
  for (;;) {
    for (;;) {
      while (pos < buf.length && isSkip(buf[pos])) pos++;
      if (pos < buf.length || eof) break;
      if (!more()) eof = true;
    }
    if (pos >= buf.length) return;
    const c = buf[pos];
    if (c === 93) return;
    if (c !== 123) throw new Error('unexpected data in JSON array at byte ' + (base + pos));
    let j = pos + 1;
    let obj, k;
    for (;;) {
      k = buf.indexOf(125, j);
      if (k < 0) {
        const rel = buf.length - pos;
        if (!more()) throw new Error('truncated JSON array');
        j = rel;
        continue;
      }
      try {
        obj = JSON.parse(buf.toString('utf8', pos, k + 1));
      } catch (e) {
        j = k + 1;
        continue;
      }
      break;
    }
    pos = k + 1;
    yield [obj, base + pos];
  }
}

class Progress {
  constructor(cacheDir, file, signature) {
    const ap = pathMod.resolve(file);
    const key = crypto.createHash('sha256').update(signature + '\0' + ap, 'utf8').digest('hex').slice(0, 40);
    const d = pathMod.join(cacheDir, key);
    fs.mkdirSync(d, { recursive: true });
    this.dir = d;
    const st = fs.statSync(file);
    const fd = fs.openSync(file, 'r');
    let head;
    try {
      const hb = Buffer.alloc(1 << 16);
      const r = fs.readSync(fd, hb, 0, hb.length, 0);
      head = crypto.createHash('sha256').update(hb.subarray(0, r)).digest('hex');
    } finally { fs.closeSync(fd); }
    const fp = JSON.stringify({ head: head, module: signature, path: ap, size: st.size });
    const metaPath = pathMod.join(d, 'meta.json');
    const progPath = pathMod.join(d, 'progress.bin');
    let valid = false;
    try { valid = JSON.stringify(JSON.parse(fs.readFileSync(metaPath, 'utf8'))) === fp; } catch (e) { valid = false; }
    if (!valid) {
      fs.writeFileSync(metaPath, fp, 'utf8');
      try { fs.unlinkSync(progPath); } catch (e) { /* ignore */ }
    }
    this.fd = fs.openSync(progPath, fs.existsSync(progPath) ? 'r+' : 'w+');
  }
  read() {
    const h = Buffer.alloc(32);
    const r = fs.readSync(this.fd, h, 0, 32, 0);
    if (r < 32) return [0, 0, 0, null];
    const status = Number(h.readBigInt64LE(0)), count = Number(h.readBigInt64LE(8));
    const offset = Number(h.readBigInt64LE(16)), n = Number(h.readBigInt64LE(24));
    this.n = n;
    let state = null;
    if (n > 0) {
      const blob = Buffer.alloc(n);
      const got = fs.readSync(this.fd, blob, 0, n, 32);
      if (got !== n) return [0, 0, 0, null];
      try { state = JSON.parse(blob.toString('utf8')); } catch (e) { return [0, 0, 0, null]; }
    }
    return [status, count, offset, state];
  }
  write(status, count, offset, state) {
    const blob = (state === null || state === undefined) ? Buffer.alloc(0) : Buffer.from(JSON.stringify(state), 'utf8');
    const b = Buffer.alloc(32 + blob.length);
    b.writeBigInt64LE(BigInt(status), 0);
    b.writeBigInt64LE(BigInt(count), 8);
    b.writeBigInt64LE(BigInt(offset), 16);
    b.writeBigInt64LE(BigInt(blob.length), 24);
    blob.copy(b, 32);
    this.n = blob.length;
    fs.writeSync(this.fd, b, 0, b.length, 0);
  }
  writeCount(count, offset) {
    const b = Buffer.alloc(32);
    b.writeBigInt64LE(0n, 0);
    b.writeBigInt64LE(BigInt(count), 8);
    b.writeBigInt64LE(BigInt(offset), 16);
    b.writeBigInt64LE(BigInt(this.n || 0), 24);
    fs.writeSync(this.fd, b, 0, 32, 0);
  }
  close() {
    if (this.fd !== null) { fs.closeSync(this.fd); this.fd = null; }
  }
}

function makeTransform() {
  return (rec) => {
    const eng = new Engine(SPEC);
    const out = eng.push(rec).concat(eng.finish());
    return out.length ? out[0] : null;
  };
}

// A full state checkpoint is written at most every CKPT delivered rows;
// resuming replays the deterministic engine from the last checkpoint and
// skips rows that were already delivered.
const CKPT = 64;

function* run(file, buffer, cacheDir) {
  const eng = new Engine(SPEC);
  let prog = null;
  let count = 0, offset = 0, skip = 0;
  let oq = [];
  if (cacheDir !== null && cacheDir !== undefined) {
    prog = new Progress(String(cacheDir), String(file), SPEC_SIGNATURE);
    let [status, c0, o0, state] = prog.read();
    count = c0; offset = o0;
    if (status !== 0) { count = 0; offset = 0; state = null; prog.write(0, 0, 0, null); }
    if (state !== null) {
      oq = state.oq || [];
      const ob = state.ob === undefined ? count : state.ob;
      if (state.off !== undefined) offset = state.off;
      delete state.oq; delete state.ob; delete state.off;
      skip = Math.max(0, count - ob);
      eng.st = state;
    } else {
      skip = count; offset = 0;
    }
  }
  let base = count - skip;
  let last = offset;
  try {
    for (const row of oq) {
      if (skip > 0) { skip--; continue; }
      count += 1;
      prog.writeCount(count, offset);
      yield row;
    }
    const records = iterRecords(String(file), SPEC.format, offset);
    try {
      let done = false;
      while (!done) {
        let batch = [];
        while (batch.length < buffer) {
          const it = records.next();
          if (it.done) break;
          batch.push(it.value);
        }
        let rows = [];
        if (batch.length === 0) {
          rows = eng.finish();
          done = true;
          batch = [[null, last]];
        }
        for (const [rec, end] of batch) {
          if (rec !== null) { last = end; rows = eng.push(rec); }
          if (!rows.length) continue;
          if (prog !== null && skip === 0 && count - base >= CKPT) {
            const st = eng.st;
            st.oq = rows; st.ob = count; st.off = end;
            prog.write(0, count, end, st);
            delete st.oq; delete st.ob; delete st.off;
            base = count;
          }
          for (const row of rows) {
            if (skip > 0) { skip--; continue; }
            count += 1;
            if (prog !== null) prog.writeCount(count, end);
            yield row;
          }
        }
      }
    } finally {
      records.return();
    }
    if (prog !== null) prog.write(1, count, 0, null);
  } finally {
    if (prog !== null) prog.close();
  }
}

function DynamicPreprocessor(opts, cacheDirArg) {
  let buffer = 1024, cacheDir = null;
  if (typeof opts === 'number' || typeof opts === 'string') {
    buffer = Number(opts);
    if (cacheDirArg !== undefined) cacheDir = cacheDirArg;
  } else if (opts && typeof opts === 'object') {
    if (opts.buffer !== undefined) buffer = Number(opts.buffer);
    if (opts.cache_dir !== undefined) cacheDir = opts.cache_dir;
    else if (opts.cacheDir !== undefined) cacheDir = opts.cacheDir;
  }
  if (!Number.isFinite(buffer) || buffer < 1) buffer = 1;
  buffer = Math.floor(buffer);
  if (cacheDir === undefined) cacheDir = null;
  const transform = makeTransform();
  const fn = function (file) { return run(file, buffer, cacheDir); };
  fn.process = fn;
  fn.transform = transform;
  fn.buffer = buffer;
  fn.cache_dir = cacheDir;
  return fn;
}

module.exports = { DynamicPreprocessor: DynamicPreprocessor, SPEC: SPEC };
module.exports.default = DynamicPreprocessor;
'''


# ---------------------------------------------------------------------------
# Shared helpers for inference (use the runtime semantics).
# ---------------------------------------------------------------------------
RT = {'SPEC': None, 'SPEC_SIGNATURE': ''}
exec(compile(RUNTIME_PY, '<runtime>', 'exec'), RT)
to_num = RT['_to_num']
tostr = RT['_tostr']
veq = RT['_eq']
apply_steps = RT['_apply_steps']
build_column = RT['_build_column']
build_filter = RT['_build_filter']
iter_records = RT['_iter_records']

NORMS = [[], [['strip']], [['lower']], [['upper']], [['strip'], ['lower']], [['strip'], ['upper']]]
SPLIT_SEPS = [', ', ' | ', ' - ', '; ', ' ', ',', ';', '|', '-', '_', '/', ':', '.', '@', '\t', '+', '=']


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def canon(v):
    if v is None:
        return ('z',)
    if isinstance(v, bool):
        return ('b', v)
    if is_number(v):
        return ('n', float(v))
    return ('s', str(v))


def popcount(x):
    return bin(x).count('1')


def load_rows(path, fmt):
    rows = [r for r, _ in iter_records(path, fmt, 0)]
    if fmt in ('csv', 'tsv'):
        with open(path, 'rb') as f:
            first = f.readline().decode('utf-8')
        if first.startswith('\ufeff'):
            first = first[1:]
        first = first.rstrip('\r\n')
        import csv
        cols = next(csv.reader([first], delimiter=',' if fmt == 'csv' else '\t')) if first else []
    else:
        cols = []
        seen = set()
        for r in rows:
            for k in r:
                if k not in seen:
                    seen.add(k)
                    cols.append(k)
    return rows, cols


def matches(a, b):
    if veq(a, b):
        return True
    if is_number(a) and is_number(b):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    return False


def check_col(spec, fmt, aligned_in, ys):
    try:
        fn = build_column(spec, fmt)
        for r, y in zip(aligned_in, ys):
            if not matches(fn(r), y):
                return False
    except Exception:
        return False
    return True


# ---------------------------------------------------------------------------
# Row alignment
# ---------------------------------------------------------------------------
def ordered_sources(oc, in_cols, out_cols):
    res = []
    if oc in in_cols:
        res.append(oc)
    res += [c for c in in_cols if c not in out_cols and c not in res]
    res += [c for c in in_cols if c not in res]
    return res


def _common_prefix(strs):
    if not strs:
        return ''
    p = strs[0]
    for s in strs[1:]:
        k = 0
        while k < len(p) and k < len(s) and p[k] == s[k]:
            k += 1
        p = p[:k]
    return p


def align_rows(in_rows, in_cols, out_rows, out_cols, fmt):
    n, m = len(in_rows), len(out_rows)
    if m == 0:
        return []
    if m == n:
        return list(range(n))
    if m > n:
        sys.stderr.write('warning: output has more rows than input; assuming 1:1 prefix\n')
        return list(range(n))

    def loose(v):
        return ('s', tostr(v).strip().lower())

    keys = []
    for oc in out_cols:
        ovals = [r.get(oc) for r in out_rows]
        variants = [('exact', canon, ovals), ('loose', loose, ovals)]
        strs = [v for v in ovals if isinstance(v, str)]
        if len(strs) == len(ovals) and len(ovals) >= 2:
            p = _common_prefix(strs)
            q = _common_prefix([s[::-1] for s in strs])[::-1]
            if p or q:
                trimmed = [s[len(p):len(s) - len(q) if q else len(s)] for s in strs]
                if all(len(s) >= len(p) + len(q) for s in strs):
                    variants.append(('affix', loose, trimmed))
        for vi, (vname, nf, vals) in enumerate(variants):
            okeys = [nf(v) for v in vals]
            ocount = Counter(okeys)
            distinct = len(ocount)
            for si, ic in enumerate(ordered_sources(oc, in_cols, out_cols)):
                ikeys = [nf(r.get(ic)) for r in in_rows]
                icount = Counter(ikeys)
                if all(icount[k] >= c for k, c in ocount.items()):
                    keys.append(((-distinct, vi, si, len(keys)), oc, ikeys, okeys))
    have = set(k[1] for k in keys if k[0][0] < -1)
    for oc in out_cols:
        if oc in have:
            continue
        lk = linear_key(oc, in_rows, in_cols, out_rows, out_cols)
        if lk is not None:
            keys.append(((-lk[2], 5, 0, len(keys)), oc, lk[0], lk[1]))
    keys.sort(key=lambda k: k[0])

    def greedy(ks):
        res = []
        i = 0
        for j in range(m):
            while i < n and not all(ik[i] == ok[j] for _, _, ik, ok in ks):
                i += 1
            if i >= n:
                return None
            res.append(i)
            i += 1
        return res

    chosen = []
    used = set()
    result = None
    for key in keys:
        if key[1] in used:
            continue
        res = greedy(chosen + [key])
        if res is not None:
            chosen.append(key)
            used.add(key[1])
            result = res
    if result is not None:
        return result
    res = linear_alignment(in_rows, in_cols, out_rows, out_cols)
    if res is not None:
        return res
    sys.stderr.write('warning: could not align sample rows; assuming prefix alignment\n')
    return list(range(m))


def _lin_round(v):
    return float('%.9g' % v)


def _simplicity(v):
    s = ('%.9g' % v).lstrip('-')
    return len(s.replace('.', '').strip('0'))


def linear_key(oc, in_rows, in_cols, out_rows, out_cols):
    """Hypothesise y = a*x + b without knowing the alignment; return
    (input_keys, output_keys, distinct) if a hypothesis is consistent."""
    ys = [to_num(r.get(oc)) for r in out_rows]
    if any(y is None for y in ys):
        return None
    yset = sorted(set(ys))
    if len(yset) < 2:
        return None
    ylo, yhi = yset[0], yset[-1]
    okeys_set = set(_lin_round(y) for y in yset)
    best = None
    for si, ic in enumerate(ordered_sources(oc, in_cols, out_cols)):
        xs = [to_num(r.get(ic)) for r in in_rows]
        xd = sorted(set(x for x in xs if x is not None))
        if len(xd) < 2 or len(xd) > 400:
            continue
        for i in range(len(xd)):
            for j in range(i + 1, len(xd)):
                for (x0, x1) in ((xd[i], xd[j]), (xd[j], xd[i])):
                    a = (yhi - ylo) / (x1 - x0)
                    b = ylo - a * x0
                    if a == 0:
                        continue
                    tset = set(_lin_round(a * x + b) for x in xd)
                    if okeys_set <= tset:
                        score = (_simplicity(a) + _simplicity(b), si)
                        if best is None or score < best[0]:
                            best = (score, ic, a, b)
    if best is None:
        return None
    _, ic, a, b = best
    ikeys = [None if to_num(r.get(ic)) is None else _lin_round(a * to_num(r.get(ic)) + b) for r in in_rows]
    okeys = [_lin_round(y) for y in ys]
    ic_cnt = Counter(ikeys)
    if any(ic_cnt[k] < c for k, c in Counter(okeys).items()):
        return None
    return ikeys, okeys, len(set(okeys))


def linear_alignment(in_rows, in_cols, out_rows, out_cols):
    n, m = len(in_rows), len(out_rows)
    if n > 80:
        return None
    for oc in out_cols:
        ys = [to_num(r.get(oc)) for r in out_rows]
        if any(y is None for y in ys) or len(set(ys)) < 2:
            continue
        j1 = next(j for j in range(m) if ys[j] != ys[0])
        for ic in in_cols:
            xs = [to_num(r.get(ic)) for r in in_rows]
            for i0 in range(n):
                if xs[i0] is None:
                    continue
                for i1 in range(i0 + 1, n):
                    if xs[i1] is None or xs[i1] == xs[i0]:
                        continue
                    a = (ys[j1] - ys[0]) / (xs[i1] - xs[i0])
                    b = ys[0] - a * xs[i0]
                    res = []
                    i = 0
                    for j in range(m):
                        while i < n and (xs[i] is None or not math.isclose(a * xs[i] + b, ys[j], rel_tol=1e-6, abs_tol=1e-6)):
                            i += 1
                        if i >= n:
                            break
                        res.append(i)
                        i += 1
                    if len(res) == m:
                        return res
    return None


# ---------------------------------------------------------------------------
# Column transformation inference
# ---------------------------------------------------------------------------
def decimals_of(y):
    if isinstance(y, str):
        s = y.strip()
    elif isinstance(y, float):
        s = repr(y)
    else:
        return 0
    if 'e' in s.lower():
        return None
    if '.' in s:
        return len(s.split('.', 1)[1])
    return 0


def try_linear(ic, aligned_in, ys, fmt):
    textual = fmt in ('csv', 'tsv')
    xs = [to_num(r.get(ic)) for r in aligned_in]
    pts = []
    for x, y in zip(xs, ys):
        if textual:
            yn = to_num(y) if isinstance(y, str) else None
            if x is None:
                if y != '':
                    return None
                continue
        else:
            yn = y if is_number(y) else None
            if x is None:
                if y is not None:
                    return None
                continue
        if yn is None:
            return None
        pts.append((float(x), float(yn)))
    if len(set(p[0] for p in pts)) < 2:
        return None
    k = len(pts)
    mx = sum(p[0] for p in pts) / k
    my = sum(p[1] for p in pts) / k
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    sxy = sum((p[0] - mx) * (p[1] - my) for p in pts)
    a = sxy / sxx
    b = my - a * mx
    decs = [decimals_of(y) for y in ys if not (textual and y == '') and y is not None]
    d_out = None if any(d is None for d in decs) else max(decs + [0])
    tol = (0.5 * 10 ** (-d_out) * 1.001) if d_out is not None and d_out < 15 else 0.0
    ymax = max(abs(p[1]) for p in pts)
    tol += 1e-9 * max(1.0, ymax)
    chosen = None
    for prec in range(0, 13):
        ar, br = round(a, prec), round(b, prec)
        if ar == 0:
            continue
        if all(abs(ar * x + br - y) <= tol for x, y in pts):
            chosen = (ar, br)
            break
    if chosen is None:
        return None
    a, b = float(chosen[0]), float(chosen[1])
    if textual:
        fmts = [{'kind': 'auto', 'round': None}]
        if d_out is not None:
            fmts.append({'kind': 'auto', 'round': d_out})
        fmts.append({'kind': 'float', 'round': None})
        if d_out is not None:
            fmts.append({'kind': 'float', 'round': d_out})
            if d_out > 0:
                fmts.append({'kind': 'fixed', 'round': None, 'digits': d_out})
    else:
        if all(isinstance(y, int) and not isinstance(y, bool) for y in ys if y is not None):
            fmts = [{'kind': 'int', 'round': None}]
        else:
            fmts = [{'kind': 'num', 'round': None}]
            if d_out is not None:
                fmts.append({'kind': 'num', 'round': d_out})
    for nf in fmts:
        spec = {'op': 'linear', 'src': ic, 'a': a, 'b': b, 'format': nf}
        fn = build_column(spec, fmt)
        ok = True
        for r, y in zip(aligned_in, ys):
            v = fn(r)
            if textual:
                if v != y:
                    ok = False
                    break
            elif not matches(v, y) or (nf['kind'] == 'num' and is_number(y) and not math.isclose(v, y, rel_tol=1e-12, abs_tol=1e-12)):
                ok = False
                break
        if ok:
            return spec
    return None


def try_affix(ic, aligned_in, ys, fmt):
    if not all(isinstance(y, str) for y in ys) or not ys:
        return None
    raw = [r.get(ic) for r in aligned_in]
    if any(v is None for v in raw):
        return None
    for norm in NORMS:
        ss = [apply_steps(tostr(v), norm) for v in raw]
        ref = next((j for j in range(len(ss)) if ss[j] != ''), None)
        if ref is None:
            continue
        s0, y0 = ss[ref], ys[ref]
        start = 0
        while True:
            k = y0.find(s0, start)
            if k < 0:
                break
            p, q = y0[:k], y0[k + len(s0):]
            if (p or q) and all(y == p + s + q for s, y in zip(ss, ys)):
                return {'op': 'str', 'src': ic, 'steps': norm + [['affix', p, q]]}
            start = k + 1
    return None


def try_split(ic, aligned_in, ys, fmt):
    if not all(isinstance(y, str) for y in ys) or not ys:
        return None
    raw = [r.get(ic) for r in aligned_in]
    if any(v is None for v in raw):
        return None
    strs = [tostr(v) for v in raw]
    for pre in ([], [['strip']]):
        base = [apply_steps(s, pre) for s in strs]
        for sep in SPLIT_SEPS:
            if not any(sep in s for s in base):
                continue
            maxp = max(len(s.split(sep)) for s in base)
            idxs = list(range(min(maxp, 8))) + [-1, -2]
            for idx in idxs:
                for norm in NORMS:
                    steps = pre + [['split', sep, idx]] + norm
                    if all(apply_steps(s, steps) == y for s, y in zip(strs, ys)):
                        return {'op': 'str', 'src': ic, 'steps': steps}
    return None


def try_concat(srcs, aligned_in, ys, fmt):
    if not all(isinstance(y, str) for y in ys) or not ys:
        return None
    for c1 in srcs:
        for c2 in srcs:
            if c1 == c2:
                continue
            for norm in NORMS:
                s1 = [apply_steps(tostr(r.get(c1)), norm) for r in aligned_in]
                s2 = [apply_steps(tostr(r.get(c2)), norm) for r in aligned_in]
                sep = None
                ok = True
                for a, b, y in zip(s1, s2, ys):
                    if len(y) < len(a) + len(b) or not y.startswith(a) or not y.endswith(b):
                        ok = False
                        break
                    mid = y[len(a):len(y) - len(b)]
                    if sep is None:
                        sep = mid
                    elif sep != mid:
                        ok = False
                        break
                if ok and sep is not None and any(a and b for a, b in zip(s1, s2)):
                    parts = [{'col': c1, 'steps': norm}]
                    if sep:
                        parts.append({'lit': sep})
                    parts.append({'col': c2, 'steps': norm})
                    return {'op': 'concat', 'parts': parts}
    return None


def infer_column(oc, in_cols, out_cols, aligned_in, ys, fmt):
    srcs = ordered_sources(oc, in_cols, out_cols)
    same = [oc] if oc in in_cols else []
    others = [c for c in srcs if c != oc]
    m = len(ys)

    def chk(spec):
        return spec if check_col(spec, fmt, aligned_in, ys) else None

    if m == 0:
        if same:
            return {'op': 'copy', 'src': oc}
        return {'op': 'const', 'value': None}
    for c in same:
        s = chk({'op': 'copy', 'src': c})
        if s:
            return s
        for norm in NORMS[1:]:
            s = chk({'op': 'str', 'src': c, 'steps': norm})
            if s:
                return s
    all_equal = all(veq(y, ys[0]) for y in ys)
    if all_equal and m >= 2:
        return {'op': 'const', 'value': ys[0]}
    for c in others:
        s = chk({'op': 'copy', 'src': c})
        if s:
            return s
    for c in others:
        for norm in NORMS[1:]:
            s = chk({'op': 'str', 'src': c, 'steps': norm})
            if s:
                return s
    for c in srcs:
        s = try_linear(c, aligned_in, ys, fmt)
        if s:
            return s
    for c in srcs:
        s = try_affix(c, aligned_in, ys, fmt)
        if s:
            return s
    for c in srcs:
        s = try_split(c, aligned_in, ys, fmt)
        if s:
            return s
    s = try_concat(srcs, aligned_in, ys, fmt)
    if s:
        return s
    if all_equal:
        return {'op': 'const', 'value': ys[0]}
    return None


def fallback_column(oc, in_cols, ys):
    sys.stderr.write('warning: could not infer transformation for column %r\n' % oc)
    if oc in in_cols:
        return {'op': 'copy', 'src': oc}
    return {'op': 'const', 'value': ys[0] if ys else None}


# ---------------------------------------------------------------------------
# Filter inference
# ---------------------------------------------------------------------------
def _num_const(c):
    if isinstance(c, float) and c.is_integer() and abs(c) < 1e15:
        return int(c)
    return c


def choose_threshold(lo, hi):
    """Pick the 'roundest' number c in [lo, hi] (lo < hi)."""
    for k2 in range(30, -26, -1):
        k = k2 // 2
        # even k2: step = 10**k ; odd k2: step = 5 * 10**k (rounder than 10**k)
        step = 10.0 ** k if k2 % 2 == 0 else 5 * 10.0 ** k
        first = math.ceil(lo / step - 1e-9)
        last = math.floor(hi / step + 1e-9)
        if first > last:
            continue
        cands = []
        for t in range(int(first), int(last) + 1):
            c = round(t * step, max(0, -k))
            if lo - 1e-12 <= c <= hi + 1e-12:
                cands.append(c)
            if len(cands) > 50:
                break
        if not cands:
            continue
        mid = (lo + hi) / 2.0
        cands.sort(key=lambda c: (abs(c - mid), -c))
        c = cands[0]
        if abs(c - lo) <= 1e-12 * max(1.0, abs(lo)):
            c = lo
        if abs(c - hi) <= 1e-12 * max(1.0, abs(hi)):
            c = hi
        return c
    return hi


class Atom(object):
    __slots__ = ('mask', 'cost', 'node', 'order')

    def __init__(self, mask, cost, node, order):
        self.mask = mask
        self.cost = cost
        self.node = node
        self.order = order


NEIGHBOR_COST = 0.35
SEQ_THRESHOLD_PENALTY = 0.4


def neighbor_view(rows, rel):
    n = len(rows)
    return [rows[i + rel] if 0 <= i + rel < n else None for i in range(n)]


def eval_mask(node, rows, prevs=None, nexts=None, states=None):
    f = build_filter(node)
    m = 0
    for i, r in enumerate(rows):
        if f(r, prevs[i] if prevs else None, nexts[i] if nexts else None, states[i] if states else None):
            m |= 1 << i
    return m


def build_atoms(in_rows, in_cols, fmt, K=0, neighbors=False):
    n = len(in_rows)
    full = (1 << n) - 1
    textual = fmt in ('csv', 'tsv')
    raw = []
    rels = (0, -1, 1) if neighbors else (0,)
    for rel in rels:
        view = in_rows if rel == 0 else neighbor_view(in_rows, rel)
        extra = 0.0 if rel == 0 else NEIGHBOR_COST

        def mk(d):
            if rel:
                d['rel'] = rel
            return d
        for ci in in_cols:
            vals = [None if r is None else r.get(ci) for r in view]
            groups = {}
            gorder = []
            for i, v in enumerate(vals):
                k = canon(v)
                if k not in groups:
                    groups[k] = [v, 0]
                    gorder.append(k)
                groups[k][1] |= 1 << i
            nn = [v for v in vals if v is not None]
            if textual:
                is_bool = bool(nn) and all(isinstance(v, str) and v.strip().lower() in ('true', 'false') for v in nn)
            else:
                is_bool = all(isinstance(v, bool) for v in nn) and bool(nn)
            nums = [to_num(v) for v in vals]
            present = [v for v in nn if not (isinstance(v, str) and v.strip() == '')]
            numeric = (not is_bool) and len(present) > 0 and all(to_num(v) is not None for v in present)
            ng = len(gorder)
            for k in gorder[:400]:
                v, mask = groups[k]
                if rel and v is None:
                    continue
                cnt = popcount(mask)
                if is_bool:
                    cost = 0.9
                elif cnt == 1 and ng > 2:
                    cost = 2.5
                elif numeric:
                    cost = 1.2
                else:
                    cost = 1.0
                raw.append((mask, cost + extra, mk({'type': 'atom', 'col': ci, 'cmp': '==', 'value': v, 'num': False})))
                raw.append((full & ~mask, cost + 0.05 + extra, mk({'type': 'atom', 'col': ci, 'cmp': '!=', 'value': v, 'num': False})))
            if rel == 0 and not numeric and not is_bool and 3 <= ng <= 20 and ng * 2 <= len(vals):
                # derived set-membership atoms (expressed as OR of == / AND of !=)
                in_kept = [k for k in gorder if groups[k][1] & K]
                pure = [k for k in gorder if groups[k][1] & ~K & full == 0]
                for sel in (in_kept, pure):
                    if 2 <= len(sel) < ng:
                        mask = 0
                        for k in sel:
                            mask |= groups[k][1]
                        rest = [k for k in gorder if k not in sel]
                        if len(sel) <= len(rest):
                            node = {'type': 'or', 'args': [
                                {'type': 'atom', 'col': ci, 'cmp': '==', 'value': groups[k][0], 'num': False} for k in sel]}
                            cost = 1.0 + 0.4 * (len(sel) - 1)
                        else:
                            node = {'type': 'and', 'args': [
                                {'type': 'atom', 'col': ci, 'cmp': '!=', 'value': groups[k][0], 'num': False} for k in rest]}
                            cost = 1.05 + 0.4 * (len(rest) - 1)
                        if len(rest) == 1:
                            node = node['args'][0]
                        raw.append((mask, cost, node))
            if numeric:
                base = [to_num(r.get(ci)) for r in in_rows]
                seq_col = neighbors and len(base) >= 3 and None not in base and all(
                    b > a for a, b in zip(base, base[1:]))
                distinct = sorted(set(x for x in nums if x is not None))
                for lo, hi in zip(distinct, distinct[1:]):
                    c = choose_threshold(lo, hi)
                    ge = 0
                    le = 0
                    for i, x in enumerate(nums):
                        if x is None:
                            continue
                        if x >= hi:
                            ge |= 1 << i
                        else:
                            le |= 1 << i
                    if c == lo:
                        ge_node = mk({'type': 'atom', 'col': ci, 'cmp': '>', 'value': _num_const(c), 'num': True})
                        le_node = mk({'type': 'atom', 'col': ci, 'cmp': '<=', 'value': _num_const(c), 'num': True})
                    else:
                        ge_node = mk({'type': 'atom', 'col': ci, 'cmp': '>=', 'value': _num_const(c), 'num': True})
                        le_node = mk({'type': 'atom', 'col': ci, 'cmp': '<', 'value': _num_const(c), 'num': True})
                    # tie-break: prefer the column whose kept/dropped values are
                    # most clearly separated (gap relative to the column range)
                    span = distinct[-1] - distinct[0]
                    tcost = 1.0 + 0.001 * (1.0 - ((hi - lo) / span if span > 0 else 0.0)) + extra
                    if seq_col:
                        # thresholds on a strictly increasing (id/sequence-like)
                        # column only encode row positions in the sample
                        tcost += SEQ_THRESHOLD_PENALTY
                    raw.append((ge, tcost, ge_node))
                    raw.append((le, tcost, le_node))
    if neighbors:
        prevs = neighbor_view(in_rows, -1)
        nexts = neighbor_view(in_rows, 1)
        for rel in (-1, 1):
            for ci in in_cols:
                for neg in (False, True):
                    node = {'type': 'same', 'col': ci, 'rel': rel, 'neg': neg}
                    raw.append((eval_mask(node, in_rows, prevs, nexts), 1.3 + (0.05 if neg else 0.0) + (0.02 if rel > 0 else 0.0), node))
                    # variant where a missing neighbor (first/last row) gives the
                    # opposite outcome, e.g. "value != prev.value" is false when
                    # there is no previous row
                    node = {'type': 'same', 'col': ci, 'rel': rel, 'neg': neg, 'miss': not neg}
                    raw.append((eval_mask(node, in_rows, prevs, nexts), 1.38 + (0.05 if neg else 0.0) + (0.02 if rel > 0 else 0.0), node))
    best = {}
    for idx, (mask, cost, node) in enumerate(raw):
        if mask == 0 or mask == full:
            continue
        cur = best.get(mask)
        if cur is None or cost < cur.cost:
            best[mask] = Atom(mask, cost, node, idx)
    atoms = sorted(best.values(), key=lambda a: (a.cost, a.order))
    build_atoms.last_all = [Atom(m, c, nd, i) for i, (m, c, nd) in enumerate(raw) if m not in (0, full)]
    return atoms


def _prune(cands, better):
    """Remove atoms dominated by another (better(b, a) => b at least as good as a)."""
    res = []
    for a in cands:
        dom = False
        for b in cands:
            if b is not a and better(b, a) and (b.cost < a.cost or (b.cost == a.cost and (
                    b.mask != a.mask or b.order < a.order))):
                dom = True
                break
        if not dom:
            res.append(a)
    return res


def search_filter(atoms, K, full):
    D = full & ~K
    best = [float('inf'), None]

    def consider(cost, node):
        if cost < best[0] - 1e-9:
            best[0] = cost
            best[1] = node

    for a in atoms:
        if a.mask == K:
            consider(a.cost, a.node)
            break
    sup = [a for a in atoms if a.mask & K == K]
    sup = _prune(sup, lambda b, a: (b.mask & a.mask) == b.mask)[:80]
    sub = [a for a in atoms if a.mask & D == 0]
    sub = _prune(sub, lambda b, a: (b.mask | a.mask) == b.mask)[:80]

    def AND(*xs):
        return {'type': 'and', 'args': [x.node for x in xs]}

    def OR(*xs):
        return {'type': 'or', 'args': [x.node for x in xs]}

    ls, lb = len(sup), len(sub)
    for i in range(ls):
        for j in range(i + 1, ls):
            if sup[i].mask & sup[j].mask == K:
                consider(sup[i].cost + sup[j].cost, AND(sup[i], sup[j]))
    for i in range(lb):
        for j in range(i + 1, lb):
            if sub[i].mask | sub[j].mask == K:
                consider(sub[i].cost + sub[j].cost, OR(sub[i], sub[j]))
    if best[0] <= 2.0 + 0.01:
        return best[1]
    s3 = sup[:40]
    for i in range(len(s3)):
        for j in range(i + 1, len(s3)):
            mij = s3[i].mask & s3[j].mask
            cij = s3[i].cost + s3[j].cost
            for k in range(j + 1, len(s3)):
                if mij & s3[k].mask == K:
                    consider(cij + s3[k].cost, AND(s3[i], s3[j], s3[k]))
    b3 = sub[:40]
    for i in range(len(b3)):
        for j in range(i + 1, len(b3)):
            mij = b3[i].mask | b3[j].mask
            cij = b3[i].cost + b3[j].cost
            for k in range(j + 1, len(b3)):
                if mij | b3[k].mask == K:
                    consider(cij + b3[k].cost, OR(b3[i], b3[j], b3[k]))
    # (a | b) & c
    for c in sup[:30]:
        Dc = D & c.mask
        P = [a for a in atoms if a.mask & Dc == 0 and a.mask & K != K]
        P = _prune(P, lambda b, a: (b.mask | a.mask) == b.mask)[:40]
        for i in range(len(P)):
            for j in range(i + 1, len(P)):
                if (P[i].mask | P[j].mask) & K == K:
                    consider(c.cost + P[i].cost + P[j].cost,
                             {'type': 'and', 'args': [OR(P[i], P[j]), c.node]})
    # (a & b) | c
    for c in sub[:30]:
        Kc = K & ~c.mask
        Q = [a for a in atoms if a.mask & Kc == Kc and a.mask & D != 0]
        Q = _prune(Q, lambda b, a: (b.mask & a.mask) == b.mask)[:40]
        for i in range(len(Q)):
            for j in range(i + 1, len(Q)):
                if (Q[i].mask & Q[j].mask) & D == 0:
                    consider(c.cost + Q[i].cost + Q[j].cost,
                             {'type': 'or', 'args': [AND(Q[i], Q[j]), c.node]})
    if best[1] is not None:
        return best[1]
    return greedy_filter(atoms, K, full)


def greedy_filter(atoms, K, full):
    D = full & ~K
    terms = []
    remaining = K
    while remaining:
        r = (remaining & -remaining).bit_length() - 1
        cands = [a for a in atoms if (a.mask >> r) & 1]
        cur = full
        term = []
        while cur & D:
            bestA = None
            bestKey = None
            for a in cands:
                excl = popcount(cur & D & ~a.mask)
                if excl == 0:
                    continue
                key = (-excl, -popcount(cur & a.mask & remaining), a.cost, a.order)
                if bestKey is None or key < bestKey:
                    bestKey, bestA = key, a
            if bestA is None:
                break
            term.append(bestA)
            cur &= bestA.mask
        remaining &= ~cur
        remaining &= ~(1 << r)
        if term:
            terms.append(term)
    if not terms:
        return None
    nodes = [t[0].node if len(t) == 1 else {'type': 'and', 'args': [a.node for a in t]} for t in terms]
    return nodes[0] if len(nodes) == 1 else {'type': 'or', 'args': nodes}


def infer_filter(in_rows, in_cols, kept, fmt, out_cols=()):
    n = len(in_rows)
    if n == 0:
        return None
    full = (1 << n) - 1
    K = 0
    for i in kept:
        K |= 1 << i
    if K == full:
        return None
    if K == 0:
        return {'type': 'const', 'value': False}
    atoms = build_atoms(in_rows, in_cols, fmt, K, neighbors=True)
    node = search_filter(atoms, K, full)
    D = full & ~K
    if node is not None and n <= 10 and not any(
            a.get('num') and a['cmp'] in ('<', '<=', '>', '>=') for a in _iter_atoms(node)) and (
            node['type'] == 'atom' or (
            node['type'] == 'and' and all(a['type'] == 'atom' for a in node['args']))):
        # Tiny sample: a dropped row often shows several "reasons" at once;
        # include every cheap, natural explanation coming from columns that
        # were removed from the output (typical filter-only columns).
        used = set(a['col'] for a in _iter_atoms(node))
        extra = []
        for a in sorted(build_atoms.last_all, key=lambda a: (a.cost, a.order)):
            col = a.node.get('col')
            if (a.node['type'] == 'atom' and not a.node.get('rel') and a.cost <= 1.01 and col not in used and col not in out_cols
                    and a.mask & K == K and D & ~a.mask):
                used.add(col)
                extra.append(a.node)
        if extra:
            args = node['args'] if node['type'] == 'and' else [node]
            node = {'type': 'and', 'args': args + extra}
    if node is not None:
        refine_thresholds(node, in_rows, K)
    return node


def _iter_atoms(node):
    if node['type'] in ('and', 'or'):
        for a in node['args']:
            for x in _iter_atoms(a):
                yield x
    elif node['type'] == 'atom':
        yield node


def refine_thresholds(root, rows, K):
    """Widen each numeric threshold to the full range consistent with the
    sample and pick the 'roundest' constant inside it."""

    prevs = neighbor_view(rows, -1)
    nexts = neighbor_view(rows, 1)

    def fits():
        return eval_mask(root, rows, prevs, nexts) == K

    for atom in _iter_atoms(root):
        if not atom.get('num') or atom['cmp'] not in ('<', '<=', '>', '>='):
            continue
        orig = dict(atom)
        vals = sorted(set(x for x in (to_num(r.get(atom['col'])) for r in rows) if x is not None))
        if len(vals) < 2:
            continue
        upper = atom['cmp'] in ('<', '<=')
        c0 = atom['value']
        if upper:
            # mask: x <= vals[t]; current t = last value satisfying the atom
            inside = [i for i, v in enumerate(vals) if (v < c0 if atom['cmp'] == '<' else v <= c0)]
        else:
            inside = [i for i, v in enumerate(vals) if (v > c0 if atom['cmp'] == '>' else v >= c0)]
        if not inside:
            continue
        t0 = inside[-1] if upper else inside[0]

        def set_t(t):
            atom['cmp'] = '<=' if upper else '>='
            atom['value'] = _num_const(vals[t])

        lo_t = hi_t = t0
        while lo_t - 1 >= 0:
            set_t(lo_t - 1)
            if not fits():
                break
            lo_t -= 1
        while hi_t + 1 < len(vals):
            set_t(hi_t + 1)
            if not fits():
                break
            hi_t += 1
        if upper:
            L = vals[lo_t]
            H = vals[hi_t + 1] if hi_t + 1 < len(vals) else vals[hi_t]
            ops = ('<=', '<')
        else:
            L = vals[lo_t - 1] if lo_t - 1 >= 0 else vals[lo_t]
            H = vals[hi_t]
            ops = ('>=', '>')
        c = _num_const(choose_threshold(L, H) if L < H else L)
        done = False
        for op in ops:
            atom['cmp'] = op
            atom['value'] = c
            if fits():
                done = True
                break
        if not done:
            atom.clear()
            atom.update(orig)


# ---------------------------------------------------------------------------
# Code generation
# ---------------------------------------------------------------------------
def find_sample(sample_dir):
    for ext in ('csv', 'tsv', 'jsonl', 'json'):
        ip = os.path.join(sample_dir, 'input.' + ext)
        op = os.path.join(sample_dir, 'output.' + ext)
        if os.path.isfile(ip) and os.path.isfile(op):
            return ext, ip, op
    raise SystemExit('error: sample directory must contain input.{ext} and output.{ext} '
                     '(ext in csv, tsv, jsonl, json)')


# ---------------------------------------------------------------------------
# Stateful (cross-row) column inference
# ---------------------------------------------------------------------------
MAX_WINDOW = 64
MAX_STATES = 16


def approximate(spec, aligned_in, ys):
    """True if a per-row linear fit only matches the sample thanks to
    rounding (non-negligible residuals) -- a stateful rule may fit exactly."""
    if spec.get('op') != 'linear':
        return False
    for r, y in zip(aligned_in, ys):
        x = to_num(r.get(spec['src']))
        yv = to_num(y) if isinstance(y, str) else (y if is_number(y) else None)
        if x is None or yv is None:
            continue
        v = spec['a'] * x + spec['b']
        if abs(v - yv) > 1e-9 * max(1.0, abs(yv)):
            return True
    return False


def run_feature(fspec, rows):
    F = RT['_Feature'](fspec)
    st = F.init()
    out = []
    prev = None
    for r in rows:
        out.append(F.step(st, r, prev))
        prev = r
    return out


def numeric_cols(rows, cols):
    res = []
    for c in cols:
        present = [r.get(c) for r in rows]
        present = [v for v in present if v is not None and not isinstance(v, bool)
                   and not (isinstance(v, str) and v.strip() == '')]
        if present and all(to_num(v) is not None for v in present):
            res.append(c)
    return res


def ys_numeric(ys, fmt):
    textual = fmt in ('csv', 'tsv')
    vals = []
    for y in ys:
        if textual:
            if y == '':
                vals.append(None)
                continue
            v = to_num(y)
        else:
            if y is None:
                vals.append(None)
                continue
            v = y if is_number(y) else None
        if v is None:
            return None
        vals.append(v)
    if sum(1 for v in vals if v is not None) < 2:
        return None
    return vals


class StatefulInferer(object):
    def __init__(self, fmt, in_rows, in_cols, align, aligned_in):
        self.fmt = fmt
        self.in_cols = in_cols
        self.num_cols = numeric_cols(in_rows, in_cols)
        n, m = len(in_rows), len(aligned_in)
        # stage sequences: (stage, rows, positions of output rows in sequence)
        self.stages = [('post', aligned_in, list(range(m)))]
        if n != m:
            self.stages.append(('pre', in_rows, list(align)))
        self.cache = {}
        self._conds = {}

    def values(self, fspec, stage):
        key = (json.dumps(fspec, sort_keys=True), stage[0])
        v = self.cache.get(key)
        if v is None:
            allv = run_feature(fspec, stage[1])
            v = [allv[i] for i in stage[2]]
            self.cache[key] = v
        return v

    def fit(self, fspec, stage, ys, identity):
        xs = self.values(fspec, stage)
        if sum(1 for x in xs if x is not None) < 2:
            return None
        rows = [{'__f': x} for x in xs]
        try:
            spec = try_linear('__f', rows, ys, self.fmt)
        except (ZeroDivisionError, OverflowError, ValueError):
            return None
        if spec is None:
            return None
        if identity and not (spec['a'] == 1 and spec['b'] == 0):
            return None
        return spec

    def numeric_specs(self, L, with_pred):
        res = [{'kind': 'cum', 'agg': 'count'}]
        for c in self.num_cols:
            res.append({'kind': 'cum', 'agg': 'sum', 'src': c})
            res.append({'kind': 'cum', 'agg': 'mean', 'src': c})
        for W in range(2, min(MAX_WINDOW, L - 1) + 1):
            for c in self.num_cols:
                for agg in ('sum', 'mean'):
                    res.append({'kind': 'win', 'agg': agg, 'src': c, 'W': W, 'partial': True})
                for agg in ('mean', 'sum'):
                    res.append({'kind': 'win', 'agg': agg, 'src': c, 'W': W, 'partial': False})
        if with_pred:
            for node in self.pred_atoms():
                res.append({'kind': 'cum', 'agg': 'count', 'pred': node})
            for W in range(2, min(MAX_WINDOW, L - 1) + 1):
                for node in self.pred_atoms()[:30]:
                    res.append({'kind': 'win', 'agg': 'count', 'pred': node, 'W': W, 'partial': True})
        return res

    def pred_atoms(self):
        if 'pred' not in self._conds:
            rows = self.stages[-1][1]
            self._conds['pred'] = [a.node for a in build_atoms(rows, self.in_cols, self.fmt)[:60]]
        return self._conds['pred']

    def try_numeric(self, ys, identity, with_pred):
        for stage in self.stages:
            L = len(stage[1])
            for fs in self.numeric_specs(L, with_pred):
                spec = self.fit(fs, stage, ys, identity)
                if spec is not None:
                    return dict(fs, stage=stage[0]), spec
        return None

    def cond_candidates(self, stage, with_prev=False):
        key = (stage[0], with_prev)
        if key in self._conds:
            return self._conds[key]
        rows = stage[1]
        atoms = build_atoms(rows, self.in_cols, self.fmt)[:150]
        nodes = [a.node for a in atoms]
        nodes += [{'type': 'same', 'col': c, 'rel': -1, 'neg': True} for c in self.in_cols]
        for d in ('rise', 'any', 'fall'):
            nodes += [{'type': 'edge', 'pred': a.node, 'dir': d} for a in atoms]
        if with_prev:
            pa = build_atoms(rows, self.in_cols, self.fmt, neighbors=True)
            nodes += [a.node for a in pa if a.node.get('rel') == -1][:150]
        prevs = [rows[i - 1] if i else None for i in range(len(rows))]
        res = []
        seen = set()
        for nd in nodes:
            mk = eval_mask(nd, rows, prevs)
            if mk in seen:
                continue
            seen.add(mk)
            res.append((mk, nd))
        self._conds[key] = res
        return res

    def try_seg(self, ys):
        textual = self.fmt in ('csv', 'tsv')
        affix = None
        nums = ys_numeric(ys, self.fmt)
        if nums is None and all(isinstance(y, str) for y in ys):
            p = _common_prefix(ys).rstrip('0123456789+-')
            q = _common_prefix([y[::-1] for y in ys])[::-1].lstrip('0123456789')
            mids = [y[len(p):len(y) - len(q)] for y in ys]
            if (p or q) and all(mid.isdigit() and (mid == '0' or not mid.startswith('0')) for mid in mids):
                nums = [int(mid) for mid in mids]
                affix = (p, q)
        if nums is None or any(v is None or float(v) != int(v) for v in nums):
            return None
        nums = [int(v) for v in nums]
        if len(set(nums)) < 2:
            return None
        for stage in self.stages:
            rows, idx = stage[1], stage[2]
            if stage[0] == 'post' and any(b - a not in (0, 1) for a, b in zip(nums, nums[1:])):
                continue
            for mk, nd in self.cond_candidates(stage):
                C = []
                c = 0
                for i in range(len(rows)):
                    c += (mk >> i) & 1
                    C.append(c)
                init = nums[0] - C[idx[0]]
                if all(nums[k] == init + C[i] for k, i in enumerate(idx)):
                    fs = {'kind': 'seg', 'cond': nd, 'init': init, 'step': 1, 'stage': stage[0]}
                    if affix is not None:
                        return fs, {'op': 'feat', 'mode': 'affix', 'p': affix[0], 'q': affix[1]}
                    if textual:
                        spec = {'op': 'linear', 'a': 1.0, 'b': 0.0, 'format': {'kind': 'auto', 'round': None}}
                    else:
                        spec = {'op': 'linear', 'a': 1.0, 'b': 0.0, 'format': {'kind': 'int', 'round': None}}
                    return fs, spec
        return None

    def mode_candidates(self, stage):
        """(mask, cost, node) candidates for state-machine transition rules,
        cheapest first; one entry per distinct mask."""
        key = ('mode', stage[0])
        if key in self._conds:
            return self._conds[key]
        rows = stage[1]
        n = len(rows)
        seq = set()
        for c in self.in_cols:
            xs = [to_num(r.get(c)) for r in rows]
            if n >= 3 and None not in xs and all(y > x for x, y in zip(xs, xs[1:])):
                seq.add(c)
        raw = []
        atoms = build_atoms(rows, self.in_cols, self.fmt)
        base_all = list(getattr(build_atoms, 'last_all', []))
        base = []
        for a in atoms:
            cost = a.cost + (SEQ_THRESHOLD_PENALTY if a.node.get('col') in seq else 0.0)
            base.append((a.mask, cost, a.node, True))
        prevs = [rows[i - 1] if i else None for i in range(n)]
        for mk, cost, nd, _ in base:
            raw.append((mk, cost, nd, True))
        for mk, cost, nd, _ in base[:120]:
            for d, extra in (('rise', 0.3), ('fall', 0.3), ('any', 0.35)):
                e = {'type': 'edge', 'pred': nd, 'dir': d}
                raw.append((eval_mask(e, rows, prevs), cost + extra, e, False))
        for c in self.in_cols:
            nd = {'type': 'same', 'col': c, 'rel': -1, 'neg': True}
            raw.append((eval_mask(nd, rows, prevs), 1.3 + (0.4 if c in seq else 0.0), nd, False))
        for c in self.num_cols:
            if c in seq:
                continue
            for cmp, cost in (('<', 1.15), ('>', 1.15), ('<=', 1.25), ('>=', 1.25)):
                nd = {'type': 'delta', 'col': c, 'cmp': cmp}
                raw.append((eval_mask(nd, rows, prevs), cost, nd, False))
        pa = build_atoms(rows, self.in_cols, self.fmt, neighbors=True)
        for a in pa:
            if a.node.get('rel') == -1:
                raw.append((a.mask, a.cost + (SEQ_THRESHOLD_PENALTY if a.node.get('col') in seq else 0.0), a.node, False))
        best = {}
        for i, (mk, cost, nd, plain) in enumerate(raw):
            cur = best.get(mk)
            if cur is None or cost < cur[1] - 1e-12:
                best[mk] = (mk, cost, nd, plain, i)
        res = sorted(best.values(), key=lambda t: (t[1], t[4]))
        res = [(t[0], t[1], t[2], t[3]) for t in res]
        self._conds[key] = res
        # all plain (stateless) atoms, not deduplicated by mask: band search
        # must be able to pair atoms over the same column
        allp = []
        for a in base_all:
            nd = a.node
            if nd.get('num') and nd.get('type') == 'atom' and not nd.get('rel'):
                allp.append((a.mask, a.cost + (SEQ_THRESHOLD_PENALTY if nd.get('col') in seq else 0.0), nd, True))
        self._conds[('plain',) + key] = sorted(allp, key=lambda t: t[1])
        return res

    def try_mode(self, ys):
        labels = []
        for y in ys:
            if not any(veq(y, l) and type(y) is type(l) for l in labels):
                labels.append(y)
        if len(labels) < 2 or len(labels) > MAX_STATES:
            return None
        # stateful rules need enough rows per label to be trustworthy; a clean
        # stateless partition (threshold bands) is accepted on any sample size
        sparse = len(labels) * 2 > len(ys) + 1
        for stage in self.stages:
            rows, idx = stage[1], stage[2]
            if idx != list(range(len(rows))):
                continue
            cands = self.mode_candidates(stage)
            # 1) a clean stateless partition (e.g. threshold bands)
            r = self._stateless_rules(rows, ys, labels, cands,
                                      self._conds.get(('plain', 'mode', stage[0]), []))
            seq_fallback = None
            if r is not None:
                fs = {'kind': 'mode', 'rules': r, 'init': labels[0], 'stage': stage[0]}
                got = run_feature(fs, rows)
                if all(veq(g, y) for g, y in zip(got, ys)):
                    # a partition on a strictly increasing (id/sequence-like)
                    # column only encodes row positions of the sample: prefer
                    # a genuine state machine over the data values if one fits
                    if sparse or not self._uses_seq_col(r, rows):
                        return fs, {'op': 'feat', 'mode': 'raw'}
                    seq_fallback = fs
            if sparse:
                continue
            # 2) transition rules (cheapest over all initial states)
            best = None
            for init in labels:
                res = self._mode_rules(rows, ys, labels, cands, init)
                if res is None:
                    continue
                rules, cost = res
                fs = {'kind': 'mode', 'rules': rules, 'init': init, 'stage': stage[0]}
                got = run_feature(fs, rows)
                if all(veq(g, y) for g, y in zip(got, ys)) and (best is None or cost < best[0] - 1e-9):
                    best = (cost, fs)
            # 3) two-state toggle: one event flips the state
            if len(labels) == 2:
                for init in labels:
                    prevstate = [init] + list(ys[:-1])
                    change = 0
                    for i in range(len(rows)):
                        if not veq(ys[i], prevstate[i]):
                            change |= 1 << i
                    if change == 0:
                        continue
                    for mk, cost, nd, _ in cands:
                        if mk != change:
                            continue
                        a, b = labels
                        rules = [[{'type': 'and', 'args': [{'type': 'state', 'cmp': '==', 'value': a}, nd]}, b],
                                 [{'type': 'and', 'args': [{'type': 'state', 'cmp': '==', 'value': b}, nd]}, a]]
                        fs = {'kind': 'mode', 'rules': rules, 'init': init, 'stage': stage[0]}
                        got = run_feature(fs, rows)
                        tc = cost + 0.5
                        if all(veq(g, y) for g, y in zip(got, ys)) and (best is None or tc <= best[0] + 1e-9):
                            best = (tc, fs)
                        break
            if best is not None and seq_fallback is not None and self._uses_seq_col(best[1]['rules'], rows):
                best = None
            if best is not None:
                return self._inclusive_resets(best[1], rows, ys), {'op': 'feat', 'mode': 'raw'}
            if seq_fallback is not None:
                return seq_fallback, {'op': 'feat', 'mode': 'raw'}
        return None

    def _uses_seq_col(self, rules, rows):
        n = len(rows)
        if n < 3:
            return False
        seq = set()
        for c in self.in_cols:
            xs = [to_num(r.get(c)) for r in rows]
            if None not in xs and all(y > x for x, y in zip(xs, xs[1:])):
                seq.add(c)
        if not seq:
            return False

        def walk(nd):
            if not isinstance(nd, dict):
                return False
            if nd.get('type') in ('atom', 'gap') and nd.get('col') in seq:
                return True
            for a in nd.get('args', []) or []:
                if walk(a):
                    return True
            for k in ('arg', 'pred'):
                if k in nd and walk(nd[k]):
                    return True
            return False
        return any(walk(c) for c, _lab in rules)

    @staticmethod
    def _inclusive_resets(fs, rows, ys):
        """Sticky state machines (hysteresis) are conventionally written with
        inclusive bounds on both sides ("v >= hi -> up", "v <= lo -> down").
        When the sample cannot tell `v < c` from `v <= c` (no sample value
        equals c), prefer the inclusive form for the downward threshold."""
        def flip(nd):
            if nd.get('type') == 'atom' and nd.get('num') and nd.get('cmp') == '<' and not nd.get('rel'):
                c = nd['value']
                col = nd['col']
                if any(to_num(r.get(col)) == c for r in rows):
                    return nd
                return dict(nd, cmp='<=')
            if nd.get('type') == 'and':
                return dict(nd, args=[flip(a) for a in nd['args']])
            return nd
        new = dict(fs, rules=[[flip(c), lab] for c, lab in fs['rules']])
        if new == fs:
            return fs
        got = run_feature(new, rows)
        if all(veq(g, y) for g, y in zip(got, ys)):
            return new
        return fs

    def _stateless_rules(self, rows, ys, labels, cands, allplain=()):
        L = len(rows)
        plain = [(mk, cost, nd) for mk, cost, nd, pl in cands if pl and cost < 2.0]
        bands = self._band_rules(ys, labels, allplain)
        if bands is not None:
            return bands
        rules = []
        for lab in labels:
            must = 0
            for i in range(L):
                if veq(ys[i], lab):
                    must |= 1 << i
            found = None
            for mk, cost, nd in plain:
                if mk == must:
                    found = nd
                    break
            if found is None:
                sup = [(mk, cost, nd) for mk, cost, nd in plain if mk & must == must and nd.get('num')]
                bestc = None
                for i in range(len(sup)):
                    for j in range(i + 1, len(sup)):
                        a, b = sup[i], sup[j]
                        if a[2]['col'] != b[2]['col'] or a[0] & b[0] != must:
                            continue
                        c = a[1] + b[1]
                        if bestc is None or c < bestc - 1e-12:
                            bestc = c
                            found = {'type': 'and', 'args': [a[2], b[2]]}
            if found is None:
                return None
            rules.append([found, lab])
        return rules

    def _band_rules(self, ys, labels, allplain):
        """Threshold bands: every label is a range of one numeric column
        (single threshold or a same-column lower/upper pair)."""
        L = len(ys)
        musts = []
        for lab in labels:
            m = 0
            for i in range(L):
                if veq(ys[i], lab):
                    m |= 1 << i
            musts.append(m)
        cols = []
        for mk, cost, nd, pl in allplain:
            if nd['col'] not in cols:
                cols.append(nd['col'])
        best = None
        for col in cols:
            ats = [(mk, cost, nd) for mk, cost, nd, pl in allplain if nd['col'] == col]
            lower = [t for t in ats if t[2]['cmp'] in ('>', '>=')]
            upper = [t for t in ats if t[2]['cmp'] in ('<', '<=')]
            rules = []
            total = 0.0
            for lab, must in zip(labels, musts):
                found = None
                fc = None
                for mk, cost, nd in ats:
                    if mk == must and (fc is None or cost < fc - 1e-12):
                        found, fc = nd, cost
                if found is None:
                    for a in lower:
                        if a[0] & must != must:
                            continue
                        for b in upper:
                            if a[0] & b[0] == must:
                                c = a[1] + b[1]
                                if fc is None or c < fc - 1e-12:
                                    fc = c
                                    found = {'type': 'and', 'args': [a[2], b[2]]}
                if found is None:
                    rules = None
                    break
                rules.append([found, lab])
                total += fc
            if rules is not None and (best is None or total < best[0] - 1e-12):
                best = (total, rules)
        return None if best is None else best[1]

    def _mode_rules(self, rows, ys, labels, cands, init):
        L = len(rows)
        prevstate = [init] + list(ys[:-1])
        scands = []
        for lab in labels:
            for cmp, c in (('==', 0.3), ('!=', 0.35)):
                nd = {'type': 'state', 'cmp': cmp, 'value': lab}
                scands.append((eval_mask(nd, rows, states=prevstate), c, nd))
        allc = [(mk, cost, nd) for mk, cost, nd, _ in cands]
        rules = []
        total = 0.0
        for lab in labels:
            must = 0
            mustnot = 0
            for i in range(L):
                if veq(ys[i], lab):
                    if not veq(prevstate[i], lab):
                        must |= 1 << i
                else:
                    mustnot |= 1 << i
            if must == 0:
                continue
            found = None
            bestc = None
            for mk, cost, nd in allc + scands:
                if mk & must == must and mk & mustnot == 0:
                    if bestc is None or cost < bestc - 1e-12:
                        bestc, found = cost, nd
            sup = [t for t in allc if t[0] & must == must][:250]
            ssup = [t for t in scands if t[0] & must == must]
            for i, a in enumerate(ssup + sup):
                for b in sup[max(0, i - len(ssup) + 1):]:
                    if a[0] & b[0] & mustnot:
                        continue
                    c = a[1] + b[1] + 0.2
                    if bestc is None or c < bestc - 1e-12:
                        bestc = c
                        found = {'type': 'and', 'args': [a[2], b[2]]}
            if found is None:
                # per-source-state decomposition:
                # OR over previous states s of (state == s AND cond_s)
                clauses = []
                ctot = 0.0
                for (smk, _sc, snd) in scands:
                    if snd['cmp'] != '==':
                        continue
                    ms = must & smk
                    if ms == 0:
                        continue
                    forbid = mustnot & smk
                    cb, cn = None, None
                    for mk, cost, nd in allc:
                        if mk & ms == ms and mk & forbid == 0 and (cb is None or cost < cb - 1e-12):
                            cb, cn = cost, nd
                    if cn is None:
                        sup2 = [t for t in allc if t[0] & ms == ms][:120]
                        for i2, a in enumerate(sup2):
                            for b in sup2[i2 + 1:]:
                                if a[0] & b[0] & forbid:
                                    continue
                                c = a[1] + b[1] + 0.2
                                if cb is None or c < cb - 1e-12:
                                    cb, cn = c, {'type': 'and', 'args': [a[2], b[2]]}
                    if cn is None:
                        clauses = None
                        break
                    clauses.append({'type': 'and', 'args': [snd, cn]})
                    ctot += cb + 0.3
                if not clauses:
                    return None
                found = clauses[0] if len(clauses) == 1 else {'type': 'or', 'args': clauses}
                bestc = ctot + 0.3 * (len(clauses) - 1)
            total += bestc
            rules.append([found, lab])
        return rules, total

    def try_count(self, ys):
        if ys_numeric(ys, self.fmt) is None:
            return None
        for stage in self.stages:
            fs = {'kind': 'cum', 'agg': 'count'}
            spec = self.fit(fs, stage, ys, False)
            if spec is not None:
                return dict(fs, stage=stage[0]), spec
        return None

    def infer(self, ys, strict=False):
        if not ys:
            return None
        nums = ys_numeric(ys, self.fmt)
        if nums is not None:
            r = self.try_numeric(ys, True, False)
            if r:
                return r
        r = self.try_seg(ys)
        if r:
            return r
        if getattr(self, 'window', None) is not None:
            r = self.window.infer(ys)
            if r:
                return r
        if strict:
            return None
        if nums is not None:
            r = self.try_numeric(ys, True, True) or self.try_numeric(ys, False, False)
            if r:
                return r
        return self.try_mode(ys)


# ---------------------------------------------------------------------------
# Window / partition inference (look-stage features)
# ---------------------------------------------------------------------------
LOOK_MAX_L = 8
LOOK_MAX_R = 8
LOOK_TRAIL_MAX = 32
LOOK_AGGS = ('mean', 'median', 'sum', 'min', 'max')
GRP_AGGS = ('mean', 'median', 'sum', 'min', 'max', 'count')


def run_look(feats, rows, fmt):
    """Values of every feature (look stage) over rows, using the runtime."""
    spec = {'format': fmt, 'filter': None, 'features': feats,
            'columns': [{'name': 'f%d' % k, 'op': 'feat', 'feat': k, 'mode': 'raw'} for k in range(len(feats))]}
    eng = RT['_Engine'](spec)
    out = []
    for r in rows:
        out.extend(eng.push(r))
    out.extend(eng.finish())
    return [[o['f%d' % k] for o in out] for k in range(len(feats))]


def _num_target(ys, fmt):
    nums = ys_numeric(ys, fmt)
    if nums is None:
        return None
    tols = []
    for y, v in zip(ys, nums):
        if v is None:
            tols.append(0.0)
            continue
        d = decimals_of(y)
        t = 1e-9 * max(1.0, abs(v))
        if d is not None and d < 15:
            t += 0.5 * 10 ** (-d) * 1.001
        tols.append(t)
    return nums, tols


def _agg_fast(agg, vals, i, desc=False):
    return RT['_wagg'](agg, vals, i, desc)


class WindowInferer(object):
    def __init__(self, fmt, rows, in_cols, features, register):
        self.fmt = fmt
        self.rows = rows
        self.n = len(rows)
        self.in_cols = in_cols
        self.features = features
        self.register = register
        self.num_cols = numeric_cols(rows, in_cols)
        self.vals = {}
        cat = []
        for c in in_cols:
            vs = [r.get(c) for r in rows]
            if any(v is None for v in vs):
                continue
            nums = [to_num(v) for v in vs]
            if all(x is not None for x in nums) and any(float(x) != int(x) for x in nums):
                continue
            d = len(set(json.dumps(v) for v in vs))
            if 2 <= d < self.n:
                isnum = all(x is not None for x in nums)
                cat.append((1 if isnum else 0, in_cols.index(c), c))
        self.cat = [c for _, _, c in sorted(cat)]
        self._featvals = {}

    # -- keys -------------------------------------------------------------
    def colvals(self, c):
        v = self.vals.get(c)
        if v is None:
            v = self.vals[c] = [self.rows[i].get(c) for i in range(self.n)]
        return v

    def featvals(self, k):
        v = self._featvals.get(k)
        if v is None:
            v = self._featvals[k] = run_look(self.features[:k + 1], self.rows, self.fmt)[k]
        return v

    def key_strings(self, part):
        cols = []
        for x in part:
            cols.append(self.featvals(x['feat']) if 'feat' in x else self.colvals(x['col']))
        return [json.dumps([c[i] for c in cols]) for i in range(self.n)]

    def candidate_keys(self, with_feats=True):
        res = [[]]
        for c in self.cat:
            res.append([{'col': c}])
        sigs = {}
        for c in self.cat:
            sigs[c] = len(set(self.key_strings([{'col': c}])))
        pairs = []
        for i, a in enumerate(self.cat):
            for b in self.cat[i + 1:]:
                p = [{'col': a}, {'col': b}]
                if len(set(self.key_strings(p))) > max(sigs[a], sigs[b]):
                    pairs.append(p)
        res += pairs[:40]
        if with_feats:
            for k, f in enumerate(self.features):
                if f.get('stage') == 'look' and f['kind'] == 'pseg':
                    res.append(list(f['part']) + [{'feat': k}])
        return res

    def groups(self, part):
        ks = self.key_strings(part)
        members = {}
        pos = []
        gid = []
        for i, k in enumerate(ks):
            m = members.get(k)
            if m is None:
                m = members[k] = []
            pos.append(len(m))
            gid.append(k)
            m.append(i)
        return ks, members, pos

    # -- matching ---------------------------------------------------------
    @staticmethod
    def _ok(x, t, tol):
        if t is None:
            return x is None
        if x is None or isinstance(x, str):
            return False
        return abs(x - t) <= tol

    def _match(self, gen, nums, tols, offset=False):
        b = None
        for i in range(self.n):
            x = gen(i)
            t = nums[i]
            if offset and x is not None and t is not None and not isinstance(x, str):
                if b is None:
                    b = t - x
                x = x + b
            if not self._ok(x, t, tols[i]):
                return False
        return True

    def _finish(self, fs, ys, linear_ok, extra=()):
        """Run the real runtime for fs (feature list + target) and fit format."""
        feats = list(self.features) + list(extra) + [fs]
        xs = run_look(feats, self.rows, self.fmt)[-1]
        rows = [{'__f': x} for x in xs]
        try:
            spec = try_linear('__f', rows, ys, self.fmt)
        except (ZeroDivisionError, OverflowError, ValueError):
            return None
        if spec is None:
            return None
        if not linear_ok and not (spec['a'] == 1 and spec['b'] == 0):
            return None
        if linear_ok and spec['a'] != 1:
            return None
        return fs, spec

    def _close_pre(self, part, members):
        if part and 'feat' in part[-1]:
            return len(part) - 1
        for m in members.values():
            if m[-1] - m[0] + 1 != len(m):
                return -1
        return 0

    # -- search -----------------------------------------------------------
    def infer(self, ys, count_only=False):
        if self.n < 2:
            return None
        tgt = _num_target(ys, self.fmt)
        if tgt is None:
            return None
        nums, tols = tgt
        keys = self.candidate_keys()
        toks = _name_tokens(getattr(self, 'cur_name', '') or '')
        rank_name = any(t in ('rank', 'dense', 'drank', 'rnk', 'ranking') or t.endswith('rank') for t in toks)
        if rank_name and not count_only:
            ranks = ('dense_rank', 'rank') if any('dense' in t or t == 'drank' for t in toks) else ('rank', 'dense_rank')
            for phase in ('grp', 'cwin'):
                for part in keys:
                    r = self._try_aggs(part, ys, nums, tols, phase=phase, aggs=ranks)
                    if r:
                        return r
        if not count_only:
            wn = [int(x) for x in re.findall(r'(\d+)', str(getattr(self, 'cur_name', '') or ''))]
            wn = [x for x in wn if 2 <= x <= LOOK_MAX_L + LOOK_MAX_R + 1]
            if len(wn) == 1:
                for part in keys:
                    r = self._try_aggs(part, ys, nums, tols, phase='cwin', size=wn[0])
                    if r:
                        return r
        # tier 1: counters
        for part in keys:
            ks, members, pos = self.groups(part)
            if self._match(lambda i: pos[i] + 1, nums, tols, offset=True):
                r = self._finish({'kind': 'pcum', 'stage': 'look', 'part': part, 'agg': 'count'}, ys, True)
                if r:
                    return r
            if self._match(lambda i: len(members[ks[i]]) - pos[i], nums, tols, offset=True):
                fs = {'kind': 'grp', 'stage': 'look', 'part': part, 'agg': 'rn_end',
                      'pre': self._close_pre(part, members)}
                r = self._finish(fs, ys, True)
                if r:
                    return r
        if not count_only:
            # tier 2: partitioned segment ids
            r = self.try_pseg(ys, nums)
            if r:
                return r
        r = self.try_hidden_count(ys, nums)
        if r:
            return r
        if count_only:
            return None
        # tier 3: aggregates (whole-partition / cumulative first, then windows)
        for phase in ('grp', 'cwin'):
            for part in keys:
                r = self._try_aggs(part, ys, nums, tols, phase=phase)
                if r:
                    return r
        return None

    def _sparse_key(self, part):
        """Partition keys that make most rows a group of their own explain
        nothing (e.g. partitioning by a near-unique timestamp)."""
        if not part:
            return False
        return len(set(self.key_strings(part))) * 2 > self.n

    def _try_aggs(self, part, ys, nums, tols, phase='grp', aggs=None, size=None):
        ks, members, pos = self.groups(part)
        has_none = any(t is None for t in nums)
        if phase == 'cwin':
            return self._try_cwin(part, ys, nums, tols, ks, members, pos, has_none, aggs, size)
        for c in self.num_cols:
            cv = [to_num(v) for v in self.colvals(c)]
            gv = {k: [cv[i] for i in m] for k, m in members.items()}
            for agg in (('sum', 'mean') if aggs is None else ()):
                pref = {}

                def gen(i, agg=agg, pref=pref):
                    vs = [v for v in gv[ks[i]][:pos[i] + 1] if v is not None]
                    if not vs:
                        return None
                    return RT['_nsum'](vs) / len(vs) if agg == 'mean' else RT['_nsum'](vs)
                if part and self._match(gen, nums, tols):
                    r = self._finish({'kind': 'pcum', 'stage': 'look', 'part': part, 'agg': agg, 'src': c}, ys, False)
                    if r:
                        return r
            for agg in (GRP_AGGS + ('rank', 'dense_rank') if aggs is None else aggs):
                for desc in ((False, True) if agg in ('rank', 'dense_rank') else (False,)):
                    if self._match(lambda i: _agg_fast(agg, gv[ks[i]], pos[i], desc), nums, tols):
                        fs = {'kind': 'grp', 'stage': 'look', 'part': part, 'agg': agg, 'src': c,
                              'pre': self._close_pre(part, members)}
                        if desc:
                            fs['desc'] = True
                        r = self._finish(fs, ys, False)
                        if r:
                            return r
        return None

    def _try_cwin(self, part, ys, nums, tols, ks, members, pos, has_none, aggs=None, size=None):
        cands = []
        for L in range(0, LOOK_TRAIL_MAX + 1):
            for R in range(0, LOOK_MAX_R + 1):
                if L + R == 0 or (L > LOOK_MAX_L and R > 0):
                    continue
                if size is not None and L + R + 1 != size:
                    continue
                cands.append((L + R, R, L))
        cands.sort()
        for c in self.num_cols:
            cv = [to_num(v) for v in self.colvals(c)]
            gv = {k: [cv[i] for i in m] for k, m in members.items()}
            for _, R, L in cands:
                if not part and R == 0:
                    continue  # plain trailing windows are handled by the stateful inferer
                for partial in ((True, False) if (R == 0 and has_none) else (True,)):
                    for agg in (LOOK_AGGS + ('rank', 'dense_rank') if aggs is None else aggs):
                        for desc in ((False, True) if agg in ('rank', 'dense_rank') else (False,)):
                            def gen(i, L=L, R=R, agg=agg, desc=desc, partial=partial):
                                g = gv[ks[i]]
                                p = pos[i]
                                lo = max(0, p - L)
                                w = g[lo:p + R + 1]
                                if not partial and len(w) < L + R + 1:
                                    return None
                                return _agg_fast(agg, w, p - lo, desc)
                            if self._match(gen, nums, tols):
                                fs = {'kind': 'cwin', 'stage': 'look', 'part': part, 'agg': agg, 'src': c,
                                      'L': L, 'R': R}
                                if desc:
                                    fs['desc'] = True
                                if not partial:
                                    fs['partial'] = False
                                r = self._finish(fs, ys, False)
                                if r:
                                    return r
        return None

    # -- segments ---------------------------------------------------------
    def _cond_candidates(self, prevs, reset, care):
        """Conditions (on row, previous row of the partition) whose mask
        equals `reset` on the `care` rows. Returns the cheapest node."""
        rows = self.rows
        n = self.n
        cands = []
        for c in self.num_cols:
            ds = []
            for i in range(n):
                if not (care >> i) & 1:
                    continue
                if prevs[i] is None:
                    if (reset >> i) & 1:
                        ds = None
                        break
                    continue
                a, b = to_num(rows[i].get(c)), to_num(prevs[i].get(c))
                if a is None or b is None:
                    ds = None
                    break
                ds.append((a - b, (reset >> i) & 1))
            if not ds:
                continue
            for ab in (False, True):
                for sign in (1, -1):
                    if ab and sign < 0:
                        continue
                    vals = [((abs(d) if ab else d) * sign, rs) for d, rs in ds]
                    yes = [d for d, rs in vals if rs]
                    no = [d for d, rs in vals if not rs]
                    if not yes:
                        continue
                    lo = max(no) if no else min(yes) - 1
                    hi = min(yes)
                    if lo >= hi:
                        continue
                    thr = choose_threshold(lo, hi)
                    cmp = '>' if thr <= lo else '>='
                    if sign < 0:
                        thr, cmp = -thr, {'>': '<', '>=': '<='}[cmp]
                    nd = {'type': 'gap', 'col': c, 'cmp': cmp, 'value': thr}
                    if ab:
                        nd['abs'] = True
                    cands.append((1.0 + (0.2 if ab else 0) + (0.1 if sign < 0 else 0), nd))
        for c in self.in_cols:
            cands.append((1.1, {'type': 'same', 'col': c, 'rel': -1, 'neg': True}))
        for a in build_atoms(rows, self.in_cols, self.fmt)[:150]:
            cands.append((0.9 + a.cost, a.node))
        for a in build_atoms(rows, self.in_cols, self.fmt, neighbors=True)[:200]:
            if a.node.get('rel') == -1:
                cands.append((1.2 + a.cost, a.node))
        scored = []
        for i, (cost, nd) in enumerate(cands):
            mk = eval_mask(nd, rows, prevs) & care
            scored.append((cost, i, mk, nd))
        scored.sort(key=lambda t: (t[0], t[1]))
        for cost, i, mk, nd in scored:
            if mk == reset:
                return nd
        sub = [t for t in scored if t[2] and t[2] & ~reset == 0][:60]
        for x in range(len(sub)):
            for y in range(x + 1, len(sub)):
                if sub[x][2] | sub[y][2] == reset:
                    return {'type': 'or', 'args': [sub[x][3], sub[y][3]]}
        return None

    def _part_prevs(self, part):
        ks = self.key_strings(part)
        last = {}
        prevs = []
        for i, k in enumerate(ks):
            prevs.append(last.get(k))
            last[k] = i
        return prevs

    def try_pseg(self, ys, nums):
        if any(v is None or float(v) != int(v) for v in nums):
            return None
        for part in self.candidate_keys(with_feats=False):
            if self._sparse_key(part):
                continue
            prevs = self._part_prevs(part)
            firsts = [nums[i] for i in range(self.n) if prevs[i] is None]
            if len(set(firsts)) != 1:
                continue
            reset = care = 0
            ok = True
            for i in range(self.n):
                p = prevs[i]
                if p is None:
                    continue
                d = nums[i] - nums[p]
                if d not in (0, 1):
                    ok = False
                    break
                care |= 1 << i
                if d == 1:
                    reset |= 1 << i
            if not ok or not reset:
                continue
            prow = [None if p is None else self.rows[p] for p in prevs]
            nd = self._cond_candidates(prow, reset, care)
            if nd is None:
                continue
            fs = {'kind': 'pseg', 'stage': 'look', 'part': part, 'cond': nd, 'init': int(firsts[0]), 'step': 1}
            r = self._finish(fs, ys, False)
            if r:
                return r
        return None

    def try_hidden_count(self, ys, nums):
        """Rows since a reset condition held (counter restarts at its base value)."""
        if any(v is None or float(v) != int(v) for v in nums):
            return None
        base = min(nums)
        for part in self.candidate_keys(with_feats=False):
            if self._sparse_key(part):
                continue
            prevs = self._part_prevs(part)
            first = None
            for i in range(self.n):
                if prevs[i] is None and nums[i] != base:
                    if first is not None and first != nums[i]:
                        first = 'x'
                    first = nums[i] if first != 'x' else first
            if first == 'x':
                continue
            if first is None:
                first = base + 1
            reset = care = 0
            ok = True
            for i in range(self.n):
                p = prevs[i]
                y = nums[i]
                if p is None:
                    if y == base and first != base:
                        care |= 1 << i
                        reset |= 1 << i
                    elif y == first:
                        care |= 1 << i
                    continue
                care |= 1 << i
                if y == nums[p] + 1:
                    continue
                if y != base:
                    ok = False
                    break
                reset |= 1 << i
            if not ok or not reset:
                continue
            prow = [None if p is None else self.rows[p] for p in prevs]
            nd = self._cond_candidates(prow, reset, care)
            if nd is None:
                continue
            fs = {'kind': 'pctr', 'stage': 'look', 'part': part, 'cond': nd, 'init': int(base),
                  'first': int(first), 'step': 1}
            r = self._finish(fs, ys, False)
            if r:
                return r
        return None


_COUNT_TOKENS = set('row rows rownum rowno num number no nr count cnt idx index seq sequence rank pos position '
                    'line lineno ordinal n counter running cum cumcount'.split())


def _name_tokens(name):
    return [t for t in re.split(r'[^a-z0-9]+', re.sub(r'([a-z])([A-Z])', r'\1_\2', str(name)).lower()) if t]


def _count_like(oc, in_cols, spec):
    """New output column whose name suggests a row counter, but which was
    explained as a copy/linear map of an input column (e.g. row_num == id in
    the sample). A running count is the more plausible intent then."""
    if oc in in_cols or spec.get('op') not in ('copy', 'linear'):
        return False
    toks = _name_tokens(oc)
    if not any(t in _COUNT_TOKENS for t in toks):
        return False
    src = spec.get('src')
    if src is not None:
        st = _name_tokens(src)
        if st and all(t in toks for t in st):
            return False
    return True


def infer_spec(sample_dir):
    fmt, ip, op = find_sample(sample_dir)
    in_rows, in_cols = load_rows(ip, fmt)
    out_rows, out_cols = load_rows(op, fmt)
    align = align_rows(in_rows, in_cols, out_rows, out_cols, fmt)
    aligned_in = [in_rows[i] for i in align]
    out_rows = out_rows[:len(align)]
    columns = []
    features = []
    feat_keys = {}
    stateful = None

    def register(fs):
        key = json.dumps(fs, sort_keys=True)
        if key not in feat_keys:
            feat_keys[key] = len(features)
            features.append(fs)
        return feat_keys[key]

    def get_stateful():
        st = StatefulInferer(fmt, in_rows, in_cols, align, aligned_in)
        st.window = WindowInferer(fmt, aligned_in, in_cols, features, register)
        st.window.cur_name = oc
        return st
    for oc in out_cols:
        ys = [r.get(oc) for r in out_rows]
        if stateful is not None:
            stateful.window.cur_name = oc
        spec = infer_column(oc, in_cols, out_cols, aligned_in, ys, fmt)
        res = None
        if spec is not None and not approximate(spec, aligned_in, ys) and _count_like(oc, in_cols, spec):
            if stateful is None:
                stateful = get_stateful()
            res = stateful.try_count(ys) or stateful.window.infer(ys, count_only=True)
        if res is None and (spec is None or approximate(spec, aligned_in, ys)):
            if stateful is None:
                stateful = get_stateful()
            res = stateful.infer(ys, strict=spec is not None)
        if res is not None or spec is None:
            if res is not None:
                fs, cspec = res
                spec = {'op': 'feat', 'feat': register(fs), 'mode': cspec.get('mode', 'linear')}
                if spec['mode'] == 'linear':
                    spec.update(a=cspec['a'], b=cspec['b'], format=cspec['format'])
                elif spec['mode'] == 'affix':
                    spec.update(p=cspec['p'], q=cspec['q'])
            else:
                spec = fallback_column(oc, in_cols, ys)
        spec = dict(spec)
        spec['name'] = oc
        columns.append(spec)
    referenced = set(out_cols)
    for c in columns:
        if c.get('src') is not None:
            referenced.add(c['src'])
        for part in c.get('parts', []):
            if 'col' in part:
                referenced.add(part['col'])
    for fs in features:
        if fs.get('src') is not None:
            referenced.add(fs['src'])
        for x in fs.get('part', []):
            if 'col' in x:
                referenced.add(x['col'])
    filt = infer_filter(in_rows, in_cols, align, fmt, [c for c in in_cols if c in referenced] + list(out_cols))
    spec = {'format': fmt, 'input_columns': in_cols, 'columns': columns, 'filter': filt}
    if features:
        spec['features'] = features
    verify(spec, in_rows, out_rows)
    return spec


def verify(spec, in_rows, out_rows):
    eng = RT['_Engine'](spec)
    got = []
    for x in in_rows:
        got.extend(eng.push(x))
    got.extend(eng.finish())
    ok = len(got) == len(out_rows) and all(
        list(g.keys()) == list(o.keys()) and all(matches(g[k], o[k]) for k in o) for g, o in zip(got, out_rows))
    if not ok:
        sys.stderr.write('warning: inferred transformation does not exactly reproduce the sample output\n')


def spec_json(spec):
    return json.dumps(spec, sort_keys=True, ensure_ascii=True, indent=1)


def describe_filter(node):
    if node is None:
        return 'keep all rows'
    t = node['type']
    if t == 'const':
        return 'keep all rows' if node['value'] else 'drop all rows'
    if t in ('and', 'or'):
        return '(' + (' %s ' % t.upper()).join(describe_filter(a) for a in node['args']) + ')'
    if t == 'not':
        return 'NOT ' + describe_filter(node['arg'])
    if t == 'same':
        d = '%s %s %s row' % (node['col'], '!=' if node.get('neg') else '==', 'previous' if node['rel'] < 0 else 'next')
        if 'miss' in node:
            d += ' (%s if none)' % ('true' if node['miss'] else 'false')
        return d
    if t == 'edge':
        return '%s-edge(%s)' % (node['dir'], describe_filter(node['pred']))
    if t == 'delta':
        return '%s %s prev.%s' % (node['col'], node['cmp'], node['col'])
    if t == 'state':
        return 'state %s %s' % (node['cmp'], json.dumps(node['value']))
    rel = node.get('rel', 0)
    pre = '' if not rel else ('prev.' if rel < 0 else 'next.')
    return '%s%s %s %s' % (pre, node['col'], node['cmp'], json.dumps(node['value']))


# >>> embedded native runtimes
RUNTIME_CPP_H = r'''#pragma once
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
    ValueType type = ValueType::Null;
    bool bool_value = false;
    long long int_value = 0;
    double double_value = 0.0;
    std::string string_value;
};

using Row = std::map<std::string, Value>;

class DynamicPreprocessor {
public:
    // No caching
    explicit DynamicPreprocessor(std::size_t buffer);

    // With caching
    DynamicPreprocessor(std::size_t buffer, const std::string& cache_dir);

    ~DynamicPreprocessor();
    DynamicPreprocessor(DynamicPreprocessor&&) noexcept;
    DynamicPreprocessor& operator=(DynamicPreprocessor&&) noexcept;
    DynamicPreprocessor(const DynamicPreprocessor&) = delete;
    DynamicPreprocessor& operator=(const DynamicPreprocessor&) = delete;

    // Open a data file (same format/schema as the sample input).
    // Resets the stream/state to the start of this file, or -- when a cache
    // directory is configured -- to the checkpoint left by a previous run.
    void open(const std::string& path);

    // Get next transformed row. Returns true and writes into 'out' if a row
    // is available; returns false when the stream is exhausted.
    bool next(Row& out);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

} // namespace @@NS@@
'''

RUNTIME_CPP = r'''#include "dynamic_preprocessor.h"

#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
#include <deque>
#include <set>
#include <fstream>
#include <stdexcept>
#include <utility>
#include <vector>

#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

namespace @@NS@@ {
namespace {

// ---------------------------------------------------------------------------
// JSON
// ---------------------------------------------------------------------------
struct J {
    enum T { N, B, I, D, S, A, O } t = N;
    bool b = false;
    long long i = 0;
    double d = 0.0;
    std::string s;
    std::vector<J> a;
    std::vector<std::pair<std::string, J>> o;
    const J* get(const std::string& k) const {
        for (auto it = o.rbegin(); it != o.rend(); ++it)
            if (it->first == k) return &it->second;
        return nullptr;
    }
};

[[noreturn]] void jfail() { throw std::runtime_error("invalid JSON"); }

void put_utf8(std::string& out, unsigned long cp) {
    if (cp < 0x80) {
        out += (char)cp;
    } else if (cp < 0x800) {
        out += (char)(0xC0 | (cp >> 6));
        out += (char)(0x80 | (cp & 0x3F));
    } else if (cp < 0x10000) {
        out += (char)(0xE0 | (cp >> 12));
        out += (char)(0x80 | ((cp >> 6) & 0x3F));
        out += (char)(0x80 | (cp & 0x3F));
    } else {
        out += (char)(0xF0 | (cp >> 18));
        out += (char)(0x80 | ((cp >> 12) & 0x3F));
        out += (char)(0x80 | ((cp >> 6) & 0x3F));
        out += (char)(0x80 | (cp & 0x3F));
    }
}

struct JParser {
    const std::string& s;
    size_t p = 0;
    explicit JParser(const std::string& src) : s(src) {}
    void ws() {
        while (p < s.size() && (s[p] == ' ' || s[p] == '\t' || s[p] == '\n' || s[p] == '\r')) p++;
    }
    bool lit(const char* w) {
        size_t n = std::strlen(w);
        if (s.compare(p, n, w) == 0) {
            p += n;
            return true;
        }
        return false;
    }
    J parse() {
        J v = val();
        ws();
        if (p != s.size()) jfail();
        return v;
    }
    unsigned hex4() {
        if (p + 4 > s.size()) jfail();
        unsigned v = 0;
        for (int k = 0; k < 4; k++) {
            char c = s[p++];
            v <<= 4;
            if (c >= '0' && c <= '9') v |= (unsigned)(c - '0');
            else if (c >= 'a' && c <= 'f') v |= (unsigned)(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') v |= (unsigned)(c - 'A' + 10);
            else jfail();
        }
        return v;
    }
    std::string str() {
        p++;
        std::string out;
        while (true) {
            if (p >= s.size()) jfail();
            char c = s[p++];
            if (c == '"') break;
            if (c != '\\') {
                out += c;
                continue;
            }
            if (p >= s.size()) jfail();
            char e = s[p++];
            switch (e) {
                case '"': out += '"'; break;
                case '\\': out += '\\'; break;
                case '/': out += '/'; break;
                case 'b': out += '\b'; break;
                case 'f': out += '\f'; break;
                case 'n': out += '\n'; break;
                case 'r': out += '\r'; break;
                case 't': out += '\t'; break;
                case 'u': {
                    unsigned long cp = hex4();
                    if (cp >= 0xD800 && cp < 0xDC00 && p + 6 <= s.size() && s[p] == '\\' && s[p + 1] == 'u') {
                        size_t save = p;
                        p += 2;
                        unsigned long lo = hex4();
                        if (lo >= 0xDC00 && lo < 0xE000) cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                        else p = save;
                    }
                    put_utf8(out, cp);
                    break;
                }
                default: jfail();
            }
        }
        return out;
    }
    J val() {
        ws();
        if (p >= s.size()) jfail();
        J v;
        char c = s[p];
        if (c == '{') {
            p++;
            v.t = J::O;
            ws();
            if (p < s.size() && s[p] == '}') {
                p++;
                return v;
            }
            while (true) {
                ws();
                if (p >= s.size() || s[p] != '"') jfail();
                std::string k = str();
                ws();
                if (p >= s.size() || s[p] != ':') jfail();
                p++;
                J x = val();
                v.o.emplace_back(std::move(k), std::move(x));
                ws();
                if (p < s.size() && s[p] == ',') { p++; continue; }
                if (p < s.size() && s[p] == '}') { p++; break; }
                jfail();
            }
            return v;
        }
        if (c == '[') {
            p++;
            v.t = J::A;
            ws();
            if (p < s.size() && s[p] == ']') {
                p++;
                return v;
            }
            while (true) {
                v.a.push_back(val());
                ws();
                if (p < s.size() && s[p] == ',') { p++; continue; }
                if (p < s.size() && s[p] == ']') { p++; break; }
                jfail();
            }
            return v;
        }
        if (c == '"') {
            v.t = J::S;
            v.s = str();
            return v;
        }
        if (lit("true")) { v.t = J::B; v.b = true; return v; }
        if (lit("false")) { v.t = J::B; v.b = false; return v; }
        if (lit("null")) return v;
        if (lit("NaN")) { v.t = J::D; v.d = NAN; return v; }
        if (lit("Infinity")) { v.t = J::D; v.d = INFINITY; return v; }
        if (lit("-Infinity")) { v.t = J::D; v.d = -INFINITY; return v; }
        size_t st = p;
        bool is_int = true;
        if (p < s.size() && s[p] == '-') p++;
        size_t nd = 0;
        while (p < s.size() && s[p] >= '0' && s[p] <= '9') { p++; nd++; }
        if (nd == 0) jfail();
        if (p < s.size() && s[p] == '.') {
            is_int = false;
            p++;
            while (p < s.size() && s[p] >= '0' && s[p] <= '9') p++;
        }
        if (p < s.size() && (s[p] == 'e' || s[p] == 'E')) {
            is_int = false;
            p++;
            if (p < s.size() && (s[p] == '+' || s[p] == '-')) p++;
            while (p < s.size() && s[p] >= '0' && s[p] <= '9') p++;
        }
        std::string num = s.substr(st, p - st);
        if (is_int) {
            errno = 0;
            long long x = std::strtoll(num.c_str(), nullptr, 10);
            if (errno != ERANGE) {
                v.t = J::I;
                v.i = x;
                return v;
            }
        }
        v.t = J::D;
        v.d = std::strtod(num.c_str(), nullptr);
        return v;
    }
};

J parse_json(const std::string& s) {
    JParser ps(s);
    return ps.parse();
}

// ---------------------------------------------------------------------------
// Values and Python-compatible numerics
// ---------------------------------------------------------------------------
Value v_null() { Value v; v.type = ValueType::Null; v.bool_value = false; v.int_value = 0; v.double_value = 0.0; return v; }
Value v_bool(bool b) { Value v = v_null(); v.type = ValueType::Bool; v.bool_value = b; return v; }
Value v_int(long long i) { Value v = v_null(); v.type = ValueType::Int; v.int_value = i; return v; }
Value v_double(double d) { Value v = v_null(); v.type = ValueType::Double; v.double_value = d; return v; }
Value v_str(std::string s) { Value v = v_null(); v.type = ValueType::String; v.string_value = std::move(s); return v; }

const Value& null_value() {
    static const Value nv = v_null();
    return nv;
}

std::string py_repr(double x) {
    if (std::isnan(x)) return "nan";
    if (std::isinf(x)) return x > 0 ? "inf" : "-inf";
    char buf[64];
    int prec = 1;
    for (; prec <= 17; prec++) {
        std::snprintf(buf, sizeof buf, "%.*e", prec - 1, x);
        if (std::strtod(buf, nullptr) == x) break;
    }
    if (prec > 17) std::snprintf(buf, sizeof buf, "%.16e", x);
    std::string t(buf);
    bool neg = false;
    size_t i = 0;
    if (t[0] == '-') { neg = true; i = 1; }
    size_t epos = t.find('e');
    std::string digits;
    for (size_t k = i; k < epos; k++)
        if (t[k] != '.') digits += t[k];
    int exp10 = std::atoi(t.c_str() + epos + 1);
    while (digits.size() > 1 && digits.back() == '0') digits.pop_back();
    int decpt = exp10 + 1;
    std::string out;
    if (decpt > -4 && decpt <= 16) {
        int nd = (int)digits.size();
        if (decpt <= 0) {
            out = "0." + std::string((size_t)(-decpt), '0') + digits;
        } else if (decpt >= nd) {
            out = digits + std::string((size_t)(decpt - nd), '0') + ".0";
        } else {
            out = digits.substr(0, (size_t)decpt) + "." + digits.substr((size_t)decpt);
        }
    } else {
        out = digits.substr(0, 1);
        if (digits.size() > 1) out += "." + digits.substr(1);
        int e = decpt - 1;
        char eb[16];
        std::snprintf(eb, sizeof eb, "e%c%02d", e < 0 ? '-' : '+', e < 0 ? -e : e);
        out += eb;
    }
    return neg ? "-" + out : out;
}

std::string int_str(double x) {
    char buf[400];
    std::snprintf(buf, sizeof buf, "%.0f", x);
    std::string s(buf);
    if (s == "-0") s = "0";
    return s;
}

std::string fixed_str(double x, int d) {
    if (d < 0) d = 0;
    std::vector<char> buf((size_t)d + 400);
    std::snprintf(buf.data(), buf.size(), "%.*f", d, x);
    return std::string(buf.data());
}

struct Num {
    bool is_int = true;
    long long i = 0;
    double d = 0.0;
    double f() const { return is_int ? (double)i : d; }
};
Num n_int(long long i) { Num n; n.is_int = true; n.i = i; return n; }
Num n_dbl(double d) { Num n; n.is_int = false; n.d = d; return n; }

Num n_add(Num a, Num b) {
    if (a.is_int && b.is_int) {
        long long r;
        if (!__builtin_add_overflow(a.i, b.i, &r)) return n_int(r);
    }
    return n_dbl(a.f() + b.f());
}
Num n_sub(Num a, Num b) {
    if (a.is_int && b.is_int) {
        long long r;
        if (!__builtin_sub_overflow(a.i, b.i, &r)) return n_int(r);
    }
    return n_dbl(a.f() - b.f());
}
Num n_mul(Num a, Num b) {
    if (a.is_int && b.is_int) {
        long long r;
        if (!__builtin_mul_overflow(a.i, b.i, &r)) return n_int(r);
    }
    return n_dbl(a.f() * b.f());
}
Num n_abs(Num a) {
    if (a.is_int) return n_int(a.i < 0 ? -a.i : a.i);
    return n_dbl(std::fabs(a.d));
}
bool n_lt(Num a, Num b) { return (a.is_int && b.is_int) ? a.i < b.i : a.f() < b.f(); }
bool n_eq(Num a, Num b) { return (a.is_int && b.is_int) ? a.i == b.i : a.f() == b.f(); }
bool n_ge(Num a, Num b) { return (a.is_int && b.is_int) ? a.i >= b.i : a.f() >= b.f(); }

Value num_value(Num n) { return n.is_int ? v_int(n.i) : v_double(n.d); }

Num value_num(const Value& v) {
    switch (v.type) {
        case ValueType::Int: return n_int(v.int_value);
        case ValueType::Double: return n_dbl(v.double_value);
        case ValueType::Bool: return n_int(v.bool_value ? 1 : 0);
        default: return n_int(0);
    }
}

bool is_space_ascii(unsigned char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f' || (c >= 0x1c && c <= 0x1f);
}

bool num_str(const std::string& s, size_t& b, size_t& e) {
    size_t i = 0, n = s.size();
    while (i < n && is_space_ascii((unsigned char)s[i])) i++;
    size_t j = n;
    while (j > i && is_space_ascii((unsigned char)s[j - 1])) j--;
    b = i;
    e = j;
    if (i == j) return false;
    if (s[i] == '+' || s[i] == '-') i++;
    size_t d1 = 0;
    while (i < j && s[i] >= '0' && s[i] <= '9') { i++; d1++; }
    if (d1 > 0) {
        if (i < j && s[i] == '.') {
            i++;
            while (i < j && s[i] >= '0' && s[i] <= '9') i++;
        }
    } else {
        if (!(i < j && s[i] == '.')) return false;
        i++;
        size_t d2 = 0;
        while (i < j && s[i] >= '0' && s[i] <= '9') { i++; d2++; }
        if (d2 == 0) return false;
    }
    if (i < j && (s[i] == 'e' || s[i] == 'E')) {
        i++;
        if (i < j && (s[i] == '+' || s[i] == '-')) i++;
        size_t d3 = 0;
        while (i < j && s[i] >= '0' && s[i] <= '9') { i++; d3++; }
        if (d3 == 0) return false;
    }
    return i == j;
}

std::optional<Num> to_num(const Value& v) {
    switch (v.type) {
        case ValueType::Int: return n_int(v.int_value);
        case ValueType::Double:
            if (std::isfinite(v.double_value)) return n_dbl(v.double_value);
            return std::nullopt;
        case ValueType::String: {
            size_t b, e;
            if (num_str(v.string_value, b, e)) {
                std::string t = v.string_value.substr(b, e - b);
                return n_dbl(std::strtod(t.c_str(), nullptr));
            }
            return std::nullopt;
        }
        default: return std::nullopt;
    }
}

std::string tostr(const Value& v) {
    switch (v.type) {
        case ValueType::Null: return "";
        case ValueType::Bool: return v.bool_value ? "true" : "false";
        case ValueType::Int: return std::to_string(v.int_value);
        case ValueType::Double: {
            double x = v.double_value;
            if (std::isfinite(x) && std::floor(x) == x && std::fabs(x) < 1e21) return int_str(x);
            return py_repr(x);
        }
        default: return v.string_value;
    }
}

bool veq(const Value& a, const Value& b) {
    if (a.type == ValueType::Null || b.type == ValueType::Null)
        return a.type == ValueType::Null && b.type == ValueType::Null;
    if (a.type == ValueType::Bool || b.type == ValueType::Bool)
        return a.type == b.type && a.bool_value == b.bool_value;
    if (a.type == ValueType::String || b.type == ValueType::String)
        return a.type == b.type && a.string_value == b.string_value;
    return n_eq(value_num(a), value_num(b));
}

// ---- UTF-8 helpers (strip / lower / upper) ----
std::vector<unsigned long> decode_utf8(const std::string& s) {
    std::vector<unsigned long> out;
    size_t i = 0, n = s.size();
    while (i < n) {
        unsigned char c = (unsigned char)s[i];
        unsigned long cp;
        int len;
        if (c < 0x80) { cp = c; len = 1; }
        else if ((c >> 5) == 6) { cp = c & 0x1F; len = 2; }
        else if ((c >> 4) == 14) { cp = c & 0x0F; len = 3; }
        else if ((c >> 3) == 30) { cp = c & 0x07; len = 4; }
        else { cp = c; len = 1; }
        if (i + (size_t)len > n) { cp = c; len = 1; }
        for (int k = 1; k < len; k++) cp = (cp << 6) | ((unsigned char)s[i + (size_t)k] & 0x3F);
        out.push_back(cp);
        i += (size_t)len;
    }
    return out;
}

std::string encode_utf8(const std::vector<unsigned long>& cps) {
    std::string out;
    for (unsigned long cp : cps) put_utf8(out, cp);
    return out;
}

bool is_uspace(unsigned long c) {
    return (c < 0x80 && is_space_ascii((unsigned char)c)) || c == 0x85 || c == 0xA0 || c == 0x1680 ||
           (c >= 0x2000 && c <= 0x200A) || c == 0x2028 || c == 0x2029 || c == 0x202F || c == 0x205F || c == 0x3000;
}

std::string py_strip(const std::string& s) {
    std::vector<unsigned long> cps = decode_utf8(s);
    size_t i = 0, j = cps.size();
    while (i < j && is_uspace(cps[i])) i++;
    while (j > i && is_uspace(cps[j - 1])) j--;
    return encode_utf8(std::vector<unsigned long>(cps.begin() + (long)i, cps.begin() + (long)j));
}

unsigned long cp_lower(unsigned long c) {
    if (c >= 'A' && c <= 'Z') return c + 32;
    if (c < 0x80) return c;
    if ((c >= 0xC0 && c <= 0xDE && c != 0xD7)) return c + 32;
    if (c >= 0x100 && c <= 0x137 && c % 2 == 0) return c + 1;
    if (c >= 0x139 && c <= 0x148 && c % 2 == 1) return c + 1;
    if (c >= 0x14A && c <= 0x177 && c % 2 == 0) return c + 1;
    if (c == 0x178) return 0xFF;
    if (c >= 0x179 && c <= 0x17E && c % 2 == 1) return c + 1;
    if (c >= 0x391 && c <= 0x3AB && c != 0x3A2) return c + 32;
    if (c >= 0x410 && c <= 0x42F) return c + 32;
    if (c >= 0x400 && c <= 0x40F) return c + 80;
    return c;
}

unsigned long cp_upper(unsigned long c) {
    if (c >= 'a' && c <= 'z') return c - 32;
    if (c < 0x80) return c;
    if (c == 0xB5) return 0x39C;
    if ((c >= 0xE0 && c <= 0xFE && c != 0xF7)) return c - 32;
    if (c == 0xFF) return 0x178;
    if (c >= 0x101 && c <= 0x138 && c % 2 == 1 && c != 0x131) return c - 1;
    if (c >= 0x13A && c <= 0x149 && c % 2 == 0) return c - 1;
    if (c >= 0x14B && c <= 0x178 && c % 2 == 1) return c - 1;
    if (c >= 0x17A && c <= 0x17F && c % 2 == 0) return c - 1;
    if (c == 0x3C2) return 0x3A3;
    if (c >= 0x3B1 && c <= 0x3CB) return c - 32;
    if (c >= 0x430 && c <= 0x44F) return c - 32;
    if (c >= 0x450 && c <= 0x45F) return c - 80;
    return c;
}

std::string py_lower(const std::string& s) {
    std::vector<unsigned long> cps = decode_utf8(s);
    std::vector<unsigned long> out;
    for (unsigned long c : cps) {
        if (c == 0x130) { out.push_back('i'); out.push_back(0x307); }
        else out.push_back(cp_lower(c));
    }
    return encode_utf8(out);
}

std::string py_upper(const std::string& s) {
    std::vector<unsigned long> cps = decode_utf8(s);
    std::vector<unsigned long> out;
    for (unsigned long c : cps) {
        if (c == 0xDF) { out.push_back('S'); out.push_back('S'); }
        else out.push_back(cp_upper(c));
    }
    return encode_utf8(out);
}

std::vector<std::string> py_split(const std::string& s, const std::string& sep) {
    std::vector<std::string> parts;
    if (sep.empty()) {
        parts.push_back(s);
        return parts;
    }
    size_t start = 0;
    while (true) {
        size_t k = s.find(sep, start);
        if (k == std::string::npos) break;
        parts.push_back(s.substr(start, k - start));
        start = k + sep.size();
    }
    parts.push_back(s.substr(start));
    return parts;
}

double py_round(double v, long long d) {
    if (!std::isfinite(v)) return v;
    if (d > 330) return v;
    if (d < 0) {
        double p = std::pow(10.0, (double)(-d));
        return std::nearbyint(v / p) * p;
    }
    std::string s = fixed_str(v, (int)d);
    return std::strtod(s.c_str(), nullptr);
}

// ---------------------------------------------------------------------------
// Spec structures
// ---------------------------------------------------------------------------
bool truthy(const J* j) {
    if (!j) return false;
    switch (j->t) {
        case J::N: return false;
        case J::B: return j->b;
        case J::I: return j->i != 0;
        case J::D: return j->d != 0.0;
        case J::S: return !j->s.empty();
        case J::A: return !j->a.empty();
        default: return !j->o.empty();
    }
}

void write_json_str(std::string& out, const std::string& s) {
    out += '"';
    for (char ch : s) {
        unsigned char c = (unsigned char)ch;
        if (c == '"') out += "\\\"";
        else if (c == '\\') out += "\\\\";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else if (c == '\t') out += "\\t";
        else if (c < 0x20) {
            char b[8];
            std::snprintf(b, sizeof b, "\\u%04x", c);
            out += b;
        } else out += ch;
    }
    out += '"';
}

void write_json(std::string& out, const J& j) {
    switch (j.t) {
        case J::N: out += "null"; break;
        case J::B: out += j.b ? "true" : "false"; break;
        case J::I: out += std::to_string(j.i); break;
        case J::D: out += py_repr(j.d); break;
        case J::S: write_json_str(out, j.s); break;
        case J::A:
            out += '[';
            for (size_t k = 0; k < j.a.size(); k++) {
                if (k) out += ',';
                write_json(out, j.a[k]);
            }
            out += ']';
            break;
        default:
            out += '{';
            for (size_t k = 0; k < j.o.size(); k++) {
                if (k) out += ',';
                write_json_str(out, j.o[k].first);
                out += ':';
                write_json(out, j.o[k].second);
            }
            out += '}';
    }
}

Value j_value(const J& j) {
    switch (j.t) {
        case J::N: return v_null();
        case J::B: return v_bool(j.b);
        case J::I: return v_int(j.i);
        case J::D: return v_double(j.d);
        case J::S: return v_str(j.s);
        default: {
            std::string s;
            write_json(s, j);
            return v_str(s);
        }
    }
}

Num j_num(const J* j, Num dflt) {
    if (!j) return dflt;
    if (j->t == J::I) return n_int(j->i);
    if (j->t == J::D) return n_dbl(j->d);
    if (j->t == J::B) return n_int(j->b ? 1 : 0);
    return dflt;
}

std::string j_str(const J* j) { return (j && j->t == J::S) ? j->s : std::string(); }
long long j_int(const J* j, long long dflt) {
    if (!j) return dflt;
    if (j->t == J::I) return j->i;
    if (j->t == J::D) return (long long)j->d;
    if (j->t == J::B) return j->b ? 1 : 0;
    return dflt;
}

enum class Cmp { LT, LE, GT, GE, EQ, NE };
Cmp parse_cmp(const std::string& s) {
    if (s == "<") return Cmp::LT;
    if (s == "<=") return Cmp::LE;
    if (s == ">") return Cmp::GT;
    if (s == ">=") return Cmp::GE;
    if (s == "==") return Cmp::EQ;
    return Cmp::NE;
}

bool cmp_num(Num x, Cmp c, Num v) {
    switch (c) {
        case Cmp::LT: return n_lt(x, v);
        case Cmp::LE: return (x.is_int && v.is_int) ? x.i <= v.i : x.f() <= v.f();
        case Cmp::GT: return n_lt(v, x);
        case Cmp::GE: return n_ge(x, v);
        case Cmp::EQ: return n_eq(x, v);
        default: return !n_eq(x, v);
    }
}

struct Filter {
    enum K { CONST, AND, OR, NOT, SAME, EDGE, STATE, ATOM, GAP, DELTA } k = CONST;
    bool absf = false;
    bool cval = true;
    std::vector<Filter> args;
    std::string col;
    long long rel = 0;
    bool neg = false, miss = false, num = false;
    int dir = 0;  // 0 rise, 1 fall, 2 any
    Cmp cmp = Cmp::EQ;
    Value value;
    Num nval;
};

Filter parse_filter(const J& j) {
    Filter f;
    std::string t = j_str(j.get("type"));
    if (t == "const") {
        f.k = Filter::CONST;
        f.cval = truthy(j.get("value"));
    } else if (t == "and" || t == "or") {
        f.k = t == "and" ? Filter::AND : Filter::OR;
        const J* a = j.get("args");
        if (a)
            for (const J& x : a->a) f.args.push_back(parse_filter(x));
    } else if (t == "not") {
        f.k = Filter::NOT;
        f.args.push_back(parse_filter(*j.get("arg")));
    } else if (t == "same") {
        f.k = Filter::SAME;
        f.col = j_str(j.get("col"));
        f.rel = j_int(j.get("rel"), 0);
        f.neg = truthy(j.get("neg"));
        f.miss = j.get("miss") ? truthy(j.get("miss")) : f.neg;
    } else if (t == "edge") {
        f.k = Filter::EDGE;
        f.args.push_back(parse_filter(*j.get("pred")));
        std::string d = j_str(j.get("dir"));
        f.dir = d == "rise" ? 0 : (d == "fall" ? 1 : 2);
    } else if (t == "gap") {
        f.k = Filter::GAP;
        f.col = j_str(j.get("col"));
        f.cmp = parse_cmp(j_str(j.get("cmp")));
        f.nval = j_num(j.get("value"), n_int(0));
        f.absf = truthy(j.get("abs"));
    } else if (t == "delta") {
        f.k = Filter::DELTA;
        f.col = j_str(j.get("col"));
        f.cmp = parse_cmp(j_str(j.get("cmp")));
    } else if (t == "state") {
        f.k = Filter::STATE;
        const J* v = j.get("value");
        f.value = v ? j_value(*v) : v_null();
        f.cmp = j_str(j.get("cmp")) == "==" ? Cmp::EQ : Cmp::NE;
    } else {
        f.k = Filter::ATOM;
        f.col = j_str(j.get("col"));
        f.cmp = parse_cmp(j_str(j.get("cmp")));
        const J* v = j.get("value");
        f.value = v ? j_value(*v) : v_null();
        f.nval = j_num(v, n_int(0));
        f.rel = j_int(j.get("rel"), 0);
        f.num = truthy(j.get("num"));
    }
    return f;
}

const Value& getf(const Row* r, const std::string& col) {
    if (!r) return null_value();
    auto it = r->find(col);
    if (it == r->end()) return null_value();
    return it->second;
}

bool eval_filter(const Filter& f, const Row* r, const Row* p, const Row* n, const Value* s) {
    switch (f.k) {
        case Filter::CONST: return f.cval;
        case Filter::AND:
            for (const Filter& a : f.args)
                if (!eval_filter(a, r, p, n, s)) return false;
            return true;
        case Filter::OR:
            for (const Filter& a : f.args)
                if (eval_filter(a, r, p, n, s)) return true;
            return false;
        case Filter::NOT: return !eval_filter(f.args[0], r, p, n, s);
        case Filter::SAME: {
            const Row* o = f.rel < 0 ? p : n;
            if (!o) return f.miss;
            bool res = veq(getf(r, f.col), getf(o, f.col));
            return f.neg ? !res : res;
        }
        case Filter::EDGE: {
            if (!p) return false;
            bool a = eval_filter(f.args[0], p, nullptr, nullptr, nullptr);
            bool b = eval_filter(f.args[0], r, nullptr, nullptr, nullptr);
            if (f.dir == 0) return b && !a;
            if (f.dir == 1) return a && !b;
            return a != b;
        }
        case Filter::GAP: {
            if (!p) return false;
            std::optional<Num> a = to_num(getf(r, f.col)), b = to_num(getf(p, f.col));
            if (!a || !b) return false;
            Num d = n_sub(*a, *b);
            if (f.absf) d = n_abs(d);
            return cmp_num(d, f.cmp, f.nval);
        }
        case Filter::DELTA: {
            if (!p) return false;
            std::optional<Num> a = to_num(getf(r, f.col)), b = to_num(getf(p, f.col));
            if (!a || !b) return false;
            return cmp_num(*a, f.cmp, *b);
        }
        case Filter::STATE: {
            const Value& sv = s ? *s : null_value();
            bool e = veq(sv, f.value);
            return f.cmp == Cmp::EQ ? e : !e;
        }
        default: {
            const Row* src = f.rel == 0 ? r : (f.rel < 0 ? p : n);
            const Value& x = getf(src, f.col);
            if (f.num) {
                std::optional<Num> xn = to_num(x);
                if (!xn) return false;
                return cmp_num(*xn, f.cmp, f.nval);
            }
            bool e = veq(x, f.value);
            return f.cmp == Cmp::EQ ? e : !e;
        }
    }
}

struct NumFmt {
    std::string kind;
    bool has_round = false;
    long long round = 0;
    long long digits = 0;
};

NumFmt parse_fmt(const J* j) {
    NumFmt f;
    if (!j) return f;
    f.kind = j_str(j->get("kind"));
    const J* r = j->get("round");
    if (r && r->t != J::N) {
        f.has_round = true;
        f.round = j_int(r, 0);
    }
    f.digits = j_int(j->get("digits"), 0);
    return f;
}

Value fmt_num(Num v, const NumFmt& f) {
    if (f.has_round) {
        if (v.is_int) {
            if (f.round < 0) v = n_int((long long)py_round((double)v.i, f.round));
        } else {
            v = n_dbl(py_round(v.d, f.round));
        }
    }
    const std::string& k = f.kind;
    if (k == "int") return v.is_int ? v_int(v.i) : v_int((long long)std::nearbyint(v.d));
    if (k == "num") return v_double(v.f());
    if (k == "auto") {
        if (v.is_int) return v_str(std::to_string(v.i));
        double x = v.d;
        if (std::isfinite(x) && std::floor(x) == x && std::fabs(x) < 1e21) return v_str(int_str(x));
        return v_str(py_repr(x));
    }
    if (k == "float") return v_str(py_repr(v.f()));
    if (k == "fixed") return v_str(fixed_str(v.f(), (int)f.digits));
    return num_value(v);
}

struct Step {
    int k = 0;  // 0 strip 1 lower 2 upper 3 split 4 affix 5 noop
    std::string a, b;
    long long idx = 0;
};

std::vector<Step> parse_steps(const J* j) {
    std::vector<Step> out;
    if (!j) return out;
    for (const J& st : j->a) {
        Step s;
        std::string k = st.a.empty() ? std::string() : j_str(&st.a[0]);
        if (k == "strip") s.k = 0;
        else if (k == "lower") s.k = 1;
        else if (k == "upper") s.k = 2;
        else if (k == "split") {
            s.k = 3;
            s.a = st.a.size() > 1 ? j_str(&st.a[1]) : std::string();
            s.idx = st.a.size() > 2 ? j_int(&st.a[2], 0) : 0;
        } else if (k == "affix") {
            s.k = 4;
            s.a = st.a.size() > 1 ? j_str(&st.a[1]) : std::string();
            s.b = st.a.size() > 2 ? j_str(&st.a[2]) : std::string();
        } else s.k = 5;
        out.push_back(s);
    }
    return out;
}

std::string apply_steps(std::string s, const std::vector<Step>& steps) {
    for (const Step& st : steps) {
        switch (st.k) {
            case 0: s = py_strip(s); break;
            case 1: s = py_lower(s); break;
            case 2: s = py_upper(s); break;
            case 3: {
                std::vector<std::string> parts = py_split(s, st.a);
                long long n = (long long)parts.size();
                long long i = st.idx;
                if (i < 0) i += n;
                s = (i >= 0 && i < n) ? parts[(size_t)i] : std::string();
                break;
            }
            case 4: s = st.a + s + st.b; break;
            default: break;
        }
    }
    return s;
}

struct Part {
    bool is_lit = false;
    std::string lit, col;
    std::vector<Step> steps;
};

struct Column {
    std::string name, op, src, mode, p, q;
    Value value;
    std::vector<Step> steps;
    Num a, b;
    NumFmt fmt;
    std::vector<Part> parts;
    size_t feat = 0;
};

struct KeyItem {
    bool is_feat = false;
    size_t feat = 0;
    std::string col;
};

struct Feature {
    std::string kind, agg, src;
    bool pre = false, look = false;
    std::vector<KeyItem> part;
    long long L = 0, R = 0, pre_n = -1;
    bool desc = false;
    Value first;
    long long W = 1;
    bool partial = true;
    bool has_pred = false, has_cond = false;
    Filter pred, cond;
    Value init;
    Num step;
    std::vector<std::pair<Filter, Value>> rules;
};

struct Spec {
    std::string format;
    bool textual = false;
    bool has_filter = false;
    Filter filter;
    std::vector<Feature> feats;
    std::vector<size_t> pre, post, look;
    std::vector<Column> cols;
};

Spec build_spec(const std::string& text) {
    J j = parse_json(text);
    Spec sp;
    sp.format = j_str(j.get("format"));
    sp.textual = sp.format == "csv" || sp.format == "tsv";
    const J* fl = j.get("filter");
    if (fl && fl->t != J::N) {
        sp.has_filter = true;
        sp.filter = parse_filter(*fl);
    }
    const J* fe = j.get("features");
    if (fe) {
        for (const J& x : fe->a) {
            Feature f;
            f.kind = j_str(x.get("kind"));
            f.agg = j_str(x.get("agg"));
            f.src = j_str(x.get("src"));
            f.pre = j_str(x.get("stage")) == "pre";
            f.look = j_str(x.get("stage")) == "look";
            const J* pt = x.get("part");
            if (pt)
                for (const J& ki : pt->a) {
                    KeyItem it;
                    if (ki.get("feat")) {
                        it.is_feat = true;
                        it.feat = (size_t)j_int(ki.get("feat"), 0);
                    } else {
                        it.col = j_str(ki.get("col"));
                    }
                    f.part.push_back(it);
                }
            f.L = j_int(x.get("L"), 0);
            f.R = j_int(x.get("R"), 0);
            f.pre_n = x.get("pre") ? j_int(x.get("pre"), -1) : -1;
            f.desc = truthy(x.get("desc"));
            const J* fi = x.get("first");
            f.first = fi ? j_value(*fi) : v_int(0);
            const J* w = x.get("W");
            f.W = truthy(w) ? j_int(w, 1) : 1;
            const J* pa = x.get("partial");
            f.partial = pa ? truthy(pa) : true;
            const J* pr = x.get("pred");
            if (pr && pr->t != J::N) { f.has_pred = true; f.pred = parse_filter(*pr); }
            const J* co = x.get("cond");
            if (co && co->t != J::N) { f.has_cond = true; f.cond = parse_filter(*co); }
            const J* in = x.get("init");
            f.init = in ? j_value(*in) : v_null();
            f.step = j_num(x.get("step"), n_int(1));
            const J* ru = x.get("rules");
            if (ru)
                for (const J& r : ru->a)
                    if (r.a.size() >= 2) f.rules.emplace_back(parse_filter(r.a[0]), j_value(r.a[1]));
            sp.feats.push_back(std::move(f));
        }
    }
    for (size_t k = 0; k < sp.feats.size(); k++)
        (sp.feats[k].pre ? sp.pre : (sp.feats[k].look ? sp.look : sp.post)).push_back(k);
    const J* cs = j.get("columns");
    if (cs) {
        for (const J& x : cs->a) {
            Column c;
            c.name = j_str(x.get("name"));
            c.op = j_str(x.get("op"));
            c.src = j_str(x.get("src"));
            const J* v = x.get("value");
            c.value = v ? j_value(*v) : v_null();
            c.steps = parse_steps(x.get("steps"));
            c.a = j_num(x.get("a"), n_int(1));
            c.b = j_num(x.get("b"), n_int(0));
            c.fmt = parse_fmt(x.get("format"));
            c.feat = (size_t)j_int(x.get("feat"), 0);
            c.mode = j_str(x.get("mode"));
            c.p = j_str(x.get("p"));
            c.q = j_str(x.get("q"));
            const J* ps = x.get("parts");
            if (ps) {
                for (const J& pj : ps->a) {
                    Part pt;
                    if (pj.get("lit")) {
                        pt.is_lit = true;
                        pt.lit = j_str(pj.get("lit"));
                    } else {
                        pt.col = j_str(pj.get("col"));
                        pt.steps = parse_steps(pj.get("steps"));
                    }
                    c.parts.push_back(std::move(pt));
                }
            }
            sp.cols.push_back(std::move(c));
        }
    }
    return sp;
}

Value eval_column(const Spec& sp, const Column& c, const Row& r, const std::vector<Value>& fv) {
    const std::string& op = c.op;
    if (op == "copy") return getf(&r, c.src);
    if (op == "const") return c.value;
    if (op == "str") {
        const Value& v = getf(&r, c.src);
        if (v.type == ValueType::Null) return v_null();
        return v_str(apply_steps(tostr(v), c.steps));
    }
    if (op == "linear") {
        std::optional<Num> x = to_num(getf(&r, c.src));
        if (!x) return sp.textual ? v_str("") : v_null();
        return fmt_num(n_add(n_mul(c.a, *x), c.b), c.fmt);
    }
    if (op == "concat") {
        std::string out;
        for (const Part& p : c.parts) out += p.is_lit ? p.lit : apply_steps(tostr(getf(&r, p.col)), p.steps);
        return v_str(out);
    }
    if (op == "feat") {
        const Value& fvk = c.feat < fv.size() ? fv[c.feat] : null_value();
        if (c.mode == "linear") {
            std::optional<Num> x = to_num(fvk);
            if (!x) return sp.textual ? v_str("") : v_null();
            return fmt_num(n_add(n_mul(c.a, *x), c.b), c.fmt);
        }
        if (c.mode == "affix") return v_str(c.p + tostr(fvk) + c.q);
        return fvk;
    }
    throw std::runtime_error("unknown column op " + op);
}

Num nsum(const std::deque<std::optional<Num>>& q, size_t& cnt) {
    Num s = n_int(0), c = n_int(0);
    cnt = 0;
    for (const auto& ox : q) {
        if (!ox) continue;
        cnt++;
        Num x = *ox;
        Num t = n_add(s, x);
        if (n_ge(n_abs(s), n_abs(x))) c = n_add(c, n_add(n_sub(s, t), x));
        else c = n_add(c, n_add(n_sub(x, t), s));
        s = t;
    }
    return n_add(s, c);
}

// ---------------------------------------------------------------------------
// Engine
// ---------------------------------------------------------------------------
void write_value(std::string& out, const Value& v);
inline void write_value_fwd(std::string& out, const Value& v) { write_value(out, v); }
struct LItem {
    long long seq = 0;
    Value v;
};

struct FState {
    Num s = n_int(0);
    long long c = 0;
    std::deque<std::optional<Num>> q;
    Value v = v_null();
    // look-stage (partitioned) state
    std::map<std::string, std::pair<Value, Row>> sg;                     // pseg / pctr
    std::map<std::string, std::pair<Num, long long>> pc;                 // pcum
    std::map<std::string, std::pair<std::deque<LItem>, long long>> cw;   // cwin: items, pending
    std::map<std::string, std::vector<LItem>> gg;                        // grp: open groups
    std::map<std::string, std::string> gc;                               // grp: prefix -> key
};

struct HEnt {
    Row rec;
    std::vector<Value> fv;
    long long need = 0;
};

bool is_numv(const Value& v) { return v.type == ValueType::Int || v.type == ValueType::Double; }

bool val_less(const Value& a, const Value& b) {
    if (is_numv(a)) return n_lt(value_num(a), value_num(b));
    return a.string_value < b.string_value;
}

Value wagg(const std::string& agg, const std::vector<Value>& vals, size_t i, bool desc) {
    if (agg == "rn") return v_int((long long)i + 1);
    if (agg == "rn_end") return v_int((long long)(vals.size() - i));
    if (agg == "rank" || agg == "dense_rank") {
        const Value& c = vals[i];
        if (c.type == ValueType::Null) return v_null();
        bool cn = is_numv(c);
        std::vector<Value> better;
        for (const Value& v : vals) {
            if (v.type == ValueType::Null || is_numv(v) != cn) continue;
            if (!cn && v.type != ValueType::String) continue;
            if (desc ? val_less(c, v) : val_less(v, c)) better.push_back(v);
        }
        if (agg == "rank") return v_int((long long)better.size() + 1);
        std::sort(better.begin(), better.end(), val_less);
        long long d = 0;
        for (size_t k = 0; k < better.size(); k++)
            if (k == 0 || val_less(better[k - 1], better[k])) d++;
        return v_int(d + 1);
    }
    std::deque<std::optional<Num>> nums;
    for (const Value& v : vals)
        if (is_numv(v)) nums.push_back(value_num(v));
    if (agg == "count") return v_int((long long)nums.size());
    if (nums.empty()) return v_null();
    if (agg == "sum" || agg == "mean") {
        size_t cnt = 0;
        Num s = nsum(nums, cnt);
        if (agg == "sum") return num_value(s);
        return v_double(s.f() / (double)cnt);
    }
    std::vector<Num> ns;
    for (const auto& x : nums) ns.push_back(*x);
    if (agg == "min") {
        Num m = ns[0];
        for (const Num& x : ns) if (n_lt(x, m)) m = x;
        return num_value(m);
    }
    if (agg == "max") {
        Num m = ns[0];
        for (const Num& x : ns) if (n_lt(m, x)) m = x;
        return num_value(m);
    }
    if (agg == "median") {
        std::stable_sort(ns.begin(), ns.end(), n_lt);
        return num_value(ns[(ns.size() - 1) / 2]);
    }
    throw std::runtime_error("unknown aggregate " + agg);
}

std::string look_key(const Feature& f, const Row& rec, const std::vector<Value>& fv, long long n = -1) {
    std::string o = "[";
    size_t m = n < 0 ? f.part.size() : std::min((size_t)n, f.part.size());
    for (size_t k = 0; k < m; k++) {
        if (k) o += ',';
        const KeyItem& it = f.part[k];
        if (it.is_feat) write_value_fwd(o, it.feat < fv.size() ? fv[it.feat] : null_value());
        else write_value_fwd(o, getf(&rec, it.col));
    }
    return o + "]";
}

Value look_value(const Feature& f, const Row& rec) {
    if (f.src.empty()) return v_null();
    const Value& x = getf(&rec, f.src);
    std::optional<Num> n = to_num(x);
    if (n) return num_value(*n);
    if (x.type == ValueType::String && !x.string_value.empty()) return x;
    return v_null();
}

struct Pend {
    Row rec;
    std::vector<Value> fv;
};

struct EState {
    std::optional<Row> a;
    std::optional<Pend> pend;
    std::optional<Row> lk;
    std::vector<FState> fs;
    long long n = 0, h0 = 0;
    std::deque<HEnt> H;
};

Value feat_step(const Feature& f, FState& st, const Row& r, const Row* p) {
    if (f.kind == "cum") {
        if (f.agg == "count") {
            if (!f.has_pred || eval_filter(f.pred, &r, p, nullptr, nullptr)) st.c += 1;
            return v_int(st.c);
        }
        std::optional<Num> x = to_num(getf(&r, f.src));
        if (x) {
            st.s = n_add(st.s, *x);
            st.c += 1;
        }
        if (f.agg == "sum") return num_value(st.s);
        if (st.c) return v_double(st.s.f() / (double)st.c);
        return v_null();
    }
    if (f.kind == "win") {
        std::optional<Num> v;
        if (f.agg == "count") v = n_int((!f.has_pred || eval_filter(f.pred, &r, p, nullptr, nullptr)) ? 1 : 0);
        else v = to_num(getf(&r, f.src));
        st.q.push_back(v);
        while ((long long)st.q.size() > f.W) st.q.pop_front();
        if (!f.partial && (long long)st.q.size() < f.W) return v_null();
        size_t cnt = 0;
        Num s = nsum(st.q, cnt);
        if (f.agg == "mean") return cnt ? v_double(s.f() / (double)cnt) : v_null();
        return num_value(s);
    }
    if (f.kind == "seg") {
        if (f.has_cond && eval_filter(f.cond, &r, p, nullptr, &st.v)) st.v = num_value(n_add(value_num(st.v), f.step));
        return st.v;
    }
    if (f.kind == "mode") {
        Value cur = st.v;
        for (const auto& rl : f.rules) {
            if (eval_filter(rl.first, &r, p, nullptr, &cur)) {
                st.v = rl.second;
                break;
            }
        }
        return st.v;
    }
    throw std::runtime_error("unknown feature kind " + f.kind);
}

FState feat_init(const Feature& f) {
    FState s;
    if (f.kind != "cum" && f.kind != "win") s.v = f.init;
    return s;
}

struct Engine {
    const Spec* sp = nullptr;
    EState st;

    void reset() {
        st = EState();
        for (const Feature& f : sp->feats) st.fs.push_back(feat_init(f));
    }

    Row make_row(const Row& rec, const std::vector<Value>& fv) {
        Row out;
        for (const Column& c : sp->cols) out[c.name] = eval_column(*sp, c, rec, fv);
        return out;
    }

    void final_row(const Pend& pend, const Row* nxt, std::vector<Row>& outs) {
        const Row* a = st.a ? &*st.a : nullptr;
        if (sp->has_filter && !eval_filter(sp->filter, &pend.rec, a, nxt, nullptr)) return;
        std::vector<Value> fv = pend.fv;
        if (!sp->post.empty()) {
            const Row* lk = st.lk ? &*st.lk : nullptr;
            for (size_t k : sp->post) fv[k] = feat_step(sp->feats[k], st.fs[k], pend.rec, lk);
            st.lk = pend.rec;
        }
        if (!sp->look.empty()) {
            look_push(pend.rec, std::move(fv), outs);
            return;
        }
        outs.push_back(make_row(pend.rec, fv));
    }

    std::vector<Row> push(Row rec) {
        std::vector<Value> fv(sp->feats.size(), v_null());
        const Row* prev = st.pend ? &st.pend->rec : nullptr;
        for (size_t k : sp->pre) fv[k] = feat_step(sp->feats[k], st.fs[k], rec, prev);
        std::vector<Row> outs;
        std::optional<Pend> old = std::move(st.pend);
        if (old) final_row(*old, &rec, outs);
        if (old) st.a = std::move(old->rec);
        else st.a.reset();
        Pend np;
        np.rec = std::move(rec);
        np.fv = std::move(fv);
        st.pend = std::move(np);
        return outs;
    }

    std::vector<Row> finish() {
        std::vector<Row> outs;
        if (st.pend) {
            Pend old = std::move(*st.pend);
            st.pend.reset();
            final_row(old, nullptr, outs);
            st.a = std::move(old.rec);
        }
        if (!sp->look.empty() && !st.H.empty()) {
            look_finish();
            drain(outs);
        }
        return outs;
    }

    void resolve(long long seq, size_t k, Value v) {
        HEnt& e = st.H[(size_t)(seq - st.h0)];
        e.fv[k] = std::move(v);
        e.need -= 1;
    }

    Value cwin_eval(const Feature& f, const std::deque<LItem>& q, long long j) {
        long long lo = std::max(0LL, j - f.L);
        long long hi = std::min((long long)q.size(), j + f.R + 1);
        if (!f.partial && hi - lo < f.L + f.R + 1) return v_null();
        std::vector<Value> w;
        for (long long x = lo; x < hi; x++) w.push_back(q[(size_t)x].v);
        return wagg(f.agg, w, (size_t)(j - lo), f.desc);
    }

    void grp_close(const Feature& f, size_t k, FState& ls, const std::string& key) {
        auto it = ls.gg.find(key);
        if (it == ls.gg.end()) return;
        std::vector<LItem> lst = std::move(it->second);
        ls.gg.erase(it);
        std::vector<Value> vals;
        for (const LItem& x : lst) vals.push_back(x.v);
        for (size_t i = 0; i < lst.size(); i++) resolve(lst[i].seq, k, wagg(f.agg, vals, i, f.desc));
    }

    void look_push(const Row& rec, std::vector<Value> fv0, std::vector<Row>& outs) {
        long long seq = st.n++;
        st.H.push_back(HEnt());
        HEnt& ent = st.H.back();
        ent.rec = rec;
        ent.fv = std::move(fv0);
        for (size_t k : sp->look) {
            const Feature& f = sp->feats[k];
            FState& ls = st.fs[k];
            HEnt& en = st.H.back();
            std::vector<Value>& fv = en.fv;
            std::string key = look_key(f, rec, fv);
            if (f.kind == "pseg" || f.kind == "pctr") {
                auto it = ls.sg.find(key);
                Value v;
                if (f.kind == "pseg") {
                    if (it == ls.sg.end()) v = f.init;
                    else {
                        v = it->second.first;
                        if (f.has_cond && eval_filter(f.cond, &rec, &it->second.second, nullptr, &v))
                            v = num_value(n_add(value_num(v), f.step));
                    }
                } else {
                    const Row* pr = it == ls.sg.end() ? nullptr : &it->second.second;
                    const Value* ps = it == ls.sg.end() ? nullptr : &it->second.first;
                    if (f.has_cond && eval_filter(f.cond, &rec, pr, nullptr, ps)) v = f.init;
                    else if (it == ls.sg.end()) v = f.first;
                    else v = num_value(n_add(value_num(it->second.first), f.step));
                }
                ls.sg[key] = std::make_pair(v, rec);
                fv[k] = v;
            } else if (f.kind == "pcum") {
                auto& e = ls.pc[key];
                if (f.agg == "count") {
                    e.second += 1;
                    fv[k] = v_int(e.second);
                } else {
                    std::optional<Num> x = to_num(getf(&rec, f.src));
                    if (x) {
                        e.first = n_add(e.first, *x);
                        e.second += 1;
                    }
                    if (f.agg == "sum") fv[k] = num_value(e.first);
                    else fv[k] = e.second ? v_double(e.first.f() / (double)e.second) : v_null();
                }
            } else if (f.kind == "cwin") {
                auto& e = ls.cw[key];
                std::deque<LItem>& q = e.first;
                LItem li;
                li.seq = seq;
                li.v = look_value(f, rec);
                q.push_back(li);
                e.second += 1;
                en.need += 1;
                if (e.second > f.R) {
                    long long j = (long long)q.size() - e.second;
                    e.second -= 1;
                    resolve(q[(size_t)j].seq, k, cwin_eval(f, q, j));
                }
                long long drop = (long long)q.size() - e.second - f.L;
                while (drop-- > 0) q.pop_front();
            } else if (f.kind == "grp") {
                if (f.pre_n >= 0) {
                    std::string pk = look_key(f, rec, fv, f.pre_n);
                    auto it = ls.gc.find(pk);
                    if (it != ls.gc.end() && it->second != key && ls.gg.count(it->second)) {
                        std::string old = it->second;
                        grp_close(f, k, ls, old);
                    }
                    ls.gc[pk] = key;
                }
                LItem li;
                li.seq = seq;
                li.v = look_value(f, rec);
                ls.gg[key].push_back(li);
                st.H.back().need += 1;
            }
        }
        drain(outs);
    }

    void look_finish() {
        for (size_t k : sp->look) {
            const Feature& f = sp->feats[k];
            FState& ls = st.fs[k];
            if (f.kind == "cwin") {
                for (auto& kv : ls.cw) {
                    auto& e = kv.second;
                    while (e.second > 0) {
                        long long j = (long long)e.first.size() - e.second;
                        e.second -= 1;
                        resolve(e.first[(size_t)j].seq, k, cwin_eval(f, e.first, j));
                    }
                }
            } else if (f.kind == "grp") {
                std::vector<std::string> keys;
                for (const auto& kv : ls.gg) keys.push_back(kv.first);
                for (const std::string& key : keys) grp_close(f, k, ls, key);
                ls.gc.clear();
            }
        }
    }

    void drain(std::vector<Row>& outs) {
        while (!st.H.empty() && st.H.front().need == 0) {
            outs.push_back(make_row(st.H.front().rec, st.H.front().fv));
            st.H.pop_front();
            st.h0++;
        }
    }
};

// ---- state (de)serialisation ----
void write_value(std::string& out, const Value& v) {
    switch (v.type) {
        case ValueType::Null: out += "null"; break;
        case ValueType::Bool: out += v.bool_value ? "true" : "false"; break;
        case ValueType::Int: out += std::to_string(v.int_value); break;
        case ValueType::Double: {
            double d = v.double_value;
            if (std::isnan(d)) out += "NaN";
            else if (std::isinf(d)) out += d > 0 ? "Infinity" : "-Infinity";
            else out += py_repr(d);
            break;
        }
        default: write_json_str(out, v.string_value);
    }
}

void write_row(std::string& out, const std::optional<Row>& r) {
    if (!r) {
        out += "null";
        return;
    }
    out += '{';
    bool first = true;
    for (const auto& kv : *r) {
        if (!first) out += ',';
        first = false;
        write_json_str(out, kv.first);
        out += ':';
        write_value(out, kv.second);
    }
    out += '}';
}

void write_items(std::string& o, const std::deque<LItem>& q) {
    o += '[';
    bool first = true;
    for (const LItem& x : q) {
        if (!first) o += ',';
        first = false;
        o += '[' + std::to_string(x.seq) + ',';
        write_value(o, x.v);
        o += ']';
    }
    o += ']';
}

void dump_look(std::string& o, const Feature& f, const FState& fs) {
    o += '{';
    bool first = true;
    auto sep = [&](const std::string& key) {
        if (!first) o += ',';
        first = false;
        write_json_str(o, key);
        o += ':';
    };
    if (f.kind == "pseg" || f.kind == "pctr") {
        for (const auto& kv : fs.sg) {
            sep(kv.first);
            o += '[';
            write_value(o, kv.second.first);
            o += ',';
            write_row(o, kv.second.second);
            o += ']';
        }
    } else if (f.kind == "pcum") {
        for (const auto& kv : fs.pc) {
            sep(kv.first);
            o += '[';
            write_value(o, num_value(kv.second.first));
            o += ',' + std::to_string(kv.second.second) + ']';
        }
    } else if (f.kind == "cwin") {
        for (const auto& kv : fs.cw) {
            sep(kv.first);
            o += '[';
            write_items(o, kv.second.first);
            o += ',' + std::to_string(kv.second.second) + ']';
        }
    } else if (f.kind == "grp") {
        o += "\"g\":{";
        bool f2 = true;
        for (const auto& kv : fs.gg) {
            if (!f2) o += ',';
            f2 = false;
            write_json_str(o, kv.first);
            o += ':';
            write_items(o, std::deque<LItem>(kv.second.begin(), kv.second.end()));
        }
        o += "},\"c\":{";
        f2 = true;
        for (const auto& kv : fs.gc) {
            if (!f2) o += ',';
            f2 = false;
            write_json_str(o, kv.first);
            o += ':';
            write_json_str(o, kv.second);
        }
        o += '}';
    }
    o += '}';
}

std::deque<LItem> load_items(const J& j) {
    std::deque<LItem> q;
    for (const J& x : j.a) {
        if (x.a.size() != 2) throw std::runtime_error("bad state");
        LItem li;
        li.seq = j_int(&x.a[0], 0);
        li.v = j_value(x.a[1]);
        q.push_back(li);
    }
    return q;
}

Row j_row(const J& j);

void load_look(const J& x, const Feature& f, FState& fs) {
    if (x.t != J::O) throw std::runtime_error("bad state");
    if (f.kind == "grp") {
        const J* g = x.get("g");
        const J* c = x.get("c");
        if (g)
            for (const auto& kv : g->o) {
                std::deque<LItem> q = load_items(kv.second);
                fs.gg[kv.first] = std::vector<LItem>(q.begin(), q.end());
            }
        if (c)
            for (const auto& kv : c->o) fs.gc[kv.first] = j_str(&kv.second);
        return;
    }
    for (const auto& kv : x.o) {
        const J& e = kv.second;
        if (e.t != J::A || e.a.size() != 2) throw std::runtime_error("bad state");
        if (f.kind == "pseg" || f.kind == "pctr") fs.sg[kv.first] = std::make_pair(j_value(e.a[0]), j_row(e.a[1]));
        else if (f.kind == "pcum") fs.pc[kv.first] = std::make_pair(j_num(&e.a[0], n_int(0)), j_int(&e.a[1], 0));
        else if (f.kind == "cwin") fs.cw[kv.first] = std::make_pair(load_items(e.a[0]), j_int(&e.a[1], 0));
    }
}

std::string dump_state(const Spec& sp, const EState& st, const std::vector<Row>* oq = nullptr, long long ob = 0,
                       unsigned long long off = 0) {
    std::string o = "{\"a\":";
    write_row(o, st.a);
    o += ",\"p\":";
    if (st.pend) {
        o += '[';
        write_row(o, st.pend->rec);
        o += ",[";
        for (size_t k = 0; k < st.pend->fv.size(); k++) {
            if (k) o += ',';
            write_value(o, st.pend->fv[k]);
        }
        o += "]]";
    } else {
        o += "null";
    }
    o += ",\"l\":";
    write_row(o, st.lk);
    o += ",\"f\":[";
    for (size_t k = 0; k < st.fs.size(); k++) {
        if (k) o += ',';
        const FState& f = st.fs[k];
        const std::string& kind = sp.feats[k].kind;
        if (kind == "cum") {
            o += '[';
            write_value(o, num_value(f.s));
            o += ',' + std::to_string(f.c) + ']';
        } else if (kind == "win") {
            o += '[';
            bool first = true;
            for (const auto& x : f.q) {
                if (!first) o += ',';
                first = false;
                if (x) write_value(o, num_value(*x));
                else o += "null";
            }
            o += ']';
        } else if (sp.feats[k].look) {
            dump_look(o, sp.feats[k], f);
        } else {
            write_value(o, f.v);
        }
    }
    o += "],\"n\":" + std::to_string(st.n) + ",\"h0\":" + std::to_string(st.h0) + ",\"H\":[";
    for (size_t k = 0; k < st.H.size(); k++) {
        if (k) o += ',';
        o += '[';
        write_row(o, st.H[k].rec);
        o += ",[";
        for (size_t x = 0; x < st.H[k].fv.size(); x++) {
            if (x) o += ',';
            write_value(o, st.H[k].fv[x]);
        }
        o += "]," + std::to_string(st.H[k].need) + ']';
    }
    o += ']';
    if (oq) {
        o += ",\"off\":" + std::to_string(off) + ",\"ob\":" + std::to_string(ob) + ",\"oq\":[";
        for (size_t k = 0; k < oq->size(); k++) {
            if (k) o += ',';
            write_row(o, (*oq)[k]);
        }
        o += ']';
    }
    o += '}';
    return o;
}

Row j_row(const J& j) {
    Row r;
    if (j.t != J::O) throw std::runtime_error("expected a JSON object");
    for (const auto& kv : j.o) r[kv.first] = j_value(kv.second);
    return r;
}

std::optional<Row> j_opt_row(const J* j) {
    if (!j || j->t == J::N) return std::nullopt;
    return j_row(*j);
}

bool load_state(const Spec& sp, const std::string& text, EState& st, std::deque<Row>* oq = nullptr, long long* ob = nullptr,
                long long* off = nullptr) {
    try {
        J j = parse_json(text);
        if (j.t != J::O) return false;
        EState ns;
        ns.a = j_opt_row(j.get("a"));
        ns.lk = j_opt_row(j.get("l"));
        const J* p = j.get("p");
        if (p && p->t == J::A && p->a.size() == 2) {
            Pend pd;
            pd.rec = j_row(p->a[0]);
            for (const J& x : p->a[1].a) pd.fv.push_back(j_value(x));
            if (pd.fv.size() != sp.feats.size()) return false;
            ns.pend = std::move(pd);
        }
        const J* f = j.get("f");
        if (!f || f->t != J::A || f->a.size() != sp.feats.size()) return false;
        for (size_t k = 0; k < sp.feats.size(); k++) {
            const J& x = f->a[k];
            FState fs;
            const std::string& kind = sp.feats[k].kind;
            if (kind == "cum") {
                if (x.t != J::A || x.a.size() != 2) return false;
                fs.s = j_num(&x.a[0], n_int(0));
                fs.c = j_int(&x.a[1], 0);
            } else if (kind == "win") {
                if (x.t != J::A) return false;
                for (const J& e : x.a) {
                    if (e.t == J::N) fs.q.push_back(std::nullopt);
                    else fs.q.push_back(j_num(&e, n_int(0)));
                }
            } else if (sp.feats[k].look) {
                load_look(x, sp.feats[k], fs);
            } else {
                fs.v = j_value(x);
            }
            ns.fs.push_back(std::move(fs));
        }
        ns.n = j_int(j.get("n"), 0);
        ns.h0 = j_int(j.get("h0"), 0);
        const J* H = j.get("H");
        if (H)
            for (const J& e : H->a) {
                if (e.t != J::A || e.a.size() != 3) return false;
                HEnt he;
                he.rec = j_row(e.a[0]);
                for (const J& v : e.a[1].a) he.fv.push_back(j_value(v));
                if (he.fv.size() != sp.feats.size()) return false;
                he.need = j_int(&e.a[2], 0);
                ns.H.push_back(std::move(he));
            }
        if (oq) {
            oq->clear();
            const J* q = j.get("oq");
            if (q)
                for (const J& r : q->a) oq->push_back(j_row(r));
            if (ob) *ob = q ? j_int(j.get("ob"), 0) : 0;
            if (off && j.get("off")) *off = j_int(j.get("off"), 0);
        }
        st = std::move(ns);
        return true;
    } catch (const std::exception&) {
        return false;
    }
}

// ---------------------------------------------------------------------------
// Input readers
// ---------------------------------------------------------------------------
class ByteReader {
public:
    ~ByteReader() { close(); }
    void open(const std::string& path, unsigned long long off) {
        close();
        f_ = std::fopen(path.c_str(), "rb");
        if (!f_) throw std::runtime_error("cannot open " + path);
        seek(off);
    }
    void close() {
        if (f_) std::fclose(f_);
        f_ = nullptr;
    }
    void seek(unsigned long long off) {
        if (fseeko(f_, (off_t)off, SEEK_SET) != 0) throw std::runtime_error("seek failed");
        i_ = n_ = 0;
        pos_ = off;
    }
    unsigned long long pos() const { return pos_; }
    int peek() {
        if (i_ >= n_ && !fill()) return -1;
        return (unsigned char)buf_[i_];
    }
    int get() {
        int c = peek();
        if (c >= 0) {
            i_++;
            pos_++;
        }
        return c;
    }
    // Reads one line (without the '\n'); returns false at EOF.
    bool line(std::string& out) {
        out.clear();
        if (peek() < 0) return false;
        while (true) {
            if (i_ >= n_ && !fill()) return true;
            const char* start = buf_.data() + i_;
            const void* nl = std::memchr(start, '\n', n_ - i_);
            if (nl) {
                size_t len = (size_t)((const char*)nl - start);
                out.append(start, len);
                i_ += len + 1;
                pos_ += len + 1;
                return true;
            }
            out.append(start, n_ - i_);
            pos_ += n_ - i_;
            i_ = n_;
        }
    }

private:
    bool fill() {
        if (!f_) return false;
        n_ = std::fread(buf_.data(), 1, buf_.size(), f_);
        i_ = 0;
        return n_ > 0;
    }
    std::FILE* f_ = nullptr;
    std::vector<char> buf_ = std::vector<char>(1 << 16);
    size_t i_ = 0, n_ = 0;
    unsigned long long pos_ = 0;
};

std::string rstrip_crlf(std::string s) {
    while (!s.empty() && (s.back() == '\r' || s.back() == '\n')) s.pop_back();
    return s;
}

std::vector<std::string> parse_csv_line(const std::string& s, char delim) {
    std::vector<std::string> out;
    std::string cur;
    size_t i = 0, n = s.size();
    bool at_start = true, quoted = false;
    while (i < n) {
        char c = s[i];
        if (quoted) {
            if (c == '"') {
                if (i + 1 < n && s[i + 1] == '"') {
                    cur += '"';
                    i += 2;
                    continue;
                }
                quoted = false;
                i++;
                continue;
            }
            cur += c;
            i++;
            continue;
        }
        if (c == delim) {
            out.push_back(cur);
            cur.clear();
            at_start = true;
            i++;
            continue;
        }
        if (c == '"' && at_start) {
            quoted = true;
            at_start = false;
            i++;
            continue;
        }
        at_start = false;
        cur += c;
        i++;
    }
    out.push_back(cur);
    return out;
}

class Source {
public:
    void open(const std::string& path, const std::string& fmt, unsigned long long start) {
        fmt_ = fmt;
        done_ = false;
        header_.clear();
        if (fmt == "csv" || fmt == "tsv") {
            delim_ = fmt == "csv" ? ',' : '\t';
            rd_.open(path, 0);
            std::string first;
            rd_.line(first);
            unsigned long long header_end = rd_.pos();
            if (first.compare(0, 3, "\xEF\xBB\xBF") == 0) first = first.substr(3);
            first = rstrip_crlf(first);
            if (!first.empty()) header_ = parse_csv_line(first, delim_);
            rd_.seek(start > header_end ? start : header_end);
        } else if (fmt == "jsonl" || fmt == "json") {
            rd_.open(path, start);
            if (start == 0) {
                if (rd_.get() == 0xEF && rd_.get() == 0xBB && rd_.get() == 0xBF) {
                } else {
                    rd_.seek(0);
                }
            }
        } else {
            throw std::runtime_error("unsupported format " + fmt);
        }
    }

    bool next(Row& rec, unsigned long long& end) {
        if (done_) return false;
        if (fmt_ == "csv" || fmt_ == "tsv") {
            std::string line;
            while (rd_.line(line)) {
                std::string s = rstrip_crlf(line);
                if (s.empty()) continue;
                std::vector<std::string> vals = parse_csv_line(s, delim_);
                rec.clear();
                for (size_t k = 0; k < header_.size(); k++) rec[header_[k]] = v_str(k < vals.size() ? vals[k] : std::string());
                end = rd_.pos();
                return true;
            }
            done_ = true;
            return false;
        }
        if (fmt_ == "jsonl") {
            std::string line;
            while (rd_.line(line)) {
                std::string s = rstrip_crlf(line);
                bool blank = true;
                for (char c : s)
                    if (!is_space_ascii((unsigned char)c)) { blank = false; break; }
                if (blank) continue;
                rec = j_row(parse_json(s));
                end = rd_.pos();
                return true;
            }
            done_ = true;
            return false;
        }
        // JSON array
        int c;
        while (true) {
            c = rd_.peek();
            if (c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == ',' || c == '[') {
                rd_.get();
                continue;
            }
            break;
        }
        if (c < 0 || c == ']') {
            done_ = true;
            return false;
        }
        if (c != '{') throw std::runtime_error("unexpected data in JSON array");
        std::string obj;
        int depth = 0;
        bool in_str = false, esc = false;
        while (true) {
            c = rd_.get();
            if (c < 0) throw std::runtime_error("truncated JSON array");
            obj += (char)c;
            if (in_str) {
                if (esc) esc = false;
                else if (c == '\\') esc = true;
                else if (c == '"') in_str = false;
                continue;
            }
            if (c == '"') in_str = true;
            else if (c == '{' || c == '[') depth++;
            else if (c == '}' || c == ']') {
                depth--;
                if (depth == 0) break;
            }
        }
        rec = j_row(parse_json(obj));
        end = rd_.pos();
        return true;
    }

private:
    std::string fmt_;
    char delim_ = ',';
    bool done_ = false;
    std::vector<std::string> header_;
    ByteReader rd_;
};

// ---------------------------------------------------------------------------
// Progress checkpoint
// ---------------------------------------------------------------------------
unsigned long long fnv1a(const std::string& s, unsigned long long h) {
    for (char ch : s) {
        h ^= (unsigned char)ch;
        h *= 1099511628211ULL;
    }
    return h;
}

std::string hex64(unsigned long long v) {
    char b[24];
    std::snprintf(b, sizeof b, "%016llx", v);
    return b;
}

std::string hash_hex(const std::string& s) {
    return hex64(fnv1a(s, 14695981039346656037ULL)) + hex64(fnv1a(s, 0x84222325cbf29ce4ULL ^ 0x5bd1e995ULL));
}

void put64(std::string& out, long long v) {
    unsigned long long u = (unsigned long long)v;
    for (int k = 0; k < 8; k++) out += (char)((u >> (8 * k)) & 0xFF);
}

long long get64(const char* p) {
    unsigned long long u = 0;
    for (int k = 7; k >= 0; k--) u = (u << 8) | (unsigned char)p[k];
    return (long long)u;
}

std::string join_path(const std::string& a, const std::string& b) {
    if (a.empty()) return b;
    if (a.back() == '/') return a + b;
    return a + "/" + b;
}

std::string absolute_path(const std::string& path) {
    std::string full = path;
    if (path.empty() || path[0] != '/') {
        std::vector<char> buf(4096);
        while (getcwd(buf.data(), buf.size()) == nullptr) {
            if (errno != ERANGE || buf.size() > (1u << 20)) return path;
            buf.resize(buf.size() * 2);
        }
        full = join_path(std::string(buf.data()), path);
    }
    std::vector<std::string> parts;
    size_t i = 0;
    while (i <= full.size()) {
        size_t j = full.find('/', i);
        if (j == std::string::npos) j = full.size();
        std::string comp = full.substr(i, j - i);
        if (comp == "..") {
            if (!parts.empty()) parts.pop_back();
        } else if (!comp.empty() && comp != ".") {
            parts.push_back(comp);
        }
        i = j + 1;
    }
    std::string out;
    for (const std::string& c : parts) out += "/" + c;
    return out.empty() ? "/" : out;
}

void make_dirs(const std::string& d) {
    std::string cur;
    size_t i = 0;
    while (i <= d.size()) {
        size_t j = d.find('/', i);
        if (j == std::string::npos) j = d.size();
        cur = d.substr(0, j);
        if (!cur.empty()) ::mkdir(cur.c_str(), 0755);
        i = j + 1;
    }
}

class Progress {
public:
    Progress(const std::string& cache_dir, const std::string& path, const std::string& sig) {
        std::string ap = absolute_path(path);
        std::string d = join_path(cache_dir, "cpp-" + hash_hex(sig + std::string(1, '\0') + ap).substr(0, 32));
        make_dirs(d);
        unsigned long long size = 0;
        struct stat stbuf;
        if (::stat(path.c_str(), &stbuf) == 0) size = (unsigned long long)stbuf.st_size;
        std::string head;
        {
            std::ifstream in(path, std::ios::binary);
            std::vector<char> b(1 << 16);
            in.read(b.data(), (std::streamsize)b.size());
            head.assign(b.data(), (size_t)in.gcount());
        }
        std::string meta = "{\"head\":\"" + hash_hex(head) + "\",\"module\":\"" + sig + "\",\"path\":";
        write_json_str(meta, ap);
        meta += ",\"size\":" + std::to_string(size) + "}";
        std::string meta_path = join_path(d, "meta.json");
        prog_path_ = join_path(d, "progress.bin");
        std::string old;
        {
            std::ifstream in(meta_path, std::ios::binary);
            if (in) old.assign(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
        }
        if (old != meta) {
            std::ofstream out(meta_path, std::ios::binary | std::ios::trunc);
            out << meta;
            out.close();
            std::remove(prog_path_.c_str());
        }
        {
            std::ofstream touch(prog_path_, std::ios::binary | std::ios::app);
        }
        f_.open(prog_path_, std::ios::in | std::ios::out | std::ios::binary);
    }

    bool read(long long& status, long long& count, long long& offset, std::string& blob, bool& has_state) {
        status = count = offset = 0;
        has_state = false;
        blob.clear();
        if (!f_.is_open()) return false;
        f_.clear();
        f_.seekg(0);
        char h[32];
        f_.read(h, 32);
        if (f_.gcount() < 32) {
            f_.clear();
            return false;
        }
        long long n = get64(h + 24);
        n_ = n;
        long long st = get64(h), ct = get64(h + 8), of = get64(h + 16);
        if (n > 0) {
            blob.resize((size_t)n);
            f_.read(&blob[0], n);
            if (f_.gcount() != n) {
                f_.clear();
                blob.clear();
                return false;
            }
            has_state = true;
        }
        f_.clear();
        status = st;
        count = ct;
        offset = of;
        return true;
    }

    void write(long long status, long long count, long long offset, const std::string& blob) {
        if (!f_.is_open()) return;
        std::string data;
        put64(data, status);
        put64(data, count);
        put64(data, offset);
        put64(data, (long long)blob.size());
        n_ = (long long)blob.size();
        data += blob;
        f_.clear();
        f_.seekp(0);
        f_.write(data.data(), (std::streamsize)data.size());
        f_.flush();
    }

    void write_count(long long count, long long offset) {
        if (!f_.is_open()) return;
        std::string data;
        put64(data, 0);
        put64(data, count);
        put64(data, offset);
        put64(data, n_);
        f_.clear();
        f_.seekp(0);
        f_.write(data.data(), (std::streamsize)data.size());
        f_.flush();
    }

private:
    long long n_ = 0;
    std::string prog_path_;
    std::fstream f_;
};

const char* const SPEC_JSON = @@SPEC@@;
const char* const SPEC_SIGNATURE = "@@SIG@@";

}  // namespace

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------
struct DynamicPreprocessor::Impl {
    std::size_t buffer = 1024;
    bool use_cache = false;
    std::string cache_dir;
    Spec spec;
    Engine eng;
    Source src;
    std::unique_ptr<Progress> prog;
    long long count = 0;
    unsigned long long last = 0;
    unsigned long long qend = 0;  // input offset matching the pending queue
    std::deque<Row> oq;           // completed rows not yet delivered
    long long skip = 0;           // rows to drop while replaying after a resume
    long long base = 0;           // delivered-row count at the last checkpoint
    int phase = 0;  // 0 closed, 1 reading, 2 finished, 3 done
    // a full state checkpoint is written at most every CKPT delivered rows;
    // resuming replays the deterministic engine from the last checkpoint
    static const long long CKPT = 64;

    void enqueue(std::vector<Row>&& rows, unsigned long long end) {
        if (prog && skip == 0 && count - base >= CKPT) {
            prog->write(0, count, (long long)end, dump_state(spec, eng.st, &rows, count, end));
            base = count;
        }
        for (Row& r : rows) oq.push_back(std::move(r));
        qend = end;
    }

    bool pop(Row& out) {
        while (!oq.empty()) {
            if (skip > 0) {
                skip--;
                oq.pop_front();
                continue;
            }
            out = std::move(oq.front());
            oq.pop_front();
            count++;
            if (prog) prog->write_count(count, (long long)qend);
            return true;
        }
        return false;
    }

    Impl() : spec(build_spec(SPEC_JSON)) {
        eng.sp = &spec;
        eng.reset();
    }
};

DynamicPreprocessor::DynamicPreprocessor(std::size_t buffer) : impl_(new Impl()) {
    impl_->buffer = buffer ? buffer : 1;
}

DynamicPreprocessor::DynamicPreprocessor(std::size_t buffer, const std::string& cache_dir) : impl_(new Impl()) {
    impl_->buffer = buffer ? buffer : 1;
    impl_->use_cache = true;
    impl_->cache_dir = cache_dir;
}

DynamicPreprocessor::~DynamicPreprocessor() = default;
DynamicPreprocessor::DynamicPreprocessor(DynamicPreprocessor&&) noexcept = default;
DynamicPreprocessor& DynamicPreprocessor::operator=(DynamicPreprocessor&&) noexcept = default;

void DynamicPreprocessor::open(const std::string& path) {
    Impl& m = *impl_;
    m.prog.reset();
    m.eng.sp = &m.spec;
    m.eng.reset();
    m.count = 0;
    m.oq.clear();
    m.skip = 0;
    m.base = 0;
    long long offset = 0;
    if (m.use_cache) {
        m.prog.reset(new Progress(m.cache_dir, path, SPEC_SIGNATURE));
        long long status = 0, count = 0;
        std::string blob;
        bool has_state = false;
        if (!m.prog->read(status, count, offset, blob, has_state)) {
            status = count = offset = 0;
            has_state = false;
        }
        bool restored = false;
        long long ob = 0;
        if (status != 0) {
            count = offset = 0;
            m.prog->write(0, 0, 0, std::string());
        } else if (has_state) {
            ob = count;
            restored = load_state(m.spec, blob, m.eng.st, &m.oq, &ob, &offset);
        }
        if (restored) {
            m.skip = count > ob ? count - ob : 0;
        } else {
            m.oq.clear();
            m.eng.reset();
            m.skip = count;
            offset = 0;
        }
        m.count = count;
        m.base = count - m.skip;
    }
    m.src.open(path, m.spec.format, (unsigned long long)offset);
    m.last = (unsigned long long)offset;
    m.qend = (unsigned long long)offset;
    m.phase = 1;
}

bool DynamicPreprocessor::next(Row& out) {
    Impl& m = *impl_;
    if (m.pop(out)) return true;
    if (m.phase == 1) {
        Row rec;
        unsigned long long end = 0;
        while (m.src.next(rec, end)) {
            m.last = end;
            std::vector<Row> rows = m.eng.push(std::move(rec));
            rec = Row();
            if (!rows.empty()) {
                m.enqueue(std::move(rows), end);
                if (m.pop(out)) return true;
            }
        }
        m.phase = 2;
        std::vector<Row> rows = m.eng.finish();
        if (!rows.empty()) {
            m.enqueue(std::move(rows), m.last);
            if (m.pop(out)) return true;
        }
    }
    if (m.phase == 2) {
        if (m.prog) m.prog->write(1, m.count, 0, std::string());
        m.prog.reset();
        m.phase = 3;
    }
    return false;
}

}  // namespace @@NS@@
'''

RUNTIME_RS = r'''#![allow(dead_code, unused_imports, unused_variables, unused_mut, unused_parens)]

pub mod api {
    #[derive(Clone, Debug, PartialEq)]
    pub enum Value {
        Null,
        Bool(bool),
        Int(i64),
        Float(f64),
        Str(String),
    }

    pub type Row = std::collections::BTreeMap<String, Value>;

    /// Streams a data file, applying the inferred (possibly stateful)
    /// transformation. `buffer` bounds the number of rows held in memory;
    /// `cache_dir` enables checkpointing so that an interrupted iteration
    /// resumes exactly where it stopped (including all cross-row state).
    pub struct DynamicPreprocessor {
        inner: crate::rt::Inner,
    }

    impl DynamicPreprocessor {
        pub fn new(buffer: usize, cache_dir: Option<&str>) -> DynamicPreprocessor {
            DynamicPreprocessor {
                inner: crate::rt::Inner::new(buffer, cache_dir),
            }
        }

        /// Open a data file (same format/schema as the sample input).
        pub fn open<P: AsRef<std::path::Path>>(&mut self, path: P) -> std::io::Result<()> {
            self.inner.open(path.as_ref())
        }
    }

    impl Iterator for DynamicPreprocessor {
        type Item = Row;

        fn next(&mut self) -> Option<Row> {
            self.inner.next_row()
        }
    }
}

mod rt {
    use crate::api::{Row, Value};
    use std::collections::BTreeMap;
    use std::collections::VecDeque;
    use std::fs::{self, File, OpenOptions};
    use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom, Write};
    use std::path::{Component, Path, PathBuf};

    const SPEC_JSON: &str = @@SPEC@@;
    const SPEC_SIGNATURE: &str = "@@SIG@@";

    static NULL_V: Value = Value::Null;

    // -----------------------------------------------------------------------
    // JSON
    // -----------------------------------------------------------------------
    #[derive(Clone, Debug)]
    pub enum J {
        N,
        B(bool),
        I(i64),
        D(f64),
        S(String),
        A(Vec<J>),
        O(Vec<(String, J)>),
    }

    impl J {
        fn get(&self, k: &str) -> Option<&J> {
            if let J::O(o) = self {
                for (kk, v) in o.iter().rev() {
                    if kk == k {
                        return Some(v);
                    }
                }
            }
            None
        }

        fn arr(&self) -> &[J] {
            match self {
                J::A(a) => a.as_slice(),
                _ => &[],
            }
        }

        fn is_null(&self) -> bool {
            match self {
                J::N => true,
                _ => false,
            }
        }
    }

    struct JParser<'a> {
        s: &'a [u8],
        p: usize,
    }

    impl<'a> JParser<'a> {
        fn ws(&mut self) {
            while self.p < self.s.len() {
                let c = self.s[self.p];
                if c == b' ' || c == b'\t' || c == b'\n' || c == b'\r' {
                    self.p += 1;
                } else {
                    break;
                }
            }
        }

        fn lit(&mut self, w: &str) -> bool {
            let w = w.as_bytes();
            if self.p + w.len() <= self.s.len() && &self.s[self.p..self.p + w.len()] == w {
                self.p += w.len();
                true
            } else {
                false
            }
        }

        fn hex4(&mut self) -> Result<u32, String> {
            if self.p + 4 > self.s.len() {
                return Err("bad escape".to_string());
            }
            let mut v: u32 = 0;
            for _ in 0..4 {
                let c = self.s[self.p];
                self.p += 1;
                let d: u32 = if c >= b'0' && c <= b'9' {
                    (c - b'0') as u32
                } else if c >= b'a' && c <= b'f' {
                    (c - b'a') as u32 + 10
                } else if c >= b'A' && c <= b'F' {
                    (c - b'A') as u32 + 10
                } else {
                    return Err("bad hex".to_string());
                };
                v = (v << 4) | d;
            }
            Ok(v)
        }

        fn string(&mut self) -> Result<String, String> {
            self.p += 1;
            let mut out: Vec<u8> = Vec::new();
            loop {
                if self.p >= self.s.len() {
                    return Err("unterminated string".to_string());
                }
                let c = self.s[self.p];
                self.p += 1;
                if c == b'"' {
                    break;
                }
                if c != b'\\' {
                    out.push(c);
                    continue;
                }
                if self.p >= self.s.len() {
                    return Err("bad escape".to_string());
                }
                let e = self.s[self.p];
                self.p += 1;
                match e {
                    b'"' => out.push(b'"'),
                    b'\\' => out.push(b'\\'),
                    b'/' => out.push(b'/'),
                    b'b' => out.push(8u8),
                    b'f' => out.push(12u8),
                    b'n' => out.push(b'\n'),
                    b'r' => out.push(b'\r'),
                    b't' => out.push(b'\t'),
                    b'u' => {
                        let mut cp = self.hex4()?;
                        if cp >= 0xD800
                            && cp < 0xDC00
                            && self.p + 6 <= self.s.len()
                            && self.s[self.p] == b'\\'
                            && self.s[self.p + 1] == b'u'
                        {
                            let save = self.p;
                            self.p += 2;
                            let lo = self.hex4()?;
                            if lo >= 0xDC00 && lo < 0xE000 {
                                cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                            } else {
                                self.p = save;
                            }
                        }
                        let ch = std::char::from_u32(cp).unwrap_or('\u{FFFD}');
                        let mut b = [0u8; 4];
                        let enc: &str = ch.encode_utf8(&mut b);
                        out.extend_from_slice(enc.as_bytes());
                    }
                    _ => return Err("bad escape".to_string()),
                }
            }
            Ok(String::from_utf8_lossy(&out).into_owned())
        }

        fn val(&mut self) -> Result<J, String> {
            self.ws();
            if self.p >= self.s.len() {
                return Err("unexpected end of JSON".to_string());
            }
            let c = self.s[self.p];
            if c == b'{' {
                self.p += 1;
                let mut o: Vec<(String, J)> = Vec::new();
                self.ws();
                if self.p < self.s.len() && self.s[self.p] == b'}' {
                    self.p += 1;
                    return Ok(J::O(o));
                }
                loop {
                    self.ws();
                    if self.p >= self.s.len() || self.s[self.p] != b'"' {
                        return Err("expected key".to_string());
                    }
                    let k = self.string()?;
                    self.ws();
                    if self.p >= self.s.len() || self.s[self.p] != b':' {
                        return Err("expected ':'".to_string());
                    }
                    self.p += 1;
                    let v = self.val()?;
                    o.push((k, v));
                    self.ws();
                    if self.p < self.s.len() && self.s[self.p] == b',' {
                        self.p += 1;
                        continue;
                    }
                    if self.p < self.s.len() && self.s[self.p] == b'}' {
                        self.p += 1;
                        break;
                    }
                    return Err("bad object".to_string());
                }
                return Ok(J::O(o));
            }
            if c == b'[' {
                self.p += 1;
                let mut a: Vec<J> = Vec::new();
                self.ws();
                if self.p < self.s.len() && self.s[self.p] == b']' {
                    self.p += 1;
                    return Ok(J::A(a));
                }
                loop {
                    let v = self.val()?;
                    a.push(v);
                    self.ws();
                    if self.p < self.s.len() && self.s[self.p] == b',' {
                        self.p += 1;
                        continue;
                    }
                    if self.p < self.s.len() && self.s[self.p] == b']' {
                        self.p += 1;
                        break;
                    }
                    return Err("bad array".to_string());
                }
                return Ok(J::A(a));
            }
            if c == b'"' {
                let s = self.string()?;
                return Ok(J::S(s));
            }
            if self.lit("true") {
                return Ok(J::B(true));
            }
            if self.lit("false") {
                return Ok(J::B(false));
            }
            if self.lit("null") {
                return Ok(J::N);
            }
            if self.lit("NaN") {
                return Ok(J::D(std::f64::NAN));
            }
            if self.lit("Infinity") {
                return Ok(J::D(std::f64::INFINITY));
            }
            if self.lit("-Infinity") {
                return Ok(J::D(std::f64::NEG_INFINITY));
            }
            let st = self.p;
            let mut is_int = true;
            if self.p < self.s.len() && self.s[self.p] == b'-' {
                self.p += 1;
            }
            let mut nd = 0usize;
            while self.p < self.s.len() && self.s[self.p].is_ascii_digit() {
                self.p += 1;
                nd += 1;
            }
            if nd == 0 {
                return Err("bad JSON value".to_string());
            }
            if self.p < self.s.len() && self.s[self.p] == b'.' {
                is_int = false;
                self.p += 1;
                while self.p < self.s.len() && self.s[self.p].is_ascii_digit() {
                    self.p += 1;
                }
            }
            if self.p < self.s.len() && (self.s[self.p] == b'e' || self.s[self.p] == b'E') {
                is_int = false;
                self.p += 1;
                if self.p < self.s.len() && (self.s[self.p] == b'+' || self.s[self.p] == b'-') {
                    self.p += 1;
                }
                while self.p < self.s.len() && self.s[self.p].is_ascii_digit() {
                    self.p += 1;
                }
            }
            let text = String::from_utf8_lossy(&self.s[st..self.p]).into_owned();
            if is_int {
                if let Ok(i) = text.parse::<i64>() {
                    return Ok(J::I(i));
                }
            }
            match text.parse::<f64>() {
                Ok(d) => Ok(J::D(d)),
                Err(_) => Err("bad number".to_string()),
            }
        }
    }

    fn parse_json(s: &str) -> Result<J, String> {
        let mut p = JParser { s: s.as_bytes(), p: 0 };
        let v = p.val()?;
        p.ws();
        if p.p != p.s.len() {
            return Err("trailing data after JSON value".to_string());
        }
        Ok(v)
    }

    fn write_json_str(out: &mut String, s: &str) {
        out.push('"');
        for ch in s.chars() {
            match ch {
                '"' => out.push_str("\\\""),
                '\\' => out.push_str("\\\\"),
                '\n' => out.push_str("\\n"),
                '\r' => out.push_str("\\r"),
                '\t' => out.push_str("\\t"),
                c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
                c => out.push(c),
            }
        }
        out.push('"');
    }

    fn write_json(out: &mut String, j: &J) {
        match j {
            J::N => out.push_str("null"),
            J::B(b) => out.push_str(if *b { "true" } else { "false" }),
            J::I(i) => out.push_str(&i.to_string()),
            J::D(d) => out.push_str(&py_repr(*d)),
            J::S(s) => write_json_str(out, s),
            J::A(a) => {
                out.push('[');
                for (k, x) in a.iter().enumerate() {
                    if k > 0 {
                        out.push(',');
                    }
                    write_json(out, x);
                }
                out.push(']');
            }
            J::O(o) => {
                out.push('{');
                for (k, kv) in o.iter().enumerate() {
                    if k > 0 {
                        out.push(',');
                    }
                    write_json_str(out, &kv.0);
                    out.push(':');
                    write_json(out, &kv.1);
                }
                out.push('}');
            }
        }
    }

    // -----------------------------------------------------------------------
    // Python-compatible numerics and string helpers
    // -----------------------------------------------------------------------
    fn py_repr(x: f64) -> String {
        if x.is_nan() {
            return "nan".to_string();
        }
        if x.is_infinite() {
            return if x > 0.0 { "inf".to_string() } else { "-inf".to_string() };
        }
        let full = format!("{:e}", x);
        let neg = full.starts_with('-');
        let t: &str = if neg { &full[1..] } else { &full[..] };
        let epos = match t.find('e') {
            Some(i) => i,
            None => return t.to_string(),
        };
        let exp10: i64 = t[epos + 1..].parse::<i64>().unwrap_or(0);
        let mut digits: String = t[..epos].chars().filter(|c| *c != '.').collect();
        while digits.len() > 1 && digits.ends_with('0') {
            digits.pop();
        }
        let decpt: i64 = exp10 + 1;
        let nd = digits.len() as i64;
        let out: String = if decpt > -4 && decpt <= 16 {
            if decpt <= 0 {
                format!("0.{}{}", "0".repeat((-decpt) as usize), digits)
            } else if decpt >= nd {
                format!("{}{}.0", digits, "0".repeat((decpt - nd) as usize))
            } else {
                format!("{}.{}", &digits[..decpt as usize], &digits[decpt as usize..])
            }
        } else {
            let mut o = digits[..1].to_string();
            if digits.len() > 1 {
                o.push('.');
                o.push_str(&digits[1..]);
            }
            let e = decpt - 1;
            o.push_str(&format!("e{}{:02}", if e < 0 { '-' } else { '+' }, e.abs()));
            o
        };
        if neg {
            format!("-{}", out)
        } else {
            out
        }
    }

    fn int_str(x: f64) -> String {
        let s = format!("{:.0}", x);
        if s == "-0" {
            "0".to_string()
        } else {
            s
        }
    }

    fn fixed_str(x: f64, d: usize) -> String {
        if x.is_nan() {
            return "nan".to_string();
        }
        if x.is_infinite() {
            return if x > 0.0 { "inf".to_string() } else { "-inf".to_string() };
        }
        format!("{:.*}", d, x)
    }

    fn round_half_even(x: f64) -> f64 {
        if !x.is_finite() {
            return x;
        }
        let r = x.round();
        if (x - x.trunc()).abs() == 0.5 {
            2.0 * (x / 2.0).round()
        } else {
            r
        }
    }

    fn py_round(v: f64, d: i64) -> f64 {
        if !v.is_finite() || d > 330 {
            return v;
        }
        if d < 0 {
            let p = 10f64.powi((-d) as i32);
            return round_half_even(v / p) * p;
        }
        fixed_str(v, d as usize).parse::<f64>().unwrap_or(v)
    }

    #[derive(Clone, Copy, Debug)]
    enum Num {
        I(i64),
        F(f64),
    }

    impl Num {
        fn f(self) -> f64 {
            match self {
                Num::I(i) => i as f64,
                Num::F(d) => d,
            }
        }
    }

    fn n_add(a: Num, b: Num) -> Num {
        if let (Num::I(x), Num::I(y)) = (a, b) {
            if let Some(r) = x.checked_add(y) {
                return Num::I(r);
            }
        }
        Num::F(a.f() + b.f())
    }

    fn n_sub(a: Num, b: Num) -> Num {
        if let (Num::I(x), Num::I(y)) = (a, b) {
            if let Some(r) = x.checked_sub(y) {
                return Num::I(r);
            }
        }
        Num::F(a.f() - b.f())
    }

    fn n_mul(a: Num, b: Num) -> Num {
        if let (Num::I(x), Num::I(y)) = (a, b) {
            if let Some(r) = x.checked_mul(y) {
                return Num::I(r);
            }
        }
        Num::F(a.f() * b.f())
    }

    fn n_abs(a: Num) -> Num {
        match a {
            Num::I(x) => Num::I(x.wrapping_abs()),
            Num::F(d) => Num::F(d.abs()),
        }
    }

    fn n_lt(a: Num, b: Num) -> bool {
        match (a, b) {
            (Num::I(x), Num::I(y)) => x < y,
            _ => a.f() < b.f(),
        }
    }

    fn n_le(a: Num, b: Num) -> bool {
        match (a, b) {
            (Num::I(x), Num::I(y)) => x <= y,
            _ => a.f() <= b.f(),
        }
    }

    fn n_eq(a: Num, b: Num) -> bool {
        match (a, b) {
            (Num::I(x), Num::I(y)) => x == y,
            _ => a.f() == b.f(),
        }
    }

    fn num_value(n: Num) -> Value {
        match n {
            Num::I(i) => Value::Int(i),
            Num::F(d) => Value::Float(d),
        }
    }

    fn value_num(v: &Value) -> Num {
        match v {
            Value::Int(i) => Num::I(*i),
            Value::Float(d) => Num::F(*d),
            Value::Bool(b) => Num::I(if *b { 1 } else { 0 }),
            _ => Num::I(0),
        }
    }

    fn is_space_byte(c: u8) -> bool {
        c == b' ' || c == b'\t' || c == b'\n' || c == b'\r' || c == 0x0b || c == 0x0c || (c >= 0x1c && c <= 0x1f)
    }

    fn is_py_space(c: char) -> bool {
        let u = c as u32;
        (u < 0x80 && is_space_byte(u as u8))
            || u == 0x85
            || u == 0xA0
            || u == 0x1680
            || (u >= 0x2000 && u <= 0x200A)
            || u == 0x2028
            || u == 0x2029
            || u == 0x202F
            || u == 0x205F
            || u == 0x3000
    }

    /// Returns the trimmed numeric text if `s` matches
    /// ^\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\s*$
    fn num_str(s: &str) -> Option<&str> {
        let b = s.as_bytes();
        let mut i = 0usize;
        let mut j = b.len();
        while i < j && is_space_byte(b[i]) {
            i += 1;
        }
        while j > i && is_space_byte(b[j - 1]) {
            j -= 1;
        }
        let (start, end) = (i, j);
        if i == j {
            return None;
        }
        if b[i] == b'+' || b[i] == b'-' {
            i += 1;
        }
        let mut d1 = 0usize;
        while i < j && b[i].is_ascii_digit() {
            i += 1;
            d1 += 1;
        }
        if d1 > 0 {
            if i < j && b[i] == b'.' {
                i += 1;
                while i < j && b[i].is_ascii_digit() {
                    i += 1;
                }
            }
        } else {
            if !(i < j && b[i] == b'.') {
                return None;
            }
            i += 1;
            let mut d2 = 0usize;
            while i < j && b[i].is_ascii_digit() {
                i += 1;
                d2 += 1;
            }
            if d2 == 0 {
                return None;
            }
        }
        if i < j && (b[i] == b'e' || b[i] == b'E') {
            i += 1;
            if i < j && (b[i] == b'+' || b[i] == b'-') {
                i += 1;
            }
            let mut d3 = 0usize;
            while i < j && b[i].is_ascii_digit() {
                i += 1;
                d3 += 1;
            }
            if d3 == 0 {
                return None;
            }
        }
        if i != j {
            return None;
        }
        Some(&s[start..end])
    }

    fn to_num(v: &Value) -> Option<Num> {
        match v {
            Value::Int(i) => Some(Num::I(*i)),
            Value::Float(d) => {
                if d.is_finite() {
                    Some(Num::F(*d))
                } else {
                    None
                }
            }
            Value::Str(s) => match num_str(s) {
                Some(t) => {
                    let t2: &str = if t.starts_with('+') { &t[1..] } else { t };
                    let (neg, body) = if t2.starts_with('-') { (true, &t2[1..]) } else { (false, t2) };
                    let mut norm = String::new();
                    if neg {
                        norm.push('-');
                    }
                    if body.starts_with('.') {
                        norm.push('0');
                    }
                    let lower = body.to_ascii_lowercase();
                    match lower.find('e') {
                        Some(ep) => {
                            let mant = &lower[..ep];
                            norm.push_str(mant);
                            if mant.ends_with('.') {
                                norm.push('0');
                            }
                            norm.push_str(&lower[ep..]);
                        }
                        None => {
                            norm.push_str(&lower);
                            if lower.ends_with('.') {
                                norm.push('0');
                            }
                        }
                    }
                    match norm.parse::<f64>() {
                        Ok(d) => Some(Num::F(d)),
                        Err(_) => None,
                    }
                }
                None => None,
            },
            _ => None,
        }
    }

    fn tostr(v: &Value) -> String {
        match v {
            Value::Null => String::new(),
            Value::Bool(b) => (if *b { "true" } else { "false" }).to_string(),
            Value::Int(i) => i.to_string(),
            Value::Float(x) => {
                let x = *x;
                if x.is_finite() && x.floor() == x && x.abs() < 1e21 {
                    int_str(x)
                } else {
                    py_repr(x)
                }
            }
            Value::Str(s) => s.clone(),
        }
    }

    fn veq(a: &Value, b: &Value) -> bool {
        match (a, b) {
            (Value::Null, Value::Null) => true,
            (Value::Null, _) | (_, Value::Null) => false,
            (Value::Bool(x), Value::Bool(y)) => x == y,
            (Value::Bool(_), _) | (_, Value::Bool(_)) => false,
            (Value::Str(x), Value::Str(y)) => x == y,
            (Value::Str(_), _) | (_, Value::Str(_)) => false,
            _ => n_eq(value_num(a), value_num(b)),
        }
    }

    fn py_split(s: &str, sep: &str) -> Vec<String> {
        if sep.is_empty() {
            return vec![s.to_string()];
        }
        s.split(sep).map(|x| x.to_string()).collect()
    }

    // -----------------------------------------------------------------------
    // Spec structures
    // -----------------------------------------------------------------------
    fn truthy(j: Option<&J>) -> bool {
        match j {
            None => false,
            Some(J::N) => false,
            Some(J::B(b)) => *b,
            Some(J::I(i)) => *i != 0,
            Some(J::D(d)) => *d != 0.0,
            Some(J::S(s)) => !s.is_empty(),
            Some(J::A(a)) => !a.is_empty(),
            Some(J::O(o)) => !o.is_empty(),
        }
    }

    fn j_value(j: &J) -> Value {
        match j {
            J::N => Value::Null,
            J::B(b) => Value::Bool(*b),
            J::I(i) => Value::Int(*i),
            J::D(d) => Value::Float(*d),
            J::S(s) => Value::Str(s.clone()),
            _ => {
                let mut s = String::new();
                write_json(&mut s, j);
                Value::Str(s)
            }
        }
    }

    fn j_opt_value(j: Option<&J>) -> Value {
        match j {
            Some(x) => j_value(x),
            None => Value::Null,
        }
    }

    fn j_num(j: Option<&J>, dflt: Num) -> Num {
        match j {
            Some(J::I(i)) => Num::I(*i),
            Some(J::D(d)) => Num::F(*d),
            Some(J::B(b)) => Num::I(if *b { 1 } else { 0 }),
            _ => dflt,
        }
    }

    fn j_str(j: Option<&J>) -> String {
        match j {
            Some(J::S(s)) => s.clone(),
            _ => String::new(),
        }
    }

    fn j_int(j: Option<&J>, dflt: i64) -> i64 {
        match j {
            Some(J::I(i)) => *i,
            Some(J::D(d)) => *d as i64,
            Some(J::B(b)) => {
                if *b {
                    1
                } else {
                    0
                }
            }
            _ => dflt,
        }
    }

    #[derive(Clone, Copy, PartialEq, Debug)]
    enum Cmp {
        Lt,
        Le,
        Gt,
        Ge,
        Eq,
        Ne,
    }

    fn parse_cmp(s: &str) -> Cmp {
        match s {
            "<" => Cmp::Lt,
            "<=" => Cmp::Le,
            ">" => Cmp::Gt,
            ">=" => Cmp::Ge,
            "==" => Cmp::Eq,
            _ => Cmp::Ne,
        }
    }

    fn cmp_num(x: Num, c: Cmp, v: Num) -> bool {
        match c {
            Cmp::Lt => n_lt(x, v),
            Cmp::Le => n_le(x, v),
            Cmp::Gt => n_lt(v, x),
            Cmp::Ge => n_le(v, x),
            Cmp::Eq => n_eq(x, v),
            Cmp::Ne => !n_eq(x, v),
        }
    }

    #[derive(Clone, Copy, PartialEq, Debug)]
    enum FK {
        Const,
        And,
        Or,
        Not,
        Same,
        Edge,
        State,
        Atom,
        Gap,
        Delta,
    }

    #[derive(Clone, Debug)]
    struct Filter {
        k: FK,
        cval: bool,
        args: Vec<Filter>,
        col: String,
        rel: i64,
        neg: bool,
        miss: bool,
        num: bool,
        dir: u8,
        cmp: Cmp,
        value: Value,
        nval: Num,
        absf: bool,
    }

    fn new_filter(k: FK) -> Filter {
        Filter {
            k: k,
            cval: true,
            args: Vec::new(),
            col: String::new(),
            rel: 0,
            neg: false,
            miss: false,
            num: false,
            dir: 0,
            cmp: Cmp::Eq,
            value: Value::Null,
            nval: Num::I(0),
            absf: false,
        }
    }

    fn parse_filter(j: &J) -> Filter {
        let t = j_str(j.get("type"));
        match t.as_str() {
            "const" => {
                let mut f = new_filter(FK::Const);
                f.cval = truthy(j.get("value"));
                f
            }
            "and" | "or" => {
                let mut f = new_filter(if t == "and" { FK::And } else { FK::Or });
                if let Some(a) = j.get("args") {
                    for x in a.arr() {
                        f.args.push(parse_filter(x));
                    }
                }
                f
            }
            "not" => {
                let mut f = new_filter(FK::Not);
                f.args.push(match j.get("arg") {
                    Some(a) => parse_filter(a),
                    None => new_filter(FK::Const),
                });
                f
            }
            "same" => {
                let mut f = new_filter(FK::Same);
                f.col = j_str(j.get("col"));
                f.rel = j_int(j.get("rel"), 0);
                f.neg = truthy(j.get("neg"));
                f.miss = if j.get("miss").is_some() { truthy(j.get("miss")) } else { f.neg };
                f
            }
            "edge" => {
                let mut f = new_filter(FK::Edge);
                f.args.push(match j.get("pred") {
                    Some(a) => parse_filter(a),
                    None => new_filter(FK::Const),
                });
                let d = j_str(j.get("dir"));
                f.dir = if d == "rise" {
                    0
                } else if d == "fall" {
                    1
                } else {
                    2
                };
                f
            }
            "gap" => {
                let mut f = new_filter(FK::Gap);
                f.col = j_str(j.get("col"));
                f.cmp = parse_cmp(&j_str(j.get("cmp")));
                f.nval = j_num(j.get("value"), Num::I(0));
                f.absf = truthy(j.get("abs"));
                f
            }
            "delta" => {
                let mut f = new_filter(FK::Delta);
                f.col = j_str(j.get("col"));
                f.cmp = parse_cmp(&j_str(j.get("cmp")));
                f
            }
            "state" => {
                let mut f = new_filter(FK::State);
                f.value = j_opt_value(j.get("value"));
                f.cmp = if j_str(j.get("cmp")) == "==" { Cmp::Eq } else { Cmp::Ne };
                f
            }
            _ => {
                let mut f = new_filter(FK::Atom);
                f.col = j_str(j.get("col"));
                f.cmp = parse_cmp(&j_str(j.get("cmp")));
                f.value = j_opt_value(j.get("value"));
                f.nval = j_num(j.get("value"), Num::I(0));
                f.rel = j_int(j.get("rel"), 0);
                f.num = truthy(j.get("num"));
                f
            }
        }
    }

    fn getf<'a>(r: Option<&'a Row>, col: &str) -> &'a Value {
        match r {
            Some(m) => match m.get(col) {
                Some(v) => v,
                None => &NULL_V,
            },
            None => &NULL_V,
        }
    }

    fn eval_filter(f: &Filter, r: &Row, p: Option<&Row>, n: Option<&Row>, s: Option<&Value>) -> bool {
        match f.k {
            FK::Const => f.cval,
            FK::And => {
                for a in &f.args {
                    if !eval_filter(a, r, p, n, s) {
                        return false;
                    }
                }
                true
            }
            FK::Or => {
                for a in &f.args {
                    if eval_filter(a, r, p, n, s) {
                        return true;
                    }
                }
                false
            }
            FK::Not => !eval_filter(&f.args[0], r, p, n, s),
            FK::Same => {
                let o = if f.rel < 0 { p } else { n };
                match o {
                    None => f.miss,
                    Some(orow) => {
                        let res = veq(getf(Some(r), &f.col), getf(Some(orow), &f.col));
                        if f.neg {
                            !res
                        } else {
                            res
                        }
                    }
                }
            }
            FK::Edge => match p {
                None => false,
                Some(prow) => {
                    let a = eval_filter(&f.args[0], prow, None, None, None);
                    let b = eval_filter(&f.args[0], r, None, None, None);
                    if f.dir == 0 {
                        b && !a
                    } else if f.dir == 1 {
                        a && !b
                    } else {
                        a != b
                    }
                }
            },
            FK::Gap => match p {
                None => false,
                Some(prow) => match (to_num(getf(Some(r), &f.col)), to_num(getf(Some(prow), &f.col))) {
                    (Some(a), Some(b)) => {
                        let mut d = n_sub(a, b);
                        if f.absf {
                            d = n_abs(d);
                        }
                        cmp_num(d, f.cmp, f.nval)
                    }
                    _ => false,
                },
            },
            FK::Delta => match p {
                None => false,
                Some(prow) => match (to_num(getf(Some(r), &f.col)), to_num(getf(Some(prow), &f.col))) {
                    (Some(a), Some(b)) => cmp_num(a, f.cmp, b),
                    _ => false,
                },
            },
            FK::State => {
                let sv: &Value = match s {
                    Some(v) => v,
                    None => &NULL_V,
                };
                let e = veq(sv, &f.value);
                if f.cmp == Cmp::Eq {
                    e
                } else {
                    !e
                }
            }
            FK::Atom => {
                let src: Option<&Row> = if f.rel == 0 {
                    Some(r)
                } else if f.rel < 0 {
                    p
                } else {
                    n
                };
                let x = getf(src, &f.col);
                if f.num {
                    return match to_num(x) {
                        None => false,
                        Some(xn) => cmp_num(xn, f.cmp, f.nval),
                    };
                }
                let e = veq(x, &f.value);
                if f.cmp == Cmp::Eq {
                    e
                } else {
                    !e
                }
            }
        }
    }

    #[derive(Clone, Debug)]
    struct NumFmt {
        kind: String,
        round: Option<i64>,
        digits: i64,
    }

    fn parse_fmt(j: Option<&J>) -> NumFmt {
        let mut f = NumFmt { kind: String::new(), round: None, digits: 0 };
        if let Some(x) = j {
            f.kind = j_str(x.get("kind"));
            match x.get("round") {
                None | Some(J::N) => {}
                Some(r) => f.round = Some(j_int(Some(r), 0)),
            }
            f.digits = j_int(x.get("digits"), 0);
        }
        f
    }

    fn fmt_num(v: Num, f: &NumFmt) -> Value {
        let mut v = v;
        if let Some(d) = f.round {
            v = match v {
                Num::I(i) => {
                    if d < 0 {
                        Num::I(py_round(i as f64, d) as i64)
                    } else {
                        Num::I(i)
                    }
                }
                Num::F(x) => Num::F(py_round(x, d)),
            };
        }
        match f.kind.as_str() {
            "int" => match v {
                Num::I(i) => Value::Int(i),
                Num::F(x) => Value::Int(round_half_even(x) as i64),
            },
            "num" => Value::Float(v.f()),
            "auto" => match v {
                Num::I(i) => Value::Str(i.to_string()),
                Num::F(x) => {
                    if x.is_finite() && x.floor() == x && x.abs() < 1e21 {
                        Value::Str(int_str(x))
                    } else {
                        Value::Str(py_repr(x))
                    }
                }
            },
            "float" => Value::Str(py_repr(v.f())),
            "fixed" => Value::Str(fixed_str(v.f(), if f.digits > 0 { f.digits as usize } else { 0 })),
            _ => num_value(v),
        }
    }

    #[derive(Clone, Debug)]
    enum Step {
        Strip,
        Lower,
        Upper,
        Split(String, i64),
        Affix(String, String),
        Noop,
    }

    fn parse_steps(j: Option<&J>) -> Vec<Step> {
        let mut out: Vec<Step> = Vec::new();
        if let Some(x) = j {
            for st in x.arr() {
                let a = st.arr();
                let k = if a.is_empty() { String::new() } else { j_str(Some(&a[0])) };
                let step = match k.as_str() {
                    "strip" => Step::Strip,
                    "lower" => Step::Lower,
                    "upper" => Step::Upper,
                    "split" => Step::Split(j_str(a.get(1)), j_int(a.get(2), 0)),
                    "affix" => Step::Affix(j_str(a.get(1)), j_str(a.get(2))),
                    _ => Step::Noop,
                };
                out.push(step);
            }
        }
        out
    }

    fn apply_steps(s: String, steps: &[Step]) -> String {
        let mut s = s;
        for st in steps {
            s = match st {
                Step::Strip => s.trim_matches(is_py_space).to_string(),
                Step::Lower => s.to_lowercase(),
                Step::Upper => s.to_uppercase(),
                Step::Split(sep, idx) => {
                    let parts = py_split(&s, sep);
                    let n = parts.len() as i64;
                    let mut i = *idx;
                    if i < 0 {
                        i += n;
                    }
                    if i >= 0 && i < n {
                        parts[i as usize].clone()
                    } else {
                        String::new()
                    }
                }
                Step::Affix(p, q) => format!("{}{}{}", p, s, q),
                Step::Noop => s,
            };
        }
        s
    }

    #[derive(Clone, Debug)]
    struct Part {
        lit: Option<String>,
        col: String,
        steps: Vec<Step>,
    }

    #[derive(Clone, Debug)]
    struct Column {
        name: String,
        op: String,
        src: String,
        mode: String,
        p: String,
        q: String,
        value: Value,
        steps: Vec<Step>,
        a: Num,
        b: Num,
        fmt: NumFmt,
        parts: Vec<Part>,
        feat: usize,
    }

    #[derive(Clone, Debug)]
    struct KeyItem {
        is_feat: bool,
        feat: usize,
        col: String,
    }

    fn parse_part(j: Option<&J>) -> Vec<KeyItem> {
        let mut v: Vec<KeyItem> = Vec::new();
        if let Some(a) = j {
            for ki in a.arr() {
                if ki.get("feat").is_some() {
                    let fi = j_int(ki.get("feat"), 0);
                    v.push(KeyItem { is_feat: true, feat: if fi > 0 { fi as usize } else { 0 }, col: String::new() });
                } else {
                    v.push(KeyItem { is_feat: false, feat: 0, col: j_str(ki.get("col")) });
                }
            }
        }
        v
    }

    #[derive(Clone, Debug)]
    struct Feature {
        kind: String,
        agg: String,
        src: String,
        pre: bool,
        look: bool,
        part: Vec<KeyItem>,
        l: i64,
        r: i64,
        pre_n: i64,
        desc: bool,
        first: Value,
        w: i64,
        partial: bool,
        pred: Option<Filter>,
        cond: Option<Filter>,
        init: Value,
        step: Num,
        rules: Vec<(Filter, Value)>,
    }

    #[derive(Clone, Debug)]
    pub struct Spec {
        format: String,
        textual: bool,
        filter: Option<Filter>,
        feats: Vec<Feature>,
        pre: Vec<usize>,
        post: Vec<usize>,
        look: Vec<usize>,
        cols: Vec<Column>,
    }

    fn opt_filter(j: Option<&J>) -> Option<Filter> {
        match j {
            None | Some(J::N) => None,
            Some(x) => Some(parse_filter(x)),
        }
    }

    fn build_spec(text: &str) -> Spec {
        let j = parse_json(text).expect("embedded spec is valid JSON");
        let format = j_str(j.get("format"));
        let textual = format == "csv" || format == "tsv";
        let mut sp = Spec {
            format: format,
            textual: textual,
            filter: opt_filter(j.get("filter")),
            feats: Vec::new(),
            pre: Vec::new(),
            post: Vec::new(),
            look: Vec::new(),
            cols: Vec::new(),
        };
        if let Some(fe) = j.get("features") {
            for x in fe.arr() {
                let w = x.get("W");
                let mut rules: Vec<(Filter, Value)> = Vec::new();
                if let Some(ru) = x.get("rules") {
                    for r in ru.arr() {
                        let ra = r.arr();
                        if ra.len() >= 2 {
                            rules.push((parse_filter(&ra[0]), j_value(&ra[1])));
                        }
                    }
                }
                let f = Feature {
                    kind: j_str(x.get("kind")),
                    agg: j_str(x.get("agg")),
                    src: j_str(x.get("src")),
                    pre: j_str(x.get("stage")) == "pre",
                    look: j_str(x.get("stage")) == "look",
                    part: parse_part(x.get("part")),
                    l: j_int(x.get("L"), 0),
                    r: j_int(x.get("R"), 0),
                    pre_n: if x.get("pre").is_some() { j_int(x.get("pre"), -1) } else { -1 },
                    desc: truthy(x.get("desc")),
                    first: match x.get("first") {
                        Some(v) => j_value(v),
                        None => Value::Int(0),
                    },
                    w: if truthy(w) { j_int(w, 1) } else { 1 },
                    partial: match x.get("partial") {
                        Some(p) => truthy(Some(p)),
                        None => true,
                    },
                    pred: opt_filter(x.get("pred")),
                    cond: opt_filter(x.get("cond")),
                    init: j_opt_value(x.get("init")),
                    step: j_num(x.get("step"), Num::I(1)),
                    rules: rules,
                };
                sp.feats.push(f);
            }
        }
        for k in 0..sp.feats.len() {
            if sp.feats[k].pre {
                sp.pre.push(k);
            } else if sp.feats[k].look {
                sp.look.push(k);
            } else {
                sp.post.push(k);
            }
        }
        if let Some(cs) = j.get("columns") {
            for x in cs.arr() {
                let mut parts: Vec<Part> = Vec::new();
                if let Some(ps) = x.get("parts") {
                    for pj in ps.arr() {
                        if pj.get("lit").is_some() {
                            parts.push(Part { lit: Some(j_str(pj.get("lit"))), col: String::new(), steps: Vec::new() });
                        } else {
                            parts.push(Part { lit: None, col: j_str(pj.get("col")), steps: parse_steps(pj.get("steps")) });
                        }
                    }
                }
                let feat = j_int(x.get("feat"), 0);
                let c = Column {
                    name: j_str(x.get("name")),
                    op: j_str(x.get("op")),
                    src: j_str(x.get("src")),
                    mode: j_str(x.get("mode")),
                    p: j_str(x.get("p")),
                    q: j_str(x.get("q")),
                    value: j_opt_value(x.get("value")),
                    steps: parse_steps(x.get("steps")),
                    a: j_num(x.get("a"), Num::I(1)),
                    b: j_num(x.get("b"), Num::I(0)),
                    fmt: parse_fmt(x.get("format")),
                    parts: parts,
                    feat: if feat > 0 { feat as usize } else { 0 },
                };
                sp.cols.push(c);
            }
        }
        sp
    }

    fn missing(sp: &Spec) -> Value {
        if sp.textual {
            Value::Str(String::new())
        } else {
            Value::Null
        }
    }

    fn eval_column(sp: &Spec, c: &Column, r: &Row, fv: &[Value]) -> Value {
        match c.op.as_str() {
            "copy" => getf(Some(r), &c.src).clone(),
            "const" => c.value.clone(),
            "str" => {
                let v = getf(Some(r), &c.src);
                match v {
                    Value::Null => Value::Null,
                    _ => Value::Str(apply_steps(tostr(v), &c.steps)),
                }
            }
            "linear" => match to_num(getf(Some(r), &c.src)) {
                None => missing(sp),
                Some(x) => fmt_num(n_add(n_mul(c.a, x), c.b), &c.fmt),
            },
            "concat" => {
                let mut out = String::new();
                for p in &c.parts {
                    match &p.lit {
                        Some(l) => out.push_str(l),
                        None => out.push_str(&apply_steps(tostr(getf(Some(r), &p.col)), &p.steps)),
                    }
                }
                Value::Str(out)
            }
            "feat" => {
                let fvk: &Value = match fv.get(c.feat) {
                    Some(v) => v,
                    None => &NULL_V,
                };
                match c.mode.as_str() {
                    "linear" => match to_num(fvk) {
                        None => missing(sp),
                        Some(x) => fmt_num(n_add(n_mul(c.a, x), c.b), &c.fmt),
                    },
                    "affix" => Value::Str(format!("{}{}{}", c.p, tostr(fvk), c.q)),
                    _ => fvk.clone(),
                }
            }
            _ => Value::Null,
        }
    }

    fn nsum(q: &VecDeque<Option<Num>>) -> (Num, usize) {
        let mut s = Num::I(0);
        let mut c = Num::I(0);
        let mut cnt = 0usize;
        for ox in q.iter() {
            if let Some(x) = *ox {
                cnt += 1;
                let t = n_add(s, x);
                if n_le(n_abs(x), n_abs(s)) {
                    c = n_add(c, n_add(n_sub(s, t), x));
                } else {
                    c = n_add(c, n_add(n_sub(x, t), s));
                }
                s = t;
            }
        }
        (n_add(s, c), cnt)
    }

    // -----------------------------------------------------------------------
    // Engine
    // -----------------------------------------------------------------------
    #[derive(Clone, Debug)]
    struct LItem {
        seq: i64,
        v: Value,
    }

    #[derive(Clone, Debug)]
    struct FState {
        s: Num,
        c: i64,
        q: VecDeque<Option<Num>>,
        v: Value,
        // look-stage (partitioned) state
        sg: BTreeMap<String, (Value, Row)>,
        pc: BTreeMap<String, (Num, i64)>,
        cw: BTreeMap<String, (VecDeque<LItem>, i64)>,
        gg: BTreeMap<String, Vec<LItem>>,
        gc: BTreeMap<String, String>,
    }

    fn new_fstate(v: Value) -> FState {
        FState {
            s: Num::I(0),
            c: 0,
            q: VecDeque::new(),
            v: v,
            sg: BTreeMap::new(),
            pc: BTreeMap::new(),
            cw: BTreeMap::new(),
            gg: BTreeMap::new(),
            gc: BTreeMap::new(),
        }
    }

    #[derive(Clone, Debug)]
    struct HEnt {
        rec: Row,
        fv: Vec<Value>,
        need: i64,
    }

    fn is_numv(v: &Value) -> bool {
        match v {
            Value::Int(_) | Value::Float(_) => true,
            _ => false,
        }
    }

    fn val_less(a: &Value, b: &Value) -> bool {
        if is_numv(a) {
            return n_lt(value_num(a), value_num(b));
        }
        match (a, b) {
            (Value::Str(x), Value::Str(y)) => x < y,
            _ => false,
        }
    }

    fn val_ord(a: &Value, b: &Value) -> std::cmp::Ordering {
        if val_less(a, b) {
            std::cmp::Ordering::Less
        } else if val_less(b, a) {
            std::cmp::Ordering::Greater
        } else {
            std::cmp::Ordering::Equal
        }
    }

    fn wagg(agg: &str, vals: &[Value], i: usize, desc: bool) -> Value {
        if agg == "rn" {
            return Value::Int(i as i64 + 1);
        }
        if agg == "rn_end" {
            return Value::Int((vals.len() - i) as i64);
        }
        if agg == "rank" || agg == "dense_rank" {
            let c = &vals[i];
            let cn = is_numv(c);
            let cs = match c {
                Value::Str(_) => true,
                _ => false,
            };
            if !cn && !cs {
                return Value::Null;
            }
            let mut better: Vec<Value> = Vec::new();
            for v in vals.iter() {
                let vn = is_numv(v);
                let vs = match v {
                    Value::Str(_) => true,
                    _ => false,
                };
                if (cn && !vn) || (cs && !vs) {
                    continue;
                }
                let b = if desc { val_less(c, v) } else { val_less(v, c) };
                if b {
                    better.push(v.clone());
                }
            }
            if agg == "rank" {
                return Value::Int(better.len() as i64 + 1);
            }
            better.sort_by(|x, y| val_ord(x, y));
            let mut d: i64 = 0;
            for k in 0..better.len() {
                if k == 0 || val_less(&better[k - 1], &better[k]) {
                    d += 1;
                }
            }
            return Value::Int(d + 1);
        }
        let mut nums: VecDeque<Option<Num>> = VecDeque::new();
        for v in vals.iter() {
            if is_numv(v) {
                nums.push_back(Some(value_num(v)));
            }
        }
        if agg == "count" {
            return Value::Int(nums.len() as i64);
        }
        if nums.is_empty() {
            return Value::Null;
        }
        if agg == "sum" || agg == "mean" {
            let (s, cnt) = nsum(&nums);
            if agg == "sum" {
                return num_value(s);
            }
            return Value::Float(s.f() / (cnt as f64));
        }
        let mut ns: Vec<Num> = Vec::new();
        for x in nums.iter() {
            if let Some(n) = *x {
                ns.push(n);
            }
        }
        if agg == "min" {
            let mut m = ns[0];
            for &x in ns.iter() {
                if n_lt(x, m) {
                    m = x;
                }
            }
            return num_value(m);
        }
        if agg == "max" {
            let mut m = ns[0];
            for &x in ns.iter() {
                if n_lt(m, x) {
                    m = x;
                }
            }
            return num_value(m);
        }
        if agg == "median" {
            ns.sort_by(|x, y| {
                if n_lt(*x, *y) {
                    std::cmp::Ordering::Less
                } else if n_lt(*y, *x) {
                    std::cmp::Ordering::Greater
                } else {
                    std::cmp::Ordering::Equal
                }
            });
            return num_value(ns[(ns.len() - 1) / 2]);
        }
        Value::Null
    }

    fn look_key(f: &Feature, rec: &Row, fv: &[Value], n: i64) -> String {
        let m = if n < 0 { f.part.len() } else { std::cmp::min(n as usize, f.part.len()) };
        let mut o = String::from("[");
        for k in 0..m {
            if k > 0 {
                o.push(',');
            }
            let it = &f.part[k];
            if it.is_feat {
                let v: &Value = if it.feat < fv.len() { &fv[it.feat] } else { &NULL_V };
                write_value(&mut o, v);
            } else {
                write_value(&mut o, getf(Some(rec), &it.col));
            }
        }
        o.push(']');
        o
    }

    fn look_value(f: &Feature, rec: &Row) -> Value {
        if f.src.is_empty() {
            return Value::Null;
        }
        let x = getf(Some(rec), &f.src);
        if let Some(n) = to_num(x) {
            return num_value(n);
        }
        if let Value::Str(st) = x {
            if !st.is_empty() {
                return x.clone();
            }
        }
        Value::Null
    }

    #[derive(Clone, Debug)]
    struct Pend {
        rec: Row,
        fv: Vec<Value>,
    }

    #[derive(Clone, Debug)]
    pub struct EState {
        a: Option<Row>,
        pend: Option<Pend>,
        lk: Option<Row>,
        fs: Vec<FState>,
        n: i64,
        h0: i64,
        h: VecDeque<HEnt>,
    }

    fn fresh_state(sp: &Spec) -> EState {
        let mut fs: Vec<FState> = Vec::new();
        for f in &sp.feats {
            let v = if f.kind == "cum" || f.kind == "win" { Value::Null } else { f.init.clone() };
            fs.push(new_fstate(v));
        }
        EState { a: None, pend: None, lk: None, fs: fs, n: 0, h0: 0, h: VecDeque::new() }
    }

    fn feat_step(f: &Feature, st: &mut FState, r: &Row, p: Option<&Row>) -> Value {
        if f.kind == "cum" {
            if f.agg == "count" {
                let hit = match &f.pred {
                    None => true,
                    Some(pr) => eval_filter(pr, r, p, None, None),
                };
                if hit {
                    st.c += 1;
                }
                return Value::Int(st.c);
            }
            if let Some(x) = to_num(getf(Some(r), &f.src)) {
                st.s = n_add(st.s, x);
                st.c += 1;
            }
            if f.agg == "sum" {
                return num_value(st.s);
            }
            if st.c != 0 {
                return Value::Float(st.s.f() / (st.c as f64));
            }
            return Value::Null;
        }
        if f.kind == "win" {
            let v: Option<Num> = if f.agg == "count" {
                let hit = match &f.pred {
                    None => true,
                    Some(pr) => eval_filter(pr, r, p, None, None),
                };
                Some(Num::I(if hit { 1 } else { 0 }))
            } else {
                to_num(getf(Some(r), &f.src))
            };
            st.q.push_back(v);
            while (st.q.len() as i64) > f.w {
                st.q.pop_front();
            }
            if !f.partial && (st.q.len() as i64) < f.w {
                return Value::Null;
            }
            let (s, cnt) = nsum(&st.q);
            if f.agg == "mean" {
                if cnt > 0 {
                    return Value::Float(s.f() / (cnt as f64));
                }
                return Value::Null;
            }
            return num_value(s);
        }
        if f.kind == "seg" {
            let hit = match &f.cond {
                None => false,
                Some(cd) => eval_filter(cd, r, p, None, Some(&st.v)),
            };
            if hit {
                st.v = num_value(n_add(value_num(&st.v), f.step));
            }
            return st.v.clone();
        }
        if f.kind == "mode" {
            let cur = st.v.clone();
            for rl in &f.rules {
                if eval_filter(&rl.0, r, p, None, Some(&cur)) {
                    st.v = rl.1.clone();
                    break;
                }
            }
            return st.v.clone();
        }
        Value::Null
    }

    fn make_row(sp: &Spec, rec: &Row, fv: &[Value]) -> Row {
        let mut out = Row::new();
        for c in &sp.cols {
            out.insert(c.name.clone(), eval_column(sp, c, rec, fv));
        }
        out
    }

    fn final_row(sp: &Spec, st: &mut EState, pend: &Pend, nxt: Option<&Row>, outs: &mut Vec<Row>) {
        if let Some(flt) = &sp.filter {
            if !eval_filter(flt, &pend.rec, st.a.as_ref(), nxt, None) {
                return;
            }
        }
        let mut fv: Vec<Value> = pend.fv.clone();
        if !sp.post.is_empty() {
            for &k in &sp.post {
                let v = {
                    let lk: Option<&Row> = st.lk.as_ref();
                    let fs: &mut FState = &mut st.fs[k];
                    feat_step(&sp.feats[k], fs, &pend.rec, lk)
                };
                fv[k] = v;
            }
            st.lk = Some(pend.rec.clone());
        }
        if !sp.look.is_empty() {
            look_push(sp, st, pend.rec.clone(), fv, outs);
            return;
        }
        outs.push(make_row(sp, &pend.rec, &fv));
    }

    fn push(sp: &Spec, st: &mut EState, rec: Row) -> Vec<Row> {
        let mut fv: Vec<Value> = vec![Value::Null; sp.feats.len()];
        {
            let prev: Option<&Row> = match &st.pend {
                Some(p) => Some(&p.rec),
                None => None,
            };
            for &k in &sp.pre {
                let fs: &mut FState = &mut st.fs[k];
                fv[k] = feat_step(&sp.feats[k], fs, &rec, prev);
            }
        }
        let old: Option<Pend> = st.pend.take();
        let mut outs: Vec<Row> = Vec::new();
        if let Some(o) = &old {
            final_row(sp, st, o, Some(&rec), &mut outs);
        }
        st.a = match old {
            Some(o) => Some(o.rec),
            None => None,
        };
        st.pend = Some(Pend { rec: rec, fv: fv });
        outs
    }

    fn finish(sp: &Spec, st: &mut EState) -> Vec<Row> {
        let mut outs: Vec<Row> = Vec::new();
        if let Some(old) = st.pend.take() {
            final_row(sp, st, &old, None, &mut outs);
            st.a = Some(old.rec);
        }
        if !sp.look.is_empty() && !st.h.is_empty() {
            look_finish(sp, st);
            drain(sp, st, &mut outs);
        }
        outs
    }

    fn resolve(h: &mut VecDeque<HEnt>, h0: i64, seq: i64, k: usize, v: Value) {
        let e = &mut h[(seq - h0) as usize];
        e.fv[k] = v;
        e.need -= 1;
    }

    fn cwin_eval(f: &Feature, q: &VecDeque<LItem>, j: i64) -> Value {
        let lo = std::cmp::max(0, j - f.l);
        let hi = std::cmp::min(q.len() as i64, j + f.r + 1);
        if !f.partial && hi - lo < f.l + f.r + 1 {
            return Value::Null;
        }
        let mut w: Vec<Value> = Vec::new();
        let mut x = lo;
        while x < hi {
            w.push(q[x as usize].v.clone());
            x += 1;
        }
        wagg(&f.agg, &w, (j - lo) as usize, f.desc)
    }

    fn grp_close(f: &Feature, k: usize, ls: &mut FState, h: &mut VecDeque<HEnt>, h0: i64, key: &str) {
        let lst: Vec<LItem> = match ls.gg.remove(key) {
            Some(l) => l,
            None => return,
        };
        let vals: Vec<Value> = lst.iter().map(|x| x.v.clone()).collect();
        for (i, it) in lst.iter().enumerate() {
            resolve(h, h0, it.seq, k, wagg(&f.agg, &vals, i, f.desc));
        }
    }

    fn look_push(sp: &Spec, st: &mut EState, rec: Row, fv0: Vec<Value>, outs: &mut Vec<Row>) {
        let seq = st.n;
        st.n += 1;
        let h0 = st.h0;
        st.h.push_back(HEnt { rec: rec, fv: fv0, need: 0 });
        let idx = st.h.len() - 1;
        for &k in &sp.look {
            let f = &sp.feats[k];
            let key: String = look_key(f, &st.h[idx].rec, &st.h[idx].fv, -1);
            if f.kind == "pseg" || f.kind == "pctr" {
                let v: Value = {
                    let cur: &HEnt = &st.h[idx];
                    let prev: Option<&(Value, Row)> = st.fs[k].sg.get(&key);
                    let (pr, ps): (Option<&Row>, Option<&Value>) = match prev {
                        Some(t) => (Some(&t.1), Some(&t.0)),
                        None => (None, None),
                    };
                    if f.kind == "pseg" {
                        match (pr, ps) {
                            (Some(prow), Some(pv)) => {
                                let hit = match &f.cond {
                                    None => false,
                                    Some(cd) => eval_filter(cd, &cur.rec, Some(prow), None, Some(pv)),
                                };
                                if hit {
                                    num_value(n_add(value_num(pv), f.step))
                                } else {
                                    pv.clone()
                                }
                            }
                            _ => f.init.clone(),
                        }
                    } else {
                        let hit = match &f.cond {
                            None => false,
                            Some(cd) => eval_filter(cd, &cur.rec, pr, None, ps),
                        };
                        if hit {
                            f.init.clone()
                        } else {
                            match ps {
                                None => f.first.clone(),
                                Some(pv) => num_value(n_add(value_num(pv), f.step)),
                            }
                        }
                    }
                };
                let recc: Row = st.h[idx].rec.clone();
                st.fs[k].sg.insert(key, (v.clone(), recc));
                st.h[idx].fv[k] = v;
            } else if f.kind == "pcum" {
                let x: Option<Num> = to_num(getf(Some(&st.h[idx].rec), &f.src));
                let v: Value = {
                    let e = st.fs[k].pc.entry(key).or_insert((Num::I(0), 0));
                    if f.agg == "count" {
                        e.1 += 1;
                        Value::Int(e.1)
                    } else {
                        if let Some(xv) = x {
                            e.0 = n_add(e.0, xv);
                            e.1 += 1;
                        }
                        if f.agg == "sum" {
                            num_value(e.0)
                        } else if e.1 != 0 {
                            Value::Float(e.0.f() / (e.1 as f64))
                        } else {
                            Value::Null
                        }
                    }
                };
                st.h[idx].fv[k] = v;
            } else if f.kind == "cwin" {
                let lv: Value = look_value(f, &st.h[idx].rec);
                st.h[idx].need += 1;
                let fsr = &mut st.fs;
                let hr = &mut st.h;
                let e = fsr[k].cw.entry(key).or_insert((VecDeque::new(), 0));
                e.0.push_back(LItem { seq: seq, v: lv });
                e.1 += 1;
                if e.1 > f.r {
                    let j = e.0.len() as i64 - e.1;
                    e.1 -= 1;
                    let val = cwin_eval(f, &e.0, j);
                    let s2 = e.0[j as usize].seq;
                    resolve(hr, h0, s2, k, val);
                }
                let mut drop = e.0.len() as i64 - e.1 - f.l;
                while drop > 0 {
                    e.0.pop_front();
                    drop -= 1;
                }
            } else if f.kind == "grp" {
                let lv: Value = look_value(f, &st.h[idx].rec);
                let pk: Option<String> = if f.pre_n >= 0 {
                    Some(look_key(f, &st.h[idx].rec, &st.h[idx].fv, f.pre_n))
                } else {
                    None
                };
                let fsr = &mut st.fs;
                let hr = &mut st.h;
                let ls: &mut FState = &mut fsr[k];
                if let Some(pks) = pk {
                    let old: Option<String> = ls.gc.get(&pks).cloned();
                    if let Some(o) = old {
                        if o != key && ls.gg.contains_key(&o) {
                            grp_close(f, k, ls, hr, h0, &o);
                        }
                    }
                    ls.gc.insert(pks, key.clone());
                }
                ls.gg.entry(key).or_insert_with(Vec::new).push(LItem { seq: seq, v: lv });
                hr[idx].need += 1;
            }
        }
        drain(sp, st, outs);
    }

    fn look_finish(sp: &Spec, st: &mut EState) {
        let h0 = st.h0;
        for &k in &sp.look {
            let f = &sp.feats[k];
            let fsr = &mut st.fs;
            let hr = &mut st.h;
            let ls: &mut FState = &mut fsr[k];
            if f.kind == "cwin" {
                for (_, e) in ls.cw.iter_mut() {
                    while e.1 > 0 {
                        let j = e.0.len() as i64 - e.1;
                        e.1 -= 1;
                        let val = cwin_eval(f, &e.0, j);
                        let s2 = e.0[j as usize].seq;
                        resolve(hr, h0, s2, k, val);
                    }
                }
            } else if f.kind == "grp" {
                let keys: Vec<String> = ls.gg.keys().cloned().collect();
                for key in keys.iter() {
                    grp_close(f, k, ls, hr, h0, key);
                }
                ls.gc.clear();
            }
        }
    }

    fn drain(sp: &Spec, st: &mut EState, outs: &mut Vec<Row>) {
        loop {
            let ready = match st.h.front() {
                Some(e) => e.need == 0,
                None => false,
            };
            if !ready {
                break;
            }
            if let Some(e) = st.h.pop_front() {
                outs.push(make_row(sp, &e.rec, &e.fv));
            }
            st.h0 += 1;
        }
    }

    // ---- state (de)serialisation ----
    fn write_value(out: &mut String, v: &Value) {
        match v {
            Value::Null => out.push_str("null"),
            Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
            Value::Int(i) => out.push_str(&i.to_string()),
            Value::Float(d) => {
                if d.is_nan() {
                    out.push_str("NaN");
                } else if d.is_infinite() {
                    out.push_str(if *d > 0.0 { "Infinity" } else { "-Infinity" });
                } else {
                    out.push_str(&py_repr(*d));
                }
            }
            Value::Str(s) => write_json_str(out, s),
        }
    }

    fn write_row(out: &mut String, r: Option<&Row>) {
        match r {
            None => out.push_str("null"),
            Some(m) => {
                out.push('{');
                let mut first = true;
                for (k, v) in m.iter() {
                    if !first {
                        out.push(',');
                    }
                    first = false;
                    write_json_str(out, k);
                    out.push(':');
                    write_value(out, v);
                }
                out.push('}');
            }
        }
    }

    fn obj_key(o: &mut String, first: &mut bool, k: &str) {
        if !*first {
            o.push(',');
        }
        *first = false;
        write_json_str(o, k);
        o.push(':');
    }

    fn write_items<'a, I: Iterator<Item = &'a LItem>>(o: &mut String, it: I) {
        o.push('[');
        let mut first = true;
        for x in it {
            if !first {
                o.push(',');
            }
            first = false;
            o.push('[');
            o.push_str(&x.seq.to_string());
            o.push(',');
            write_value(o, &x.v);
            o.push(']');
        }
        o.push(']');
    }

    fn dump_look(o: &mut String, f: &Feature, fs: &FState) {
        let mut first = true;
        if f.kind == "grp" {
            o.push_str("{\"g\":{");
            for (k, v) in fs.gg.iter() {
                obj_key(o, &mut first, k);
                write_items(o, v.iter());
            }
            o.push_str("},\"c\":{");
            first = true;
            for (k, v) in fs.gc.iter() {
                obj_key(o, &mut first, k);
                write_json_str(o, v);
            }
            o.push_str("}}");
            return;
        }
        o.push('{');
        if f.kind == "pseg" || f.kind == "pctr" {
            for (k, v) in fs.sg.iter() {
                obj_key(o, &mut first, k);
                o.push('[');
                write_value(o, &v.0);
                o.push(',');
                write_row(o, Some(&v.1));
                o.push(']');
            }
        } else if f.kind == "pcum" {
            for (k, v) in fs.pc.iter() {
                obj_key(o, &mut first, k);
                o.push('[');
                write_value(o, &num_value(v.0));
                o.push(',');
                o.push_str(&v.1.to_string());
                o.push(']');
            }
        } else if f.kind == "cwin" {
            for (k, v) in fs.cw.iter() {
                obj_key(o, &mut first, k);
                o.push('[');
                write_items(o, v.0.iter());
                o.push(',');
                o.push_str(&v.1.to_string());
                o.push(']');
            }
        }
        o.push('}');
    }

    fn load_items(j: &J) -> Option<VecDeque<LItem>> {
        let mut q: VecDeque<LItem> = VecDeque::new();
        for x in j.arr() {
            let a = x.arr();
            if a.len() != 2 {
                return None;
            }
            q.push_back(LItem { seq: j_int(Some(&a[0]), 0), v: j_value(&a[1]) });
        }
        Some(q)
    }

    fn load_look(x: &J, f: &Feature, fs: &mut FState) -> Option<()> {
        let o = match x {
            J::O(o) => o,
            _ => return None,
        };
        if f.kind == "grp" {
            if let Some(J::O(g)) = x.get("g") {
                for kv in g.iter() {
                    let q = load_items(&kv.1)?;
                    fs.gg.insert(kv.0.clone(), q.into_iter().collect());
                }
            }
            if let Some(J::O(c)) = x.get("c") {
                for kv in c.iter() {
                    fs.gc.insert(kv.0.clone(), j_str(Some(&kv.1)));
                }
            }
            return Some(());
        }
        for kv in o.iter() {
            let a = kv.1.arr();
            if a.len() != 2 {
                return None;
            }
            if f.kind == "pseg" || f.kind == "pctr" {
                let r = j_row(&a[1]).ok()?;
                fs.sg.insert(kv.0.clone(), (j_value(&a[0]), r));
            } else if f.kind == "pcum" {
                fs.pc.insert(kv.0.clone(), (j_num(Some(&a[0]), Num::I(0)), j_int(Some(&a[1]), 0)));
            } else if f.kind == "cwin" {
                let q = load_items(&a[0])?;
                fs.cw.insert(kv.0.clone(), (q, j_int(Some(&a[1]), 0)));
            }
        }
        Some(())
    }

    fn load_oq(text: &str) -> Option<(VecDeque<Row>, i64, i64)> {
        let j = parse_json(text).ok()?;
        let mut q: VecDeque<Row> = VecDeque::new();
        match j.get("oq") {
            Some(J::A(a)) => {
                for r in a.iter() {
                    q.push_back(j_row(r).ok()?);
                }
                Some((q, j_int(j.get("ob"), 0), j_int(j.get("off"), 0)))
            }
            _ => None,
        }
    }

    fn dump_state(sp: &Spec, st: &EState, oq: Option<(&[Row], i64, u64)>) -> String {
        let mut o = String::from("{\"a\":");
        write_row(&mut o, st.a.as_ref());
        o.push_str(",\"p\":");
        match &st.pend {
            Some(p) => {
                o.push('[');
                write_row(&mut o, Some(&p.rec));
                o.push_str(",[");
                for (k, v) in p.fv.iter().enumerate() {
                    if k > 0 {
                        o.push(',');
                    }
                    write_value(&mut o, v);
                }
                o.push_str("]]");
            }
            None => o.push_str("null"),
        }
        o.push_str(",\"l\":");
        write_row(&mut o, st.lk.as_ref());
        o.push_str(",\"f\":[");
        for (k, f) in st.fs.iter().enumerate() {
            if k > 0 {
                o.push(',');
            }
            let kind = sp.feats[k].kind.as_str();
            if kind == "cum" {
                o.push('[');
                write_value(&mut o, &num_value(f.s));
                o.push(',');
                o.push_str(&f.c.to_string());
                o.push(']');
            } else if kind == "win" {
                o.push('[');
                for (i, x) in f.q.iter().enumerate() {
                    if i > 0 {
                        o.push(',');
                    }
                    match x {
                        Some(n) => write_value(&mut o, &num_value(*n)),
                        None => o.push_str("null"),
                    }
                }
                o.push(']');
            } else if sp.feats[k].look {
                dump_look(&mut o, &sp.feats[k], f);
            } else {
                write_value(&mut o, &f.v);
            }
        }
        o.push_str("],\"n\":");
        o.push_str(&st.n.to_string());
        o.push_str(",\"h0\":");
        o.push_str(&st.h0.to_string());
        o.push_str(",\"H\":[");
        for (i, e) in st.h.iter().enumerate() {
            if i > 0 {
                o.push(',');
            }
            o.push('[');
            write_row(&mut o, Some(&e.rec));
            o.push_str(",[");
            for (x, v) in e.fv.iter().enumerate() {
                if x > 0 {
                    o.push(',');
                }
                write_value(&mut o, v);
            }
            o.push_str("],");
            o.push_str(&e.need.to_string());
            o.push(']');
        }
        o.push(']');
        if let Some((rows, ob, off)) = oq {
            o.push_str(",\"off\":");
            o.push_str(&off.to_string());
            o.push_str(",\"ob\":");
            o.push_str(&ob.to_string());
            o.push_str(",\"oq\":[");
            for (i, r) in rows.iter().enumerate() {
                if i > 0 {
                    o.push(',');
                }
                write_row(&mut o, Some(r));
            }
            o.push(']');
        }
        o.push('}');
        o
    }

    fn j_row(j: &J) -> Result<Row, String> {
        match j {
            J::O(o) => {
                let mut r = Row::new();
                for kv in o.iter() {
                    r.insert(kv.0.clone(), j_value(&kv.1));
                }
                Ok(r)
            }
            _ => Err("expected a JSON object".to_string()),
        }
    }

    fn j_opt_row(j: Option<&J>) -> Result<Option<Row>, String> {
        match j {
            None | Some(J::N) => Ok(None),
            Some(x) => Ok(Some(j_row(x)?)),
        }
    }

    fn load_state(sp: &Spec, text: &str) -> Option<EState> {
        let j = parse_json(text).ok()?;
        let a = j_opt_row(j.get("a")).ok()?;
        let lk = j_opt_row(j.get("l")).ok()?;
        let mut pend: Option<Pend> = None;
        if let Some(J::A(pa)) = j.get("p") {
            if pa.len() != 2 {
                return None;
            }
            let rec = j_row(&pa[0]).ok()?;
            let fv: Vec<Value> = pa[1].arr().iter().map(j_value).collect();
            if fv.len() != sp.feats.len() {
                return None;
            }
            pend = Some(Pend { rec: rec, fv: fv });
        }
        let fa = match j.get("f") {
            Some(J::A(x)) => x,
            _ => return None,
        };
        if fa.len() != sp.feats.len() {
            return None;
        }
        let mut fs: Vec<FState> = Vec::new();
        for (k, x) in fa.iter().enumerate() {
            let mut f = new_fstate(Value::Null);
            let kind = sp.feats[k].kind.as_str();
            if kind == "cum" {
                let xa = x.arr();
                if xa.len() != 2 {
                    return None;
                }
                f.s = j_num(Some(&xa[0]), Num::I(0));
                f.c = j_int(Some(&xa[1]), 0);
            } else if kind == "win" {
                for e in x.arr() {
                    if e.is_null() {
                        f.q.push_back(None);
                    } else {
                        f.q.push_back(Some(j_num(Some(e), Num::I(0))));
                    }
                }
            } else if sp.feats[k].look {
                load_look(x, &sp.feats[k], &mut f)?;
            } else {
                f.v = j_value(x);
            }
            fs.push(f);
        }
        let mut h: VecDeque<HEnt> = VecDeque::new();
        for e in j.get("H").map(|x| x.arr()).unwrap_or(&[]) {
            let ea = e.arr();
            if ea.len() != 3 {
                return None;
            }
            let rec = j_row(&ea[0]).ok()?;
            let fv: Vec<Value> = ea[1].arr().iter().map(j_value).collect();
            if fv.len() != sp.feats.len() {
                return None;
            }
            h.push_back(HEnt { rec: rec, fv: fv, need: j_int(Some(&ea[2]), 0) });
        }
        let n = j_int(j.get("n"), 0);
        let h0 = j_int(j.get("h0"), 0);
        Some(EState { a: a, pend: pend, lk: lk, fs: fs, n: n, h0: h0, h: h })
    }

    // -----------------------------------------------------------------------
    // Input readers
    // -----------------------------------------------------------------------
    struct ByteReader {
        r: BufReader<File>,
        pos: u64,
    }

    impl ByteReader {
        fn open(path: &Path, off: u64) -> io::Result<ByteReader> {
            let mut f = File::open(path)?;
            f.seek(SeekFrom::Start(off))?;
            Ok(ByteReader { r: BufReader::with_capacity(1 << 16, f), pos: off })
        }

        fn seek(&mut self, off: u64) -> io::Result<()> {
            self.r.seek(SeekFrom::Start(off))?;
            self.pos = off;
            Ok(())
        }

        fn peek(&mut self) -> io::Result<Option<u8>> {
            let buf = self.r.fill_buf()?;
            if buf.is_empty() {
                Ok(None)
            } else {
                Ok(Some(buf[0]))
            }
        }

        fn get(&mut self) -> io::Result<Option<u8>> {
            let c = self.peek()?;
            if c.is_some() {
                self.r.consume(1);
                self.pos += 1;
            }
            Ok(c)
        }

        fn line(&mut self, out: &mut Vec<u8>) -> io::Result<bool> {
            out.clear();
            let n = self.r.read_until(b'\n', out)?;
            if n == 0 {
                return Ok(false);
            }
            self.pos += n as u64;
            if out.last() == Some(&b'\n') {
                out.pop();
            }
            Ok(true)
        }
    }

    fn rstrip_crlf(b: &mut Vec<u8>) {
        while let Some(&c) = b.last() {
            if c == b'\r' || c == b'\n' {
                b.pop();
            } else {
                break;
            }
        }
    }

    fn parse_csv_line(s: &str, delim: char) -> Vec<String> {
        let cs: Vec<char> = s.chars().collect();
        let mut out: Vec<String> = Vec::new();
        let mut cur = String::new();
        let mut i = 0usize;
        let n = cs.len();
        let mut at_start = true;
        let mut quoted = false;
        while i < n {
            let c = cs[i];
            if quoted {
                if c == '"' {
                    if i + 1 < n && cs[i + 1] == '"' {
                        cur.push('"');
                        i += 2;
                        continue;
                    }
                    quoted = false;
                    i += 1;
                    continue;
                }
                cur.push(c);
                i += 1;
                continue;
            }
            if c == delim {
                out.push(cur.clone());
                cur.clear();
                at_start = true;
                i += 1;
                continue;
            }
            if c == '"' && at_start {
                quoted = true;
                at_start = false;
                i += 1;
                continue;
            }
            at_start = false;
            cur.push(c);
            i += 1;
        }
        out.push(cur);
        out
    }

    struct Source {
        fmt: String,
        delim: char,
        done: bool,
        header: Vec<String>,
        rd: ByteReader,
    }

    fn bad_data(msg: &str) -> io::Error {
        io::Error::new(io::ErrorKind::InvalidData, msg.to_string())
    }

    impl Source {
        fn open(path: &Path, fmt: &str, start: u64) -> io::Result<Source> {
            if fmt == "csv" || fmt == "tsv" {
                let delim = if fmt == "csv" { ',' } else { '\t' };
                let mut rd = ByteReader::open(path, 0)?;
                let mut first: Vec<u8> = Vec::new();
                rd.line(&mut first)?;
                let header_end = rd.pos;
                if first.len() >= 3 && first[0] == 0xEF && first[1] == 0xBB && first[2] == 0xBF {
                    first.drain(0..3);
                }
                rstrip_crlf(&mut first);
                let hl = String::from_utf8_lossy(&first).into_owned();
                let header = if hl.is_empty() { Vec::new() } else { parse_csv_line(&hl, delim) };
                rd.seek(if start > header_end { start } else { header_end })?;
                Ok(Source { fmt: fmt.to_string(), delim: delim, done: false, header: header, rd: rd })
            } else if fmt == "jsonl" || fmt == "json" {
                let mut rd = ByteReader::open(path, start)?;
                if start == 0 {
                    let a = rd.get()?;
                    let b = rd.get()?;
                    let c = rd.get()?;
                    if !(a == Some(0xEF) && b == Some(0xBB) && c == Some(0xBF)) {
                        rd.seek(0)?;
                    }
                }
                Ok(Source { fmt: fmt.to_string(), delim: ',', done: false, header: Vec::new(), rd: rd })
            } else {
                Err(io::Error::new(io::ErrorKind::InvalidInput, format!("unsupported format {}", fmt)))
            }
        }

        fn next(&mut self) -> io::Result<Option<(Row, u64)>> {
            if self.done {
                return Ok(None);
            }
            if self.fmt == "csv" || self.fmt == "tsv" {
                let mut line: Vec<u8> = Vec::new();
                while self.rd.line(&mut line)? {
                    rstrip_crlf(&mut line);
                    if line.is_empty() {
                        continue;
                    }
                    let s = String::from_utf8_lossy(&line).into_owned();
                    let vals = parse_csv_line(&s, self.delim);
                    let mut rec = Row::new();
                    for (k, h) in self.header.iter().enumerate() {
                        let v = if k < vals.len() { vals[k].clone() } else { String::new() };
                        rec.insert(h.clone(), Value::Str(v));
                    }
                    return Ok(Some((rec, self.rd.pos)));
                }
                self.done = true;
                return Ok(None);
            }
            if self.fmt == "jsonl" {
                let mut line: Vec<u8> = Vec::new();
                while self.rd.line(&mut line)? {
                    rstrip_crlf(&mut line);
                    if line.iter().all(|c| is_space_byte(*c)) {
                        continue;
                    }
                    let s = String::from_utf8_lossy(&line).into_owned();
                    let j = parse_json(&s).map_err(|e| bad_data(&e))?;
                    let rec = j_row(&j).map_err(|e| bad_data(&e))?;
                    return Ok(Some((rec, self.rd.pos)));
                }
                self.done = true;
                return Ok(None);
            }
            // JSON array
            let mut c: Option<u8>;
            loop {
                c = self.rd.peek()?;
                match c {
                    Some(b' ') | Some(b'\t') | Some(b'\r') | Some(b'\n') | Some(b',') | Some(b'[') => {
                        self.rd.get()?;
                    }
                    _ => break,
                }
            }
            match c {
                None | Some(b']') => {
                    self.done = true;
                    return Ok(None);
                }
                Some(b'{') => {}
                _ => return Err(bad_data("unexpected data in JSON array")),
            }
            let mut obj: Vec<u8> = Vec::new();
            let mut depth: i64 = 0;
            let mut in_str = false;
            let mut esc = false;
            loop {
                let ch = match self.rd.get()? {
                    Some(x) => x,
                    None => return Err(bad_data("truncated JSON array")),
                };
                obj.push(ch);
                if in_str {
                    if esc {
                        esc = false;
                    } else if ch == b'\\' {
                        esc = true;
                    } else if ch == b'"' {
                        in_str = false;
                    }
                    continue;
                }
                if ch == b'"' {
                    in_str = true;
                } else if ch == b'{' || ch == b'[' {
                    depth += 1;
                } else if ch == b'}' || ch == b']' {
                    depth -= 1;
                    if depth == 0 {
                        break;
                    }
                }
            }
            let s = String::from_utf8_lossy(&obj).into_owned();
            let j = parse_json(&s).map_err(|e| bad_data(&e))?;
            let rec = j_row(&j).map_err(|e| bad_data(&e))?;
            Ok(Some((rec, self.rd.pos)))
        }
    }

    // -----------------------------------------------------------------------
    // Progress checkpoint
    // -----------------------------------------------------------------------
    fn fnv1a(s: &[u8], seed: u64) -> u64 {
        let mut h = seed;
        for &c in s {
            h ^= c as u64;
            h = h.wrapping_mul(1099511628211u64);
        }
        h
    }

    fn hash_hex(s: &[u8]) -> String {
        format!(
            "{:016x}{:016x}",
            fnv1a(s, 14695981039346656037u64),
            fnv1a(s, 0x84222325cbf29ce4u64 ^ 0x5bd1e995u64)
        )
    }

    fn absolute_path(path: &Path) -> PathBuf {
        let joined = if path.is_absolute() {
            path.to_path_buf()
        } else {
            match std::env::current_dir() {
                Ok(cwd) => cwd.join(path),
                Err(_) => path.to_path_buf(),
            }
        };
        let mut out = PathBuf::new();
        for comp in joined.components() {
            match comp {
                Component::CurDir => {}
                Component::ParentDir => {
                    out.pop();
                }
                other => out.push(other.as_os_str()),
            }
        }
        out
    }

    struct Progress {
        f: File,
        n: i64,
    }

    impl Progress {
        fn new(cache_dir: &str, path: &Path, sig: &str) -> io::Result<Progress> {
            let ap = absolute_path(path).to_string_lossy().into_owned();
            let mut key = String::from(sig);
            key.push('\0');
            key.push_str(&ap);
            let hh = hash_hex(key.as_bytes());
            let d = Path::new(cache_dir).join(format!("rs-{}", &hh[..32]));
            fs::create_dir_all(&d)?;
            let size = match fs::metadata(path) {
                Ok(m) => m.len(),
                Err(_) => 0,
            };
            let mut head: Vec<u8> = Vec::new();
            {
                let f = File::open(path)?;
                let mut t = f.take(1u64 << 16);
                t.read_to_end(&mut head)?;
            }
            let mut meta = String::new();
            meta.push_str("{\"head\":\"");
            meta.push_str(&hash_hex(&head));
            meta.push_str("\",\"module\":\"");
            meta.push_str(sig);
            meta.push_str("\",\"path\":");
            write_json_str(&mut meta, &ap);
            meta.push_str(",\"size\":");
            meta.push_str(&size.to_string());
            meta.push('}');
            let meta_path = d.join("meta.json");
            let prog_path = d.join("progress.bin");
            let old: Vec<u8> = fs::read(&meta_path).unwrap_or_default();
            if old.as_slice() != meta.as_bytes() {
                fs::write(&meta_path, meta.as_bytes())?;
                let _ = fs::remove_file(&prog_path);
            }
            let f = OpenOptions::new().read(true).write(true).create(true).open(&prog_path)?;
            Ok(Progress { f: f, n: 0 })
        }

        fn read(&mut self) -> (i64, i64, i64, Option<String>) {
            let mut h = [0u8; 32];
            if self.f.seek(SeekFrom::Start(0)).is_err() || self.f.read_exact(&mut h).is_err() {
                return (0, 0, 0, None);
            }
            let mut vals = [0i64; 4];
            for k in 0..4 {
                let mut b = [0u8; 8];
                b.copy_from_slice(&h[k * 8..k * 8 + 8]);
                vals[k] = i64::from_le_bytes(b);
            }
            let n = vals[3];
            if n < 0 || n > (1i64 << 34) {
                return (0, 0, 0, None);
            }
            self.n = n;
            if n == 0 {
                return (vals[0], vals[1], vals[2], None);
            }
            let mut blob = vec![0u8; n as usize];
            if self.f.read_exact(&mut blob).is_err() {
                return (0, 0, 0, None);
            }
            match String::from_utf8(blob) {
                Ok(s) => (vals[0], vals[1], vals[2], Some(s)),
                Err(_) => (0, 0, 0, None),
            }
        }

        fn write(&mut self, status: i64, count: i64, offset: i64, blob: &str) {
            let mut data: Vec<u8> = Vec::with_capacity(32 + blob.len());
            let hdr: [i64; 4] = [status, count, offset, blob.len() as i64];
            for v in hdr.iter() {
                data.extend_from_slice(&v.to_le_bytes());
            }
            data.extend_from_slice(blob.as_bytes());
            self.n = blob.len() as i64;
            if self.f.seek(SeekFrom::Start(0)).is_ok() {
                let _ = self.f.write_all(&data);
                let _ = self.f.flush();
            }
        }

        fn write_count(&mut self, count: i64, offset: i64) {
            let mut data: Vec<u8> = Vec::with_capacity(32);
            let hdr: [i64; 4] = [0, count, offset, self.n];
            for v in hdr.iter() {
                data.extend_from_slice(&v.to_le_bytes());
            }
            if self.f.seek(SeekFrom::Start(0)).is_ok() {
                let _ = self.f.write_all(&data);
                let _ = self.f.flush();
            }
        }
    }

    // -----------------------------------------------------------------------
    // Preprocessor driver
    // -----------------------------------------------------------------------
    pub struct Inner {
        buffer: usize,
        cache_dir: Option<String>,
        spec: Spec,
        st: EState,
        src: Option<Source>,
        prog: Option<Progress>,
        count: i64,
        skip: i64,
        base: i64,
        last: u64,
        qend: u64,
        oq: VecDeque<Row>,
        phase: u8,
    }

    impl Inner {
        pub fn new(buffer: usize, cache_dir: Option<&str>) -> Inner {
            let spec = build_spec(SPEC_JSON);
            let st = fresh_state(&spec);
            Inner {
                buffer: if buffer == 0 { 1 } else { buffer },
                cache_dir: cache_dir.map(|s| s.to_string()),
                spec: spec,
                st: st,
                src: None,
                prog: None,
                count: 0,
                skip: 0,
                base: 0,
                last: 0,
                qend: 0,
                oq: VecDeque::new(),
                phase: 0,
            }
        }

        pub fn open(&mut self, path: &Path) -> io::Result<()> {
            self.prog = None;
            self.src = None;
            self.phase = 0;
            self.count = 0;
            self.oq.clear();
            self.st = fresh_state(&self.spec);
            let mut offset: i64 = 0;
            self.skip = 0;
            self.base = 0;
            if let Some(cd) = self.cache_dir.clone() {
                let mut prog = Progress::new(&cd, path, SPEC_SIGNATURE)?;
                let (status, count0, off, blob) = prog.read();
                let mut count = count0;
                let mut restored = false;
                let mut ob: i64 = count;
                if status != 0 {
                    count = 0;
                    prog.write(0, 0, 0, "");
                } else if let Some(b) = blob {
                    if let Some(st) = load_state(&self.spec, &b) {
                        self.st = st;
                        restored = true;
                        offset = off;
                        if let Some((q, qob, qoff)) = load_oq(&b) {
                            self.oq = q;
                            ob = qob;
                            offset = qoff;
                        }
                    }
                }
                if restored {
                    self.skip = if count > ob { count - ob } else { 0 };
                } else {
                    self.st = fresh_state(&self.spec);
                    self.oq.clear();
                    self.skip = count;
                    offset = 0;
                }
                self.count = count;
                self.base = count - self.skip;
                self.prog = Some(prog);
            }
            let start: u64 = if offset > 0 { offset as u64 } else { 0 };
            let src = Source::open(path, &self.spec.format, start)?;
            self.src = Some(src);
            self.last = start;
            self.qend = start;
            self.phase = 1;
            Ok(())
        }

        fn save(&mut self, status: i64, offset: u64) {
            if self.prog.is_some() {
                let blob = if status == 0 { dump_state(&self.spec, &self.st, None) } else { String::new() };
                let count = self.count;
                if let Some(p) = self.prog.as_mut() {
                    p.write(status, count, if status == 0 { offset as i64 } else { 0 }, &blob);
                }
            }
        }

        // A full state checkpoint is written at most every CKPT delivered rows;
        // resuming replays the deterministic engine from the last checkpoint.
        const CKPT: i64 = 64;

        fn enqueue(&mut self, rows: Vec<Row>, end: u64) {
            if self.prog.is_some() && self.skip == 0 && self.count - self.base >= Inner::CKPT {
                let count = self.count;
                let blob = dump_state(&self.spec, &self.st, Some((rows.as_slice(), count, end)));
                if let Some(p) = self.prog.as_mut() {
                    p.write(0, count, end as i64, &blob);
                }
                self.base = count;
            }
            for r in rows.into_iter() {
                self.oq.push_back(r);
            }
            self.qend = end;
        }

        fn pop(&mut self) -> Option<Row> {
            while self.skip > 0 && !self.oq.is_empty() {
                self.oq.pop_front();
                self.skip -= 1;
            }
            let r = self.oq.pop_front()?;
            self.count += 1;
            let count = self.count;
            let qend = self.qend;
            if let Some(p) = self.prog.as_mut() {
                p.write_count(count, qend as i64);
            }
            Some(r)
        }

        pub fn next_row(&mut self) -> Option<Row> {
            if let Some(r) = self.pop() {
                return Some(r);
            }
            if self.phase == 1 {
                loop {
                    let item = match self.src.as_mut() {
                        Some(s) => s.next(),
                        None => Ok(None),
                    };
                    let (rec, end) = match item {
                        Ok(Some(x)) => x,
                        Ok(None) => break,
                        Err(e) => panic!("DynamicPreprocessor: {}", e),
                    };
                    self.last = end;
                    let rows = push(&self.spec, &mut self.st, rec);
                    if !rows.is_empty() {
                        self.enqueue(rows, end);
                        if let Some(r) = self.pop() {
                            return Some(r);
                        }
                    }
                }
                self.phase = 2;
                let rows = finish(&self.spec, &mut self.st);
                if !rows.is_empty() {
                    let last = self.last;
                    self.enqueue(rows, last);
                    if let Some(r) = self.pop() {
                        return Some(r);
                    }
                }
            }
            if self.phase == 2 {
                self.save(1, 0);
                self.prog = None;
                self.src = None;
                self.phase = 3;
            }
            None
        }
    }
}
'''

# <<< embedded native runtimes


def gen_python(spec, module_name, sig):
    sj = spec_json(spec)
    header = (
        '# Generated by dynamic_buffer.py -- do not edit.\n'
        '# Module: %s\n'
        '# Filter: %s\n'
        '"""Streaming DynamicPreprocessor generated from a sample transformation."""\n'
        'import json as _json_spec\n\n'
        'SPEC = _json_spec.loads(%r)\n'
        'SPEC_SIGNATURE = %r\n'
    ) % (module_name, describe_filter(spec['filter']).replace('\n', ' '), sj, sig)
    return header + RUNTIME_PY + "\n__all__ = ['DynamicPreprocessor']\n"


def gen_js(spec, module_name, sig):
    sj = spec_json(spec)
    header = (
        '// Generated by dynamic_buffer.py -- do not edit.\n'
        '// Module: %s\n'
        '// Filter: %s\n'
        "'use strict';\n\n"
        'const SPEC = %s;\n'
        'const SPEC_SIGNATURE = %s;\n'
    ) % (module_name, describe_filter(spec['filter']).replace('\n', ' '), sj, json.dumps(sig))
    return header + RUNTIME_JS

def cpp_string_literal(text, indent='    '):
    """Encode text as a sequence of adjacent C++ string literals (one per line)."""
    out = []
    for line in text.splitlines(True):
        buf = []
        for ch in line:
            o = ord(ch)
            if ch == '\\':
                buf.append('\\\\')
            elif ch == '"':
                buf.append('\\"')
            elif ch == '?':
                buf.append('\\?')
            elif ch == '\n':
                buf.append('\\n')
            elif 32 <= o < 127:
                buf.append(ch)
            else:
                for b in ch.encode('utf-8'):
                    buf.append('\\%03o' % b)
        out.append(indent + '"' + ''.join(buf) + '"')
    return '\n'.join(out) if out else indent + '""'


def gen_cpp(spec, module_name, sig):
    sj = spec_json(spec)
    banner = ('// Generated by dynamic_buffer.py -- do not edit.\n'
              '// Module: %s\n'
              '// Filter: %s\n') % (module_name, describe_filter(spec['filter']).replace('\n', ' '))
    header = banner + RUNTIME_CPP_H.replace('@@NS@@', module_name)
    src = RUNTIME_CPP.replace('@@NS@@', module_name).replace('@@SIG@@', sig)
    src = banner + src.replace('@@SPEC@@', '\n' + cpp_string_literal(sj))
    return header, src


def rust_string_literal(text):
    hashes = '#'
    while ('"' + hashes) in text:
        hashes += '#'
    return 'r%s"%s"%s' % (hashes, text, hashes)


def gen_rust(spec, module_name, sig):
    sj = spec_json(spec)
    banner = ('// Generated by dynamic_buffer.py -- do not edit.\n'
              '// Module: %s\n'
              '// Filter: %s\n') % (module_name, describe_filter(spec['filter']).replace('\n', ' '))
    lib = banner + RUNTIME_RS.replace('@@SIG@@', sig).replace('@@SPEC@@', rust_string_literal(sj))
    cargo = ('[package]\n'
             'name = "%s"\n'
             'version = "0.1.0"\n'
             'edition = "2018"\n'
             'publish = false\n\n'
             '[lib]\n'
             'name = "%s"\n'
             'path = "src/lib.rs"\n'
             'crate-type = ["rlib"]\n\n'
             '[dependencies]\n') % (module_name, module_name)
    return cargo, lib


def write_file(path, content):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(content)


def main(argv=None):
    class _Parser(argparse.ArgumentParser):
        def error(self, message):
            sys.stderr.write('error: %s\n' % ' '.join(str(message).split()))
            sys.exit(2)
    ap = _Parser(description='Generate a streaming DynamicPreprocessor from a sample.')
    ap.add_argument('module_name')
    ap.add_argument('--output', required=True)
    ap.add_argument('--sample', required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--python', action='store_true')
    g.add_argument('--javascript', action='store_true')
    g.add_argument('--cpp', action='store_true')
    g.add_argument('--rust', action='store_true')
    args = ap.parse_args(argv)

    spec = infer_spec(args.sample)
    import hashlib
    sig = hashlib.sha256(spec_json(spec).encode('utf-8')).hexdigest()[:16]
    if args.python:
        pkg = os.path.join(args.output, args.module_name)
        write_file(os.path.join(pkg, '__init__.py'), gen_python(spec, args.module_name, sig))
    elif args.cpp:
        pkg = os.path.join(args.output, args.module_name)
        header, src = gen_cpp(spec, args.module_name, sig)
        write_file(os.path.join(pkg, 'dynamic_preprocessor.h'), header)
        write_file(os.path.join(pkg, 'dynamic_preprocessor.cpp'), src)
    elif args.rust:
        pkg = os.path.join(args.output, args.module_name)
        cargo, lib = gen_rust(spec, args.module_name, sig)
        write_file(os.path.join(pkg, 'Cargo.toml'), cargo)
        write_file(os.path.join(pkg, 'src', 'lib.rs'), lib)
    else:
        code = gen_js(spec, args.module_name, sig)
        write_file(os.path.join(args.output, args.module_name, 'index.js'), code)
        write_file(os.path.join(args.output, args.module_name + '.js'), code)
    return 0


if __name__ == '__main__':
    sys.exit(main())
