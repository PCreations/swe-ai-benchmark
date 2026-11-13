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


def _keep(row):
    if not _FILTER:
        return True
    for term in _FILTER:
        ok = True
        for a in term:
            if not _atom(a, row):
                ok = False
                break
        if ok:
            return True
    return False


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


def _transform(row):
    return {c["name"]: _value(c["fn"], row) for c in _COLUMNS}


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
    def __init__(self, cache_dir, path):
        st = _os.stat(path)
        self.sig = {"path": path, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                    "spec": _SPEC_HASH}
        key = _hashlib.sha256(
            (_SPEC_HASH + "\0" + path).encode("utf-8")).hexdigest()[:32]
        self.dir = _os.path.join(cache_dir, key)
        _os.makedirs(self.dir, exist_ok=True)
        self.file = _os.path.join(self.dir, "state.json")
        self.consumed = 0
        self.emitted = 0
        prev = None
        try:
            with open(self.file, encoding="utf-8") as f:
                prev = _json.load(f)
        except (OSError, ValueError):
            prev = None
        if (isinstance(prev, dict) and prev.get("sig") == self.sig
                and not prev.get("done")):
            self.consumed = int(prev.get("consumed", 0))
            self.emitted = int(prev.get("emitted", 0))
        self.save(False)

    def save(self, done):
        data = {"sig": self.sig, "consumed": self.consumed,
                "emitted": self.emitted, "done": bool(done)}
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
        state = _State(self.cache_dir, path) if self.cache_dir else None
        skip = state.consumed if state else 0
        idx = 0
        for batch in _batches(path, self.buffer):
            for row in batch:
                i = idx
                idx += 1
                if i < skip or not _keep(row):
                    continue
                out = _transform(row)
                if state is not None:
                    state.consumed = i + 1
                    state.emitted += 1
                    state.save(False)
                yield out
        if state is not None:
            state.consumed = idx
            state.save(True)
