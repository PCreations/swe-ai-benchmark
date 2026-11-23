#!/usr/bin/env python3
"""dynamic_buffer.py - infer a row transformation from a sample and generate a
streaming ``DynamicPreprocessor`` module (Python package or Node.js module).

Usage:
    python dynamic_buffer.py <module_name> --output <dir> --sample <dir> (--python | --javascript)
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

    def init(self):
        k = self.kind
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


class _Engine(object):
    """Sequential row processor with one row of lookahead.

    All cross-row state lives in ``self.st`` (JSON-serialisable) so it can be
    checkpointed and restored exactly."""

    def __init__(self, spec):
        fmt = spec['format']
        self.filter = _build_filter(spec.get('filter'))
        self.feats = [_Feature(f) for f in spec.get('features', [])]
        self.pre = [k for k, f in enumerate(self.feats) if f.stage == 'pre']
        self.post = [k for k, f in enumerate(self.feats) if f.stage != 'pre']
        self.columns = [(c['name'], _build_column(c, fmt)) for c in spec['columns']]
        self.reset()

    def reset(self):
        # a: raw row before the pending row; pend: [raw row, pre-stage values]
        # lk: last kept row (previous row for post-stage features); fs: feature states
        self.st = {'a': None, 'pend': None, 'lk': None, 'fs': [f.init() for f in self.feats]}

    def push(self, rec):
        st = self.st
        pend = st['pend']
        prev = pend[0] if pend is not None else None
        fv = [None] * len(self.feats)
        fs = st['fs']
        for k in self.pre:
            fv[k] = self.feats[k].step(fs[k], rec, prev)
        out = None
        if pend is not None:
            out = self._final(pend, rec)
        st['a'] = prev
        st['pend'] = [rec, fv]
        return out

    def finish(self):
        st = self.st
        pend = st['pend']
        if pend is None:
            return None
        out = self._final(pend, None)
        st['a'] = pend[0]
        st['pend'] = None
        return out

    def _final(self, pend, nxt):
        st = self.st
        rec, fv = pend
        if self.filter is not None and not self.filter(rec, st['a'], nxt):
            return None
        if self.post:
            fv = list(fv)
            fs = st['fs']
            for k in self.post:
                fv[k] = self.feats[k].step(fs[k], rec, st['lk'])
            st['lk'] = rec
        return {name: fn(rec, fv) for name, fn in self.columns}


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

    def read(self):
        """Return (status, count, offset, state_or_None)."""
        _os.lseek(self.fd, 0, 0)
        data = _os.read(self.fd, 32)
        if len(data) < 32:
            return 0, 0, 0, None
        status, count, offset, n = _struct.unpack(self._FMT, data)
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
        data = _struct.pack(self._FMT, status, count, offset, len(blob)) + blob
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
        eng.push(row)
        return eng.finish()

    def __call__(self, path):
        return self._run(_os.fspath(path))

    process = __call__

    def _run(self, path):
        eng = _Engine(SPEC)
        prog = None
        count, offset = 0, 0
        if self.cache_dir is not None:
            prog = _Progress(self.cache_dir, path, SPEC_SIGNATURE)
            status, count, offset, state = prog.read()
            if status != 0 or (state is None and (count or offset)):
                count, offset = 0, 0
                prog.write(0, 0, 0)
            elif state is not None:
                eng.st = state
        last = offset
        try:
            batch = []
            records = _iter_records(path, self._format, offset)
            while True:
                batch = []
                for item in records:
                    batch.append(item)
                    if len(batch) >= self.buffer:
                        break
                if not batch:
                    break
                for rec, end in batch:
                    last = end
                    row = eng.push(rec)
                    if row is not None:
                        count += 1
                        if prog is not None:
                            prog.write(0, count, end, eng.st)
                        yield row
                batch = []
            row = eng.finish()
            if row is not None:
                count += 1
                if prog is not None:
                    prog.write(0, count, last, eng.st)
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
  }
  init() {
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

class Engine {
  constructor(spec) {
    const fmt = spec.format;
    this.filter = buildFilter(spec.filter);
    this.feats = (spec.features || []).map((f) => new Feature(f));
    this.pre = [];
    this.post = [];
    this.feats.forEach((f, k) => { (f.stage === 'pre' ? this.pre : this.post).push(k); });
    this.columns = spec.columns.map((c) => [c.name, buildColumn(c, fmt)]);
    this.reset();
  }
  reset() {
    this.st = { a: null, pend: null, lk: null, fs: this.feats.map((f) => f.init()) };
  }
  push(rec) {
    const st = this.st;
    const pend = st.pend;
    const prev = pend !== null ? pend[0] : null;
    const fv = new Array(this.feats.length).fill(null);
    for (const k of this.pre) fv[k] = this.feats[k].step(st.fs[k], rec, prev);
    let out = null;
    if (pend !== null) out = this.final(pend, rec);
    st.a = prev;
    st.pend = [rec, fv];
    return out;
  }
  finish() {
    const st = this.st;
    const pend = st.pend;
    if (pend === null) return null;
    const out = this.final(pend, null);
    st.a = pend[0];
    st.pend = null;
    return out;
  }
  final(pend, nxt) {
    const st = this.st;
    const rec = pend[0];
    let fv = pend[1];
    if (this.filter !== null && !this.filter(rec, st.a, nxt, null)) return null;
    if (this.post.length) {
      fv = fv.slice();
      for (const k of this.post) fv[k] = this.feats[k].step(st.fs[k], rec, st.lk);
      st.lk = rec;
    }
    const out = {};
    for (const [name, fn] of this.columns) out[name] = fn(rec, fv);
    return out;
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
    fs.writeSync(this.fd, b, 0, b.length, 0);
  }
  close() {
    if (this.fd !== null) { fs.closeSync(this.fd); this.fd = null; }
  }
}

function makeTransform() {
  return (rec) => {
    const eng = new Engine(SPEC);
    eng.push(rec);
    return eng.finish();
  };
}

function* run(file, buffer, cacheDir) {
  const eng = new Engine(SPEC);
  let prog = null;
  let count = 0, offset = 0;
  if (cacheDir !== null && cacheDir !== undefined) {
    prog = new Progress(String(cacheDir), String(file), SPEC_SIGNATURE);
    const [status, c0, o0, state] = prog.read();
    count = c0; offset = o0;
    if (status !== 0 || (state === null && (count || offset))) { count = 0; offset = 0; prog.write(0, 0, 0, null); }
    else if (state !== null) eng.st = state;
  }
  let last = offset;
  try {
    const records = iterRecords(String(file), SPEC.format, offset);
    try {
      for (;;) {
        let batch = [];
        while (batch.length < buffer) {
          const it = records.next();
          if (it.done) break;
          batch.push(it.value);
        }
        if (batch.length === 0) break;
        for (const [rec, end] of batch) {
          last = end;
          const row = eng.push(rec);
          if (row !== null) {
            count += 1;
            if (prog !== null) prog.write(0, count, end, eng.st);
            yield row;
          }
        }
        batch = [];
      }
    } finally {
      records.return();
    }
    const row = eng.finish();
    if (row !== null) {
      count += 1;
      if (prog !== null) prog.write(0, count, last, eng.st);
      yield row;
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
        cands.sort(key=lambda c: (abs(c - mid), c))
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

    def try_mode(self, ys):
        labels = []
        for y in ys:
            if not any(veq(y, l) and type(y) is type(l) for l in labels):
                labels.append(y)
        if len(labels) < 2 or len(labels) > MAX_STATES or len(labels) * 2 > len(ys) + 1:
            return None
        for stage in self.stages:
            rows, idx = stage[1], stage[2]
            if idx != list(range(len(rows))):
                continue
            L = len(rows)
            cands = self.cond_candidates(stage, with_prev=True)
            for init in labels:
                r = self._mode_rules(rows, ys, labels, cands, init)
                if r is not None:
                    fs = {'kind': 'mode', 'rules': r, 'init': init, 'stage': stage[0]}
                    got = run_feature(fs, rows)
                    if all(veq(g, y) for g, y in zip(got, ys)):
                        return fs, {'op': 'feat', 'mode': 'raw'}
        return None

    def _mode_rules(self, rows, ys, labels, cands, init):
        L = len(rows)
        prevstate = [init] + list(ys[:-1])
        scands = []
        for lab in labels:
            for cmp in ('==', '!='):
                nd = {'type': 'state', 'cmp': cmp, 'value': lab}
                scands.append((eval_mask(nd, rows, states=prevstate), nd))
        rules = []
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
            for mk, nd in cands + scands:
                if mk & must == must and mk & mustnot == 0:
                    found = nd
                    break
            if found is None:
                sup = [(mk, nd) for mk, nd in cands if mk & must == must][:200]
                sup += [(mk, nd) for mk, nd in scands if mk & must == must]
                for i in range(len(sup)):
                    for j in range(i + 1, len(sup)):
                        if sup[i][0] & sup[j][0] & mustnot == 0:
                            found = {'type': 'and', 'args': [sup[i][1], sup[j][1]]}
                            break
                    if found is not None:
                        break
            if found is None:
                return None
            rules.append([found, lab])
        return rules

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
        if strict:
            return None
        if nums is not None:
            r = self.try_numeric(ys, True, True) or self.try_numeric(ys, False, False)
            if r:
                return r
        return self.try_mode(ys)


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
    for oc in out_cols:
        ys = [r.get(oc) for r in out_rows]
        spec = infer_column(oc, in_cols, out_cols, aligned_in, ys, fmt)
        res = None
        if spec is not None and not approximate(spec, aligned_in, ys) and _count_like(oc, in_cols, spec):
            if stateful is None:
                stateful = StatefulInferer(fmt, in_rows, in_cols, align, aligned_in)
            res = stateful.try_count(ys)
        if res is None and (spec is None or approximate(spec, aligned_in, ys)):
            if stateful is None:
                stateful = StatefulInferer(fmt, in_rows, in_cols, align, aligned_in)
            res = stateful.infer(ys, strict=spec is not None)
        if res is not None or spec is None:
            if res is not None:
                fs, cspec = res
                key = json.dumps(fs, sort_keys=True)
                if key not in feat_keys:
                    feat_keys[key] = len(features)
                    features.append(fs)
                spec = {'op': 'feat', 'feat': feat_keys[key], 'mode': cspec.get('mode', 'linear')}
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
        r = eng.push(x)
        if r is not None:
            got.append(r)
    r = eng.finish()
    if r is not None:
        got.append(r)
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
    if t == 'state':
        return 'state %s %s' % (node['cmp'], json.dumps(node['value']))
    rel = node.get('rel', 0)
    pre = '' if not rel else ('prev.' if rel < 0 else 'next.')
    return '%s%s %s %s' % (pre, node['col'], node['cmp'], json.dumps(node['value']))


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


def write_file(path, content):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(content)


def main(argv=None):
    ap = argparse.ArgumentParser(description='Generate a streaming DynamicPreprocessor from a sample.')
    ap.add_argument('module_name')
    ap.add_argument('--output', required=True)
    ap.add_argument('--sample', required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--python', action='store_true')
    g.add_argument('--javascript', action='store_true')
    args = ap.parse_args(argv)

    spec = infer_spec(args.sample)
    import hashlib
    sig = hashlib.sha256(spec_json(spec).encode('utf-8')).hexdigest()[:16]
    if args.python:
        pkg = os.path.join(args.output, args.module_name)
        write_file(os.path.join(pkg, '__init__.py'), gen_python(spec, args.module_name, sig))
    else:
        code = gen_js(spec, args.module_name, sig)
        write_file(os.path.join(args.output, args.module_name, 'index.js'), code)
        write_file(os.path.join(args.output, args.module_name + '.js'), code)
    return 0


if __name__ == '__main__':
    sys.exit(main())
