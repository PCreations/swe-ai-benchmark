const fs = require("fs");
const nodePath = require("path");
const crypto = require("crypto");
const { StringDecoder } = require("string_decoder");

const FORMAT = SPEC.format;
const FILTER = SPEC.filter;
const COLUMNS = SPEC.columns;
const NUM_RE = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;
const CHUNK = 1 << 16;

function sha256(s) {
  return crypto.createHash("sha256").update(s, "utf8").digest("hex");
}

const SPEC_HASH = sha256(JSON.stringify(SPEC)).slice(0, 16);

// ---------------------------------------------------------------------------
// Value helpers
// ---------------------------------------------------------------------------

function isNum(v) {
  return typeof v === "number";
}

function toNum(v) {
  if (typeof v === "number") return v;
  if (typeof v === "string") {
    const s = v.trim();
    if (NUM_RE.test(s)) return parseFloat(s);
  }
  return null;
}

function same(a, b) {
  if (a === undefined) a = null;
  if (b === undefined) b = null;
  return a === b;
}

function applyOp(op, v) {
  if (typeof v !== "string" || op === "id") return v;
  if (op.startsWith("strip")) v = v.trim();
  if (op.endsWith("lower")) v = v.toLowerCase();
  else if (op.endsWith("upper")) v = v.toUpperCase();
  return v;
}

function fmtNum(y) {
  return String(y);
}

function stringish(v) {
  if (v === null || v === undefined) return "";
  if (typeof v === "boolean") return v ? "true" : "false";
  if (typeof v === "number") return fmtNum(v);
  return String(v);
}

function get(row, k) {
  return Object.prototype.hasOwnProperty.call(row, k) ? row[k] : null;
}

// ---------------------------------------------------------------------------
// Filter / transform
// ---------------------------------------------------------------------------

function atom(a, row) {
  const v = get(row, a.col);
  const op = a.op;
  const t = a.value;
  if (a.num) {
    const x = toNum(v);
    if (x === null) return false;
    switch (op) {
      case ">=": return x >= t;
      case "<=": return x <= t;
      case ">": return x > t;
      case "<": return x < t;
      case "==": return x === t;
      default: return x !== t;
    }
  }
  const eq = same(v, t);
  return op === "==" ? eq : !eq;
}

function cond(a, prev, row, nxt) {
  const rel = a.rel;
  if (rel === undefined || rel === null) return atom(a, row);
  if (rel === "next") return atom(a.atom, nxt !== null ? nxt : {});
  if (rel === "prev") return atom(a.atom, prev !== null ? prev : {});
  if (rel === "has_prev") return prev !== null;
  if (rel === "has_next") return nxt !== null;
  const nb = rel.endsWith("prev") ? prev : nxt;
  const eq = nb === null ? false : same(get(row, a.col), get(nb, a.col));
  return rel.startsWith("eq") ? eq : !eq;
}

function keep(prev, row, nxt) {
  if (!FILTER || FILTER.length === 0) return true;
  for (const term of FILTER) {
    let ok = true;
    for (const a of term) {
      if (!cond(a, prev, row, nxt)) { ok = false; break; }
    }
    if (ok) return true;
  }
  return false;
}

// ---------------------------------------------------------------------------
// Stateful columns (prefix / window aggregates, counters, state machines)
// ---------------------------------------------------------------------------

const STATEFUL = { agg: true, counter: true, fsm: true };

function isStateful(fn) {
  return Object.prototype.hasOwnProperty.call(STATEFUL, fn.kind);
}

function clean(y) {
  if (Number.isInteger(y) || !Number.isFinite(y)) return y;
  return Number(y.toFixed(10));
}

function outVal(mode, y) {
  if (mode === "str") return fmtNum(clean(y));
  if (mode === "int" || mode === "float") return clean(y);
  return y;
}

function initState(fn) {
  if (fn.kind === "agg") return { s: 0, n: 0, w: [] };
  if (fn.kind === "counter") return { v: null, p: null, started: false };
  return { v: fn.init };
}

function srcVal(src, row) {
  if (src.one) return 1;
  if (src.atom) return atom(src.atom, row) ? 1 : 0;
  const x = toNum(get(row, src.col));
  return x === null ? 0 : x;
}

function step(fn, st, row) {
  if (fn.kind === "agg") {
    const x = srcVal(fn.src, row);
    const w = fn.window;
    let s, n;
    if (w === null || w === undefined) {
      st.s = st.s + x;
      st.n = st.n + 1;
      s = st.s; n = st.n;
    } else {
      st.w.push(x);
      while (st.w.length > w) st.w.shift();
      s = 0;
      for (const v of st.w) s = s + v;
      n = st.w.length;
    }
    if (fn.mean) s = s / n;
    return outVal(fn.out, fn.a * s + fn.b);
  }
  if (fn.kind === "counter") {
    const c = fn.cond;
    const started = st.started;
    let cur, hit;
    if (c.t === "change") {
      cur = get(row, c.col);
      hit = started && !same(cur, st.p);
    } else {
      cur = atom(c.atom, row);
      if (c.t === "flip") hit = started && cur !== st.p;
      else if (c.t === "rise") hit = cur && !(started && st.p);
      else hit = cur;
    }
    let v = started ? st.v : fn.start;
    if (hit) v = v + fn.step;
    st.v = v;
    st.p = cur;
    st.started = true;
    return outVal(fn.out, v);
  }
  for (const [a, label] of fn.rules) {
    if (atom(a, row)) { st.v = label; break; }
  }
  return st.v;
}

function value(fn, row) {
  switch (fn.kind) {
    case "col":
      return applyOp(fn.op, get(row, fn.col));
    case "const":
      return fn.value;
    case "linear": {
      const x = get(row, fn.col);
      if (fn.str) {
        const xn = toNum(x);
        if (xn === null) return x;
        return fmtNum(fn.a * xn + fn.b);
      }
      if (!isNum(x)) return x;
      return fn.a * x + fn.b;
    }
    case "affix": {
      const x = get(row, fn.col);
      if (x === null) return null;
      return fn.prefix + applyOp(fn.op, stringish(x)) + fn.suffix;
    }
    case "split": {
      const x = get(row, fn.col);
      if (x === null) return null;
      const parts = stringish(x).split(fn.sep);
      const idx = fn.index < 0 ? parts.length + fn.index : fn.index;
      return idx >= 0 && idx < parts.length ? parts[idx] : "";
    }
    case "combine":
      return stringish(get(row, fn.cols[0])) + fn.sep + stringish(get(row, fn.cols[1]));
    default:
      return null;
  }
}

function freshState() {
  const cols = {};
  COLUMNS.forEach((c, k) => { if (isStateful(c.fn)) cols[String(k)] = initState(c.fn); });
  return { pos: 0, prev: null, pend: null, cols: cols };
}

function readVals(st, row) {
  const vals = {};
  COLUMNS.forEach((c, k) => {
    if (isStateful(c.fn) && c.fn.scope !== "kept") vals[String(k)] = step(c.fn, st.cols[String(k)], row);
  });
  return vals;
}

function decide(st, pend, nxt) {
  const [row, vals] = pend;
  const ok = keep(st.prev, row, nxt);
  st.prev = row;
  if (!ok) return null;
  const out = {};
  COLUMNS.forEach((c, k) => {
    if (isStateful(c.fn)) {
      out[c.name] = c.fn.scope === "kept" ? step(c.fn, st.cols[String(k)], row) : vals[String(k)];
    } else {
      out[c.name] = value(c.fn, row);
    }
  });
  return out;
}

// ---------------------------------------------------------------------------
// Streaming readers
// ---------------------------------------------------------------------------

function* readChunks(path) {
  const fd = fs.openSync(path, "r");
  try {
    const buf = Buffer.alloc(CHUNK);
    while (true) {
      const n = fs.readSync(fd, buf, 0, CHUNK, null);
      if (n <= 0) return;
      yield Buffer.from(buf.subarray(0, n));
    }
  } finally {
    fs.closeSync(fd);
  }
}

function* readLines(path) {
  let rest = null;
  let first = true;
  for (const chunk of readChunks(path)) {
    let data = rest ? Buffer.concat([rest, chunk]) : chunk;
    let start = 0;
    let nl;
    while ((nl = data.indexOf(10, start)) !== -1) {
      let line = data.toString("utf8", start, nl);
      start = nl + 1;
      if (first) { line = line.replace(/^\uFEFF/, ""); first = false; }
      yield line.replace(/\r$/, "");
    }
    rest = data.subarray(start);
  }
  if (rest && rest.length) {
    let line = rest.toString("utf8");
    if (first) line = line.replace(/^\uFEFF/, "");
    yield line.replace(/\r$/, "");
  }
}

function parseCsvLine(line) {
  const out = [];
  let i = 0;
  const n = line.length;
  while (true) {
    let field = "";
    if (i < n && line[i] === '"') {
      i++;
      while (i < n) {
        const ch = line[i];
        if (ch === '"') {
          if (line[i + 1] === '"') { field += '"'; i += 2; }
          else { i++; break; }
        } else { field += ch; i++; }
      }
      while (i < n && line[i] !== ",") { field += line[i]; i++; }
    } else {
      const j = line.indexOf(",", i);
      const end = j === -1 ? n : j;
      field = line.slice(i, end);
      i = end;
    }
    out.push(field);
    if (i < n && line[i] === ",") { i++; continue; }
    break;
  }
  return out;
}

function* readDelimited(path, delim) {
  let header = null;
  for (const line of readLines(path)) {
    if (line === "") continue;
    const rec = delim === "," ? parseCsvLine(line) : line.split(delim);
    if (header === null) { header = rec; continue; }
    const row = {};
    header.forEach((h, k) => { row[h] = k < rec.length ? rec[k] : ""; });
    yield row;
  }
}

function* readJsonl(path) {
  for (const line of readLines(path)) {
    const s = line.trim();
    if (s) yield JSON.parse(s);
  }
}

function* readJsonArray(path) {
  const decoder = new StringDecoder("utf8");
  let started = false;
  let depth = 0;
  let inStr = false;
  let esc = false;
  let pieces = [];
  let firstChunk = true;
  for (const raw of readChunks(path)) {
    let chunk = decoder.write(raw);
    if (firstChunk) { chunk = chunk.replace(/^\uFEFF/, ""); firstChunk = false; }
    let start = depth > 0 ? 0 : -1;
    const n = chunk.length;
    for (let i = 0; i < n; i++) {
      const ch = chunk[i];
      if (depth === 0) {
        if (!started) { if (ch === "[") started = true; }
        else if (ch === "{") { depth = 1; start = i; inStr = false; esc = false; }
        else if (ch === "]") return;
        continue;
      }
      if (esc) { esc = false; continue; }
      if (inStr) {
        if (ch === "\\") esc = true;
        else if (ch === '"') inStr = false;
      } else if (ch === '"') inStr = true;
      else if (ch === "{" || ch === "[") depth++;
      else if (ch === "}" || ch === "]") {
        depth--;
        if (depth === 0) {
          pieces.push(chunk.slice(start, i + 1));
          yield JSON.parse(pieces.join(""));
          pieces = [];
          start = -1;
        }
      }
    }
    if (depth > 0 && start >= 0) pieces.push(chunk.slice(start));
  }
}

function readRows(path) {
  if (FORMAT === "csv") return readDelimited(path, ",");
  if (FORMAT === "tsv") return readDelimited(path, "\t");
  if (FORMAT === "jsonl") return readJsonl(path);
  return readJsonArray(path);
}

function* batches(path, size) {
  let batch = [];
  for (const row of readRows(path)) {
    batch.push(row);
    if (batch.length >= size) { yield batch; batch = []; }
  }
  if (batch.length) yield batch;
}

// ---------------------------------------------------------------------------
// Cache state
// ---------------------------------------------------------------------------

class State {
  constructor(cacheDir, path) {
    const st = fs.statSync(path);
    this.sig = { mtime: st.mtimeMs, path: path, size: st.size, spec: SPEC_HASH };
    const key = sha256(SPEC_HASH + "\0" + path).slice(0, 32);
    this.dir = nodePath.join(cacheDir, key);
    fs.mkdirSync(this.dir, { recursive: true });
    this.file = nodePath.join(this.dir, "state.json");
    this.stream = null;
    let prev = null;
    try { prev = JSON.parse(fs.readFileSync(this.file, "utf8")); } catch (e) { prev = null; }
    if (prev && typeof prev === "object" && !prev.done && prev.sig &&
        JSON.stringify(prev.sig) === JSON.stringify(this.sig) &&
        prev.stream && typeof prev.stream === "object") {
      this.stream = prev.stream;
    }
    if (this.stream === null) this.stream = freshState();
    this.save(false);
  }

  save(done) {
    const data = { done: !!done, sig: this.sig, stream: this.stream };
    const tmp = this.file + ".tmp";
    fs.writeFileSync(tmp, JSON.stringify(data));
    fs.renameSync(tmp, this.file);
  }
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

function* iterate(path, bufferSize, cacheDir) {
  const cache = cacheDir ? new State(cacheDir, path) : null;
  const st = cache ? cache.stream : freshState();
  const skip = st.pos;
  let idx = 0;
  for (const batch of batches(path, bufferSize)) {
    for (const row of batch) {
      idx++;
      if (idx <= skip) continue;
      const vals = readVals(st, row);
      let out = null;
      if (st.pend !== null) out = decide(st, st.pend, row);
      st.pend = [row, vals];
      st.pos = idx;
      if (out !== null) {
        if (cache) cache.save(false);
        yield out;
      }
    }
  }
  if (st.pend !== null) {
    const out = decide(st, st.pend, null);
    st.pend = null;
    if (out !== null) {
      if (cache) cache.save(false);
      yield out;
    }
  }
  if (cache) cache.save(true);
}

/**
 * DynamicPreprocessor({ buffer, cache_dir }) -> function(path) -> iterable of rows.
 * Works both called directly and with `new`. The returned function also
 * exposes `.process(path)`.
 */
function DynamicPreprocessor(opts, cacheDirArg) {
  let buffer = 1024;
  let cacheDir = null;
  if (typeof opts === "number") {
    buffer = opts;
    if (cacheDirArg !== undefined) cacheDir = cacheDirArg;
  } else if (opts && typeof opts === "object") {
    if (opts.buffer !== undefined) buffer = opts.buffer;
    if (opts.cache_dir !== undefined) cacheDir = opts.cache_dir;
    else if (opts.cacheDir !== undefined) cacheDir = opts.cacheDir;
  }
  buffer = Math.max(1, parseInt(buffer, 10) || 1024);
  cacheDir = cacheDir === null || cacheDir === undefined ? null : String(cacheDir);
  const pre = function (path) {
    return iterate(nodePath.resolve(String(path)), buffer, cacheDir);
  };
  pre.process = pre;
  pre.buffer = buffer;
  pre.cache_dir = cacheDir;
  return pre;
}

module.exports = { DynamicPreprocessor };
module.exports.default = DynamicPreprocessor;
