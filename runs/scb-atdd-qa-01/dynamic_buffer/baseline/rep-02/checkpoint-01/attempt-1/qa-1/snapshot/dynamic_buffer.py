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
        return lambda r: r.get(src)
    if op == 'const':
        val = spec['value']
        return lambda r: val
    if op == 'str':
        src = spec['src']
        steps = spec['steps']

        def f(r):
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

        def f(r):
            x = _to_num(r.get(src))
            if x is None:
                return missing
            return _fmt_num(a * x + b, nf)
        return f
    if op == 'concat':
        parts = spec['parts']

        def f(r):
            out = []
            for p in parts:
                if 'lit' in p:
                    out.append(p['lit'])
                else:
                    out.append(_apply_steps(_tostr(r.get(p['col'])), p['steps']))
            return ''.join(out)
        return f
    raise ValueError('unknown column op %r' % op)


def _build_filter(node):
    if node is None:
        return None
    t = node['type']
    if t == 'const':
        val = bool(node['value'])
        return lambda r: val
    if t == 'and':
        fs = [_build_filter(a) for a in node['args']]
        return lambda r: all(f(r) for f in fs)
    if t == 'or':
        fs = [_build_filter(a) for a in node['args']]
        return lambda r: any(f(r) for f in fs)
    col = node['col']
    cmp = node['cmp']
    val = node['value']
    if node.get('num'):
        def f(r):
            x = _to_num(r.get(col))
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
        return f
    if cmp == '==':
        return lambda r: _eq(r.get(col), val)
    return lambda r: not _eq(r.get(col), val)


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
    """Fixed-size checkpoint file: status, delivered row count, input byte offset."""
    _FMT = '<qqq'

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
        _os.lseek(self.fd, 0, 0)
        data = _os.read(self.fd, 24)
        if len(data) < 24:
            return 0, 0, 0
        return _struct.unpack(self._FMT, data)

    def write(self, status, count, offset):
        data = _struct.pack(self._FMT, status, count, offset)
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
    """Streams a data file, applying the inferred filter + column transforms.

    buffer    -- maximum number of input rows held in memory at once.
    cache_dir -- optional directory used to checkpoint progress so that an
                 interrupted iteration resumes where it stopped.
    """

    def __init__(self, buffer=1024, cache_dir=None):
        try:
            buffer = int(buffer)
        except (TypeError, ValueError):
            buffer = 1024
        self.buffer = max(1, buffer)
        self.cache_dir = None if cache_dir is None else str(cache_dir)
        self._format = SPEC['format']
        self._filter = _build_filter(SPEC['filter'])
        self._columns = [(c['name'], _build_column(c, self._format)) for c in SPEC['columns']]

    def transform(self, row):
        """Return the transformed row, or None if it is filtered out."""
        if self._filter is not None and not self._filter(row):
            return None
        return {name: fn(row) for name, fn in self._columns}

    def __call__(self, path):
        return self._run(_os.fspath(path))

    process = __call__

    def _run(self, path):
        prog = None
        count, offset = 0, 0
        if self.cache_dir is not None:
            prog = _Progress(self.cache_dir, path, SPEC_SIGNATURE)
            status, count, offset = prog.read()
            if status != 0:
                count, offset = 0, 0
                prog.write(0, 0, 0)
        try:
            batch = []
            for rec in _iter_records(path, self._format, offset):
                batch.append(rec)
                if len(batch) >= self.buffer:
                    for row, end in self._process(batch):
                        count += 1
                        if prog is not None:
                            prog.write(0, count, end)
                        yield row
                    batch = []
            for row, end in self._process(batch):
                count += 1
                if prog is not None:
                    prog.write(0, count, end)
                yield row
            if prog is not None:
                prog.write(1, count, 0)
        finally:
            if prog is not None:
                prog.close()

    def _process(self, batch):
        out = []
        for rec, end in batch:
            row = self.transform(rec)
            if row is not None:
                out.append((row, end))
        return out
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

function pyRound(v, d) {
  const m = v * Math.pow(10, d);
  const fl = Math.floor(m);
  if (m - fl === 0.5) {
    const r = (fl % 2 === 0) ? fl : fl + 1;
    return r / Math.pow(10, d);
  }
  return Number(v.toFixed(Math.max(0, Math.min(100, d))));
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
    default: throw new Error('unknown column op ' + spec.op);
  }
}

function buildFilter(node) {
  if (node === null || node === undefined) return null;
  if (node.type === 'const') { const v = !!node.value; return () => v; }
  if (node.type === 'and') { const fs_ = node.args.map(buildFilter); return (r) => fs_.every((f) => f(r)); }
  if (node.type === 'or') { const fs_ = node.args.map(buildFilter); return (r) => fs_.some((f) => f(r)); }
  const col = node.col, cmp = node.cmp, val = node.value;
  if (node.num) {
    return (r) => {
      const x = toNum(r[col]);
      if (x === null) return false;
      switch (cmp) {
        case '<': return x < val;
        case '<=': return x <= val;
        case '>': return x > val;
        case '>=': return x >= val;
        case '==': return x === val;
        default: return x !== val;
      }
    };
  }
  if (cmp === '==') return (r) => eq(r[col], val);
  return (r) => !eq(r[col], val);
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
    this.buf = Buffer.alloc(24);
  }
  read() {
    const b = Buffer.alloc(24);
    const r = fs.readSync(this.fd, b, 0, 24, 0);
    if (r < 24) return [0, 0, 0];
    return [Number(b.readBigInt64LE(0)), Number(b.readBigInt64LE(8)), Number(b.readBigInt64LE(16))];
  }
  write(status, count, offset) {
    const b = this.buf;
    b.writeBigInt64LE(BigInt(status), 0);
    b.writeBigInt64LE(BigInt(count), 8);
    b.writeBigInt64LE(BigInt(offset), 16);
    fs.writeSync(this.fd, b, 0, 24, 0);
  }
  close() {
    if (this.fd !== null) { fs.closeSync(this.fd); this.fd = null; }
  }
}

function makeTransform() {
  const fmt = SPEC.format;
  const filter = buildFilter(SPEC.filter);
  const cols = SPEC.columns.map((c) => [c.name, buildColumn(c, fmt)]);
  return (rec) => {
    if (filter !== null && !filter(rec)) return null;
    const out = {};
    for (const [name, fn] of cols) out[name] = fn(rec);
    return out;
  };
}

function* run(file, buffer, cacheDir, transform) {
  let prog = null;
  let count = 0, offset = 0;
  if (cacheDir !== null && cacheDir !== undefined) {
    prog = new Progress(String(cacheDir), String(file), SPEC_SIGNATURE);
    let status;
    [status, count, offset] = prog.read();
    if (status !== 0) { count = 0; offset = 0; prog.write(0, 0, 0); }
  }
  try {
    let batch = [];
    const flush = function* () {
      const out = [];
      for (const [rec, end] of batch) {
        const row = transform(rec);
        if (row !== null) out.push([row, end]);
      }
      batch = [];
      for (const [row, end] of out) {
        count += 1;
        if (prog !== null) prog.write(0, count, end);
        yield row;
      }
    };
    for (const item of iterRecords(String(file), SPEC.format, offset)) {
      batch.push(item);
      if (batch.length >= buffer) yield* flush();
    }
    yield* flush();
    if (prog !== null) prog.write(1, count, 0);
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
  const fn = function (file) { return run(file, buffer, cacheDir, transform); };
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
    sys.stderr.write('warning: could not infer transformation for column %r\n' % oc)
    if same:
        return {'op': 'copy', 'src': oc}
    return {'op': 'const', 'value': ys[0]}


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


def build_atoms(in_rows, in_cols, fmt, K=0):
    n = len(in_rows)
    full = (1 << n) - 1
    textual = fmt in ('csv', 'tsv')
    raw = []
    for ci in in_cols:
        vals = [r.get(ci) for r in in_rows]
        groups = {}
        gorder = []
        for i, v in enumerate(vals):
            k = canon(v)
            if k not in groups:
                groups[k] = [v, 0]
                gorder.append(k)
            groups[k][1] |= 1 << i
        if textual:
            is_bool = all(isinstance(v, str) and v.strip().lower() in ('true', 'false') for v in vals)
        else:
            is_bool = all(isinstance(v, bool) or v is None for v in vals) and any(isinstance(v, bool) for v in vals)
        nums = [to_num(v) for v in vals]
        present = [v for v in vals if not (v is None or (isinstance(v, str) and v.strip() == ''))]
        numeric = (not is_bool) and len(present) > 0 and all(to_num(v) is not None for v in present)
        ng = len(gorder)
        for k in gorder[:400]:
            v, mask = groups[k]
            cnt = popcount(mask)
            if is_bool:
                cost = 0.9
            elif cnt == 1 and ng > 2:
                cost = 2.5
            elif numeric:
                cost = 1.2
            else:
                cost = 1.0
            raw.append((mask, cost, {'type': 'atom', 'col': ci, 'cmp': '==', 'value': v, 'num': False}))
            raw.append((full & ~mask, cost + 0.05, {'type': 'atom', 'col': ci, 'cmp': '!=', 'value': v, 'num': False}))
        if not numeric and not is_bool and 3 <= ng <= 20 and ng * 2 <= len(vals):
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
                    ge_node = {'type': 'atom', 'col': ci, 'cmp': '>', 'value': _num_const(c), 'num': True}
                    le_node = {'type': 'atom', 'col': ci, 'cmp': '<=', 'value': _num_const(c), 'num': True}
                else:
                    ge_node = {'type': 'atom', 'col': ci, 'cmp': '>=', 'value': _num_const(c), 'num': True}
                    le_node = {'type': 'atom', 'col': ci, 'cmp': '<', 'value': _num_const(c), 'num': True}
                # tie-break: prefer the column whose kept/dropped values are
                # most clearly separated (gap relative to the column range)
                span = distinct[-1] - distinct[0]
                tcost = 1.0 + 0.001 * (1.0 - ((hi - lo) / span if span > 0 else 0.0))
                raw.append((ge, tcost, ge_node))
                raw.append((le, tcost, le_node))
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
    atoms = build_atoms(in_rows, in_cols, fmt, K)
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
            if (a.node['type'] == 'atom' and a.cost <= 1.01 and col not in used and col not in out_cols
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

    def fits():
        f = build_filter(root)
        m = 0
        for i, r in enumerate(rows):
            if f(r):
                m |= 1 << i
        return m == K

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


def infer_spec(sample_dir):
    fmt, ip, op = find_sample(sample_dir)
    in_rows, in_cols = load_rows(ip, fmt)
    out_rows, out_cols = load_rows(op, fmt)
    align = align_rows(in_rows, in_cols, out_rows, out_cols, fmt)
    aligned_in = [in_rows[i] for i in align]
    out_rows = out_rows[:len(align)]
    columns = []
    for oc in out_cols:
        ys = [r.get(oc) for r in out_rows]
        spec = infer_column(oc, in_cols, out_cols, aligned_in, ys, fmt)
        spec = dict(spec)
        spec['name'] = oc
        columns.append(spec)
    filt = infer_filter(in_rows, in_cols, align, fmt, out_cols)
    spec = {'format': fmt, 'input_columns': in_cols, 'columns': columns, 'filter': filt}
    verify(spec, in_rows, out_rows)
    return spec


def verify(spec, in_rows, out_rows):
    RT['SPEC'] = spec
    pre = RT['DynamicPreprocessor'](1024)
    got = [r for r in (pre.transform(x) for x in in_rows) if r is not None]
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
    return '%s %s %s' % (node['col'], node['cmp'], json.dumps(node['value']))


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
