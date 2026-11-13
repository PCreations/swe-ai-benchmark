import csv as _csv
import hashlib as _hashlib
import os as _os
import re as _re

__all__ = ["DynamicPreprocessor"]

_FORMAT = SPEC["format"]
_FILTER = SPEC["filter"]
_COLUMNS = SPEC["columns"]
_SPEC_HASH = _hashlib.sha256(
    _json.dumps(SPEC, sort_keys=True).encode("utf-8")).hexdigest()[:16]
_NUM_RE = _re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
_CHUNK = 1 << 16


# ---------------------------------------------------------------------------
# Value helpers
# ---------------------------------------------------------------------------

def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _to_num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        s = v.strip()
        if _NUM_RE.match(s):
            return float(s)
    return None


def _same(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if a is None or b is None:
        return a is None and b is None
    if _is_num(a) and _is_num(b):
        return a == b
    return type(a) is type(b) and a == b


def _apply_op(op, v):
    if not isinstance(v, str) or op == "id":
        return v
    if op.startswith("strip"):
        v = v.strip()
    if op.endswith("lower"):
        v = v.lower()
    elif op.endswith("upper"):
        v = v.upper()
    return v


def _stringish(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return _fmt_num(v)
    return str(v)


def _fmt_num(y):
    if isinstance(y, int):
        return str(y)
    if y == int(y) and abs(y) < 1e16:
        return str(int(y))
    return repr(float(y))


# ---------------------------------------------------------------------------
# Filter / transform
# ---------------------------------------------------------------------------

def _atom(a, row):
    v = row.get(a["col"])
    op, t = a["op"], a["value"]
    if a["num"]:
        x = _to_num(v)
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
    eq = _same(v, t)
    return eq if op == "==" else not eq


def _cond(a, prev, row, nxt):
    """Evaluate a filter atom, possibly referring to the neighbouring rows."""
    rel = a.get("rel")
    if rel is None:
        return _atom(a, row)
    if rel == "next":
        return _atom(a["atom"], nxt if nxt is not None else {})
    if rel == "prev":
        return _atom(a["atom"], prev if prev is not None else {})
    if rel == "has_prev":
        return prev is not None
    if rel == "has_next":
        return nxt is not None
    nb = prev if rel.endswith("prev") else nxt
    if nb is None:
        eq = False
    else:
        eq = _same(row.get(a["col"]), nb.get(a["col"]))
    return eq if rel.startswith("eq") else not eq


def _keep(prev, row, nxt):
    if not _FILTER:
        return True
    for term in _FILTER:
        ok = True
        for a in term:
            if not _cond(a, prev, row, nxt):
                ok = False
                break
        if ok:
            return True
    return False


# ---------------------------------------------------------------------------
# Stateful columns (prefix / window aggregates, counters, state machines)
# ---------------------------------------------------------------------------

_STATEFUL = ("agg", "counter", "fsm")


def _clean(y):
    if isinstance(y, int):
        return y
    r = round(y, 10)
    return r


def _out(mode, y):
    if mode == "str":
        return _fmt_num(_clean(y))
    if mode == "int":
        y = _clean(y)
        if isinstance(y, float) and y == int(y) and abs(y) < 1e15:
            return int(y)
        return y
    if mode == "float":
        return float(_clean(y))
    return y


def _init_state(fn):
    kind = fn["kind"]
    if kind == "agg":
        return {"s": 0, "n": 0, "w": []}
    if kind == "counter":
        return {"v": None, "p": None, "started": False}
    return {"v": fn["init"]}


def _src_val(src, row):
    if "one" in src:
        return 1
    if "atom" in src:
        return 1 if _atom(src["atom"], row) else 0
    x = _to_num(row.get(src["col"]))
    return 0 if x is None else x


def _step(fn, st, row):
    """Advance the state of a stateful column by one row; return its value."""
    kind = fn["kind"]
    if kind == "agg":
        x = _src_val(fn["src"], row)
        w = fn["window"]
        if w is None:
            st["s"] = st["s"] + x
            st["n"] = st["n"] + 1
            s, n = st["s"], st["n"]
        else:
            win = st["w"]
            win.append(x)
            while len(win) > w:
                del win[0]
            s = 0
            for v in win:
                s = s + v
            n = len(win)
        if fn["mean"]:
            s = s / n
        return _out(fn["out"], fn["a"] * s + fn["b"])
    if kind == "counter":
        c = fn["cond"]
        t = c["t"]
        started = st["started"]
        if t == "change":
            cur = row.get(c["col"])
            hit = started and not _same(cur, st["p"])
        else:
            cur = _atom(c["atom"], row)
            if t == "flip":
                hit = started and cur != st["p"]
            elif t == "rise":
                hit = cur and not (started and st["p"])
            else:
                hit = cur
        v = st["v"] if started else fn["start"]
        if hit:
            v = v + fn["step"]
        st["v"] = v
        st["p"] = cur
        st["started"] = True
        return _out(fn["out"], v)
    for a, label in fn["rules"]:
        if _atom(a, row):
            st["v"] = label
            break
    return st["v"]


def _value(fn, row):
    kind = fn["kind"]
    if kind == "col":
        return _apply_op(fn["op"], row.get(fn["col"]))
    if kind == "const":
        return fn["value"]
    if kind == "linear":
        x = row.get(fn["col"])
        a, b = fn["a"], fn["b"]
        if fn["str"]:
            xn = _to_num(x)
            if xn is None:
                return x
            return _fmt_num(a * xn + b)
        if not _is_num(x):
            return x
        y = a * x + b
        if isinstance(x, int) and isinstance(a, int) and isinstance(b, int):
            return int(y)
        return y
    if kind == "affix":
        x = row.get(fn["col"])
        if x is None:
            return None
        return fn["prefix"] + _apply_op(fn["op"], _stringish(x)) + fn["suffix"]
    if kind == "split":
        x = row.get(fn["col"])
        if x is None:
            return None
        parts = _stringish(x).split(fn["sep"])
        try:
            return parts[fn["index"]]
        except IndexError:
            return ""
    if kind == "combine":
        c1, c2 = fn["cols"]
        return _stringish(row.get(c1)) + fn["sep"] + _stringish(row.get(c2))
    return None


def _fresh_state():
    cols = {}
    for k, c in enumerate(_COLUMNS):
        if c["fn"]["kind"] in _STATEFUL:
            cols[str(k)] = _init_state(c["fn"])
    return {"pos": 0, "prev": None, "pend": None, "cols": cols}


def _read_vals(st, row):
    """Values of stateful columns that evolve over every input row."""
    vals = {}
    for k, c in enumerate(_COLUMNS):
        fn = c["fn"]
        if fn["kind"] in _STATEFUL and fn.get("scope") != "kept":
            vals[str(k)] = _step(fn, st["cols"][str(k)], row)
    return vals


def _decide(st, pend, nxt):
    row, vals = pend
    keep = _keep(st["prev"], row, nxt)
    st["prev"] = row
    if not keep:
        return None
    out = {}
    for k, c in enumerate(_COLUMNS):
        fn = c["fn"]
        if fn["kind"] in _STATEFUL:
            if fn.get("scope") == "kept":
                out[c["name"]] = _step(fn, st["cols"][str(k)], row)
            else:
                out[c["name"]] = vals[str(k)]
        else:
            out[c["name"]] = _value(fn, row)
    return out


# ---------------------------------------------------------------------------
# Streaming readers
# ---------------------------------------------------------------------------

def _read_delimited(path, delim):
    with open(path, encoding="utf-8-sig", newline="") as f:
        if delim == ",":
            reader = _csv.reader(f)
        else:
            reader = _csv.reader(f, delimiter=delim, quoting=_csv.QUOTE_NONE)
        header = None
        for rec in reader:
            if not rec or rec == [""]:
                continue
            if header is None:
                header = rec
                continue
            yield {h: (rec[k] if k < len(rec) else "") for k, h in enumerate(header)}


def _read_jsonl(path):
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if line:
                yield _json.loads(line)


_JSON_SPECIAL = _re.compile(r'[\[\]{}"\\]')


def _read_json_array(path):
    """Incrementally yield the objects of a top-level JSON array."""
    with open(path, encoding="utf-8-sig") as f:
        started = False
        depth = 0
        in_str = False
        esc = False
        pieces = []
        while True:
            chunk = f.read(_CHUNK)
            if not chunk:
                return
            start = 0 if depth > 0 else None
            i = 0
            n = len(chunk)
            while i < n:
                if depth == 0:
                    ch = chunk[i]
                    if not started:
                        if ch == "[":
                            started = True
                    elif ch == "{":
                        depth = 1
                        start = i
                        in_str = False
                        esc = False
                    elif ch == "]":
                        return
                    i += 1
                    continue
                if esc:
                    esc = False
                    i += 1
                    continue
                m = _JSON_SPECIAL.search(chunk, i)
                if m is None:
                    i = n
                    break
                i = m.start()
                ch = chunk[i]
                if in_str:
                    if ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                elif ch == '"':
                    in_str = True
                elif ch in "{[":
                    depth += 1
                elif ch in "}]":
                    depth -= 1
                    if depth == 0:
                        pieces.append(chunk[start:i + 1])
                        yield _json.loads("".join(pieces))
                        pieces = []
                        start = None
                i += 1
            if depth > 0 and start is not None:
                pieces.append(chunk[start:])


def _read_rows(path):
    if _FORMAT == "csv":
        return _read_delimited(path, ",")
    if _FORMAT == "tsv":
        return _read_delimited(path, "\t")
    if _FORMAT == "jsonl":
        return _read_jsonl(path)
    return _read_json_array(path)


def _batches(path, size):
    batch = []
    for row in _read_rows(path):
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


# ---------------------------------------------------------------------------
# Cache state
# ---------------------------------------------------------------------------

class _State(object):
    """Persisted stream state: input position plus a snapshot of all the
    running aggregates, the previous row and the row awaiting lookahead."""

    def __init__(self, cache_dir, path):
        st = _os.stat(path)
        self.sig = {"path": path, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                    "spec": _SPEC_HASH}
        key = _hashlib.sha256(
            (_SPEC_HASH + "\0" + path).encode("utf-8")).hexdigest()[:32]
        self.dir = _os.path.join(cache_dir, key)
        _os.makedirs(self.dir, exist_ok=True)
        self.file = _os.path.join(self.dir, "state.json")
        self.stream = None
        prev = None
        try:
            with open(self.file, encoding="utf-8") as f:
                prev = _json.load(f)
        except (OSError, ValueError):
            prev = None
        if (isinstance(prev, dict) and prev.get("sig") == self.sig
                and not prev.get("done") and isinstance(prev.get("stream"), dict)):
            self.stream = prev["stream"]
        if self.stream is None:
            self.stream = _fresh_state()
        self.save(False)

    def save(self, done):
        data = {"sig": self.sig, "stream": self.stream, "done": bool(done)}
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            _json.dump(data, f, sort_keys=True)
        _os.replace(tmp, self.file)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

class DynamicPreprocessor(object):
    """Stream rows of a data file through the inferred transformation.

    ``buffer`` is the maximum number of input rows held in memory at once.
    ``cache_dir`` enables resumable iteration, namespaced per input path.
    """

    def __init__(self, buffer, cache_dir=None):
        try:
            buffer = int(buffer)
        except (TypeError, ValueError):
            buffer = 1024
        self.buffer = max(1, buffer)
        self.cache_dir = None if cache_dir is None else str(cache_dir)

    def __call__(self, path):
        return self._iterate(_os.path.abspath(str(path)))

    process = __call__

    def _iterate(self, path):
        cache = _State(self.cache_dir, path) if self.cache_dir else None
        st = cache.stream if cache is not None else _fresh_state()
        skip = st["pos"]
        idx = 0
        for batch in _batches(path, self.buffer):
            for row in batch:
                idx += 1
                if idx <= skip:
                    continue
                vals = _read_vals(st, row)
                out = None
                if st["pend"] is not None:
                    out = _decide(st, st["pend"], row)
                st["pend"] = [row, vals]
                st["pos"] = idx
                if out is not None:
                    if cache is not None:
                        cache.save(False)
                    yield out
        if st["pend"] is not None:
            out = _decide(st, st["pend"], None)
            st["pend"] = None
            if out is not None:
                if cache is not None:
                    cache.save(False)
                yield out
        if cache is not None:
            cache.save(True)
