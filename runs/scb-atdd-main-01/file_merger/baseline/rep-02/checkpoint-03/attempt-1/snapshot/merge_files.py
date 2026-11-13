#!/usr/bin/env python3
"""Multi-format merger: CSV/TSV/JSONL/Parquet -> sorted CSV (external sort)."""

import argparse
import csv
import gzip
import heapq
import io
import json
import math
import os
import pickle
import re
import shutil
import sys
import tempfile
import zlib
from datetime import date, datetime, timedelta, timezone
from datetime import time as dt_time
from decimal import Decimal

VALID_TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Priority order used for inference: highest first.
PRIORITY = ("timestamp", "date", "bool", "int", "float", "string")

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))


class CastError(Exception):
    pass


class UsageError(Exception):
    pass


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

_INT_RE = re.compile(r"^\s*[+-]?\d+\s*$")
_FLOAT_RE = re.compile(
    r"^\s*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?\s*$"
)
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?$"
)

_BOOL_TRUE = {"true", "t", "yes", "y", "1"}
_BOOL_FALSE = {"false", "f", "no", "n", "0"}


def parse_int(s):
    if not _INT_RE.match(s):
        raise CastError(s)
    return int(s)


def parse_float(s):
    if not _FLOAT_RE.match(s):
        raise CastError(s)
    v = float(s)
    if math.isinf(v) or math.isnan(v):
        raise CastError(s)
    return v


def parse_bool(s):
    t = s.strip().lower()
    if t in _BOOL_TRUE:
        return True
    if t in _BOOL_FALSE:
        return False
    raise CastError(s)


def parse_date(s):
    m = _DATE_RE.match(s.strip())
    if not m:
        raise CastError(s)
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise CastError(s)


def parse_timestamp(s, allow_date=False):
    t = s.strip()
    m = _TS_RE.match(t)
    if not m:
        if allow_date:
            d = parse_date(t)
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        raise CastError(s)
    y, mo, d, h, mi, sec, frac, tz = m.groups()
    try:
        micro = 0
        if frac:
            micro = int((frac + "000000")[:6])
        dt = datetime(int(y), int(mo), int(d), int(h), int(mi),
                      int(sec or 0), micro)
    except ValueError:
        raise CastError(s)
    if tz is None or tz in ("Z", "z"):
        offset = timedelta(0)
    else:
        sign = -1 if tz[0] == "-" else 1
        digits = tz[1:].replace(":", "")
        hh = int(digits[:2])
        mm = int(digits[2:4]) if len(digits) > 2 else 0
        if hh > 23 or mm > 59:
            raise CastError(s)
        offset = sign * timedelta(hours=hh, minutes=mm)
    try:
        dt = dt.replace(tzinfo=timezone(offset)).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise CastError(s)
    return dt


def fmt_float(v):
    r = repr(v)
    return r


def fmt_timestamp(dt):
    if dt.microsecond:
        s = dt.strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0")
    else:
        s = dt.strftime("%Y-%m-%dT%H:%M:%S")
    if dt.year < 1000:
        # strftime %Y may not zero-pad on some platforms
        s = "%04d" % dt.year + s[s.index("-"):]
    return s + "Z"


def fmt_date(d):
    return "%04d-%02d-%02d" % (d.year, d.month, d.day)


PARSERS = {
    "int": parse_int,
    "float": parse_float,
    "bool": parse_bool,
    "date": parse_date,
    "timestamp": lambda s: parse_timestamp(s, allow_date=True),
}

FORMATTERS = {
    "int": str,
    "float": fmt_float,
    "bool": lambda b: "true" if b else "false",
    "date": fmt_date,
    "timestamp": fmt_timestamp,
}

# Inference detectors (timestamp requires a time component here so that pure
# dates are inferred as dates).
DETECTORS = {
    "timestamp": lambda s: parse_timestamp(s, allow_date=False),
    "date": parse_date,
    "bool": parse_bool,
    "int": parse_int,
    "float": parse_float,
}


def candidate_types(value):
    """Set of non-string types the value parses as."""
    out = set()
    for t, fn in DETECTORS.items():
        try:
            fn(value)
            out.add(t)
        except CastError:
            pass
    return out


def best_type(cands):
    for t in PRIORITY:
        if t == "string" or t in cands:
            return t
    return "string"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class InputError(Exception):
    """Malformed / unsupported input. code 5 = format error, 6 = nested."""

    def __init__(self, msg, code=5):
        Exception.__init__(self, msg)
        self.code = code


class KeyColumnError(Exception):
    pass


# ---------------------------------------------------------------------------
# Input sources
# ---------------------------------------------------------------------------

GZIP_MAGIC = b"\x1f\x8b"
PARQUET_MAGIC = b"PAR1"
EXT_FORMATS = {
    ".csv": "csv",
    ".tsv": "tsv",
    ".jsonl": "jsonl",
    ".ndjson": "jsonl",
    ".parquet": "parquet",
}
# Precedence for the authoritative strategy: lower = more authoritative.
TIER = {"parquet": 0, "jsonl": 1, "csv": 2, "tsv": 2}
_GZ_ERRORS = (EOFError, zlib.error, gzip.BadGzipFile)


class Source(object):
    def __init__(self, path, fmt, gz):
        self.path = path
        self.fmt = fmt
        self.gz = gz
        self.local_path = None  # decompressed copy (gzip parquet)


def read_head(path, n, gz=False):
    try:
        if gz:
            with gzip.open(path, "rb") as f:
                return f.read(n)
        with open(path, "rb") as f:
            return f.read(n)
    except _GZ_ERRORS as e:
        raise InputError("%s: invalid gzip data: %s" % (path, e))


def resolve_source(path, args):
    lower = os.path.basename(path).lower()
    has_gz = lower.endswith(".gz")
    base = lower[:-3] if has_gz else lower
    if args.compression == "auto":
        gz = has_gz
    else:
        gz = args.compression == "gzip"
    is_gz = read_head(path, 2) == GZIP_MAGIC
    if gz and not is_gz:
        raise InputError("%s: compression mismatch: expected gzip data" % path)
    if not gz and is_gz:
        raise InputError("%s: compression mismatch: data is gzip-compressed"
                         % path)
    if args.input_format != "auto":
        fmt = args.input_format
    else:
        fmt = EXT_FORMATS.get(os.path.splitext(base)[1])
        if fmt is None:
            if read_head(path, 4, gz) == PARQUET_MAGIC:
                fmt = "parquet"
            else:
                raise UsageError("cannot determine input format for %s" % path)
    return Source(path, fmt, gz)


def _json_int(s):
    v = int(s)
    if -(1 << 63) <= v < (1 << 63):
        return v
    return float(v)


_PA = []


def _pa():
    if _PA:
        return _PA[0]
    # pyarrow may print harmless CPU-probe diagnostics to fd 2 on import.
    saved = None
    try:
        sys.stderr.flush()
        saved = os.dup(2)
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, 2)
        os.close(devnull)
    except OSError:
        saved = None
    try:
        import pyarrow
        import pyarrow.parquet
        try:
            # Warm up the parquet decoder (triggers one-time CPU probing).
            sink = pyarrow.BufferOutputStream()
            pyarrow.parquet.write_table(pyarrow.table({"a": [1]}), sink)
            pf = pyarrow.parquet.ParquetFile(
                pyarrow.BufferReader(sink.getvalue()))
            for _ in pf.iter_batches():
                pass
        except Exception:
            pass
    except ImportError:
        raise UsageError("pyarrow is required to read parquet input")
    finally:
        if saved is not None:
            os.dup2(saved, 2)
            os.close(saved)
    _PA.append(pyarrow)
    return pyarrow


def arrow_value_type(t):
    pa = _pa()
    if pa.types.is_dictionary(t):
        t = t.value_type
    return t


def arrow_cands(t):
    pa = _pa()
    t = arrow_value_type(t)
    if pa.types.is_boolean(t):
        return {"bool"}
    if pa.types.is_integer(t):
        return {"int", "float"}
    if pa.types.is_floating(t) or pa.types.is_decimal(t):
        return {"float"}
    if pa.types.is_date(t):
        return {"date"}
    if pa.types.is_timestamp(t):
        return {"timestamp"}
    return set()


class Reader(object):
    """Context manager iterating the rows of one source.

    After __enter__, ``fields`` is the header list (rows are lists aligned to
    it) or None (rows are dicts, JSONL).  ``textual`` tells whether values are
    raw strings (CSV/TSV) or typed.
    """

    def __init__(self, src, args, ctx):
        self.src = src
        self.args = args
        self.ctx = ctx
        self.fields = None
        self.textual = src.fmt in ("csv", "tsv")
        self.lineno = 0
        self._f = None
        self._pf = None

    def _open_text(self, newline):
        p = self.src.path
        raw = gzip.open(p, "rb") if self.src.gz else open(p, "rb")
        return io.TextIOWrapper(raw, encoding="utf-8-sig", newline=newline)

    def __enter__(self):
        fmt = self.src.fmt
        try:
            if fmt == "csv":
                self._f = self._open_text("")
                self._csv = make_reader(self._f, self.args)
                try:
                    self.fields = next(self._csv)
                except StopIteration:
                    self.fields = []
                self.lineno = 1
            elif fmt == "tsv":
                self._f = self._open_text("\n")
                self.fields = []
                for line in self._f:
                    self.lineno += 1
                    line = _strip_eol(line)
                    if line == "":
                        continue
                    self.fields = line.split("\t")
                    break
            elif fmt == "jsonl":
                self._f = self._open_text("\n")
            else:
                self._open_parquet()
        except _GZ_ERRORS as e:
            self.close()
            raise InputError("%s: invalid gzip data: %s" % (self.src.path, e))
        except BaseException:
            self.close()
            raise
        return self

    def _open_parquet(self):
        pa = _pa()
        src = self.src
        path = src.path
        if src.gz:
            if src.local_path is None:
                fd, tmp = tempfile.mkstemp(suffix=".parquet",
                                           dir=self.ctx["tmpdir"])
                try:
                    with os.fdopen(fd, "wb") as out, \
                            gzip.open(path, "rb") as inp:
                        shutil.copyfileobj(inp, out, 1 << 20)
                except _GZ_ERRORS as e:
                    raise InputError("%s: invalid gzip data: %s" % (path, e))
                src.local_path = tmp
            path = src.local_path
        try:
            self._pf = pa.parquet.ParquetFile(path)
            schema = self._pf.schema_arrow
        except (pa.ArrowException, OSError, ValueError) as e:
            raise InputError("%s: cannot read parquet: %s" % (src.path, e))
        self.fields = []
        self.arrow_types = []
        for field in schema:
            t = arrow_value_type(field.type)
            if pa.types.is_nested(t):
                raise InputError("%s: nested field %r (%s) not supported"
                                 % (src.path, field.name, field.type), 6)
            self.fields.append(field.name)
            self.arrow_types.append(field.type)

    def __iter__(self):
        fmt = self.src.fmt
        try:
            if fmt == "csv":
                for row in self._csv:
                    self.lineno += 1
                    if row:
                        yield row
            elif fmt == "tsv":
                width = len(self.fields)
                for line in self._f:
                    self.lineno += 1
                    line = _strip_eol(line)
                    if line == "":
                        continue
                    row = line.split("\t")
                    if len(row) > width:
                        raise InputError(
                            "%s:%d: unexpected tab in field (expected %d "
                            "fields, got %d)" % (self.src.path, self.lineno,
                                                 width, len(row)))
                    yield row
            elif fmt == "jsonl":
                for row in self._iter_jsonl():
                    yield row
            else:
                for row in self._iter_parquet():
                    yield row
        except _GZ_ERRORS as e:
            raise InputError("%s: invalid gzip data: %s" % (self.src.path, e))

    def _iter_jsonl(self):
        path = self.src.path
        for line in self._f:
            self.lineno += 1
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s, parse_int=_json_int)
            except ValueError as e:
                raise InputError("%s:%d: invalid JSON: %s"
                                 % (path, self.lineno, e))
            if not isinstance(obj, dict):
                raise InputError("%s:%d: JSON line is not an object"
                                 % (path, self.lineno))
            for k, v in obj.items():
                if isinstance(v, (dict, list)):
                    raise InputError("%s:%d: nested value for field %r not "
                                     "supported" % (path, self.lineno, k), 6)
            yield obj

    def _batch_rows(self):
        ncol = max(1, len(self.fields))
        budget = self.args.parquet_row_group_bytes
        if not budget:
            budget = min(8 << 20, self.args.memory_limit_mb * (1 << 20) // 16)
        rows = budget // (ncol * 64)
        return int(max(16, min(65536, rows)))

    def _iter_parquet(self):
        pa = _pa()
        if not self.fields:
            return
        bs = self._batch_rows()
        try:
            for batch in self._pf.iter_batches(batch_size=bs):
                cols = []
                for col in batch.columns:
                    t = col.type
                    if pa.types.is_dictionary(t):
                        col = col.dictionary_decode()
                        t = col.type
                    if pa.types.is_timestamp(t) and t.unit == "ns":
                        col = col.cast(pa.timestamp("us", tz=t.tz), safe=False)
                    elif pa.types.is_time(t) and t.unit == "ns":
                        col = col.cast(pa.time64("us"), safe=False)
                    elif pa.types.is_duration(t) and t.unit == "ns":
                        col = col.cast(pa.duration("us"), safe=False)
                    cols.append(col.to_pylist())
                for row in zip(*cols):
                    self.lineno += 1
                    yield row
        except (pa.ArrowException, OSError) as e:
            raise InputError("%s: cannot read parquet: %s"
                             % (self.src.path, e))

    def close(self):
        if self._f is not None:
            try:
                self._f.close()
            except Exception:
                pass
            self._f = None
        self._pf = None

    def __exit__(self, *exc):
        self.close()
        return False


def _strip_eol(line):
    if line.endswith("\n"):
        line = line[:-1]
    if line.endswith("\r"):
        line = line[:-1]
    return line


def make_reader(f, args):
    kwargs = dict(delimiter=",", quotechar=args.csv_quotechar, strict=False)
    if args.csv_escapechar:
        kwargs["escapechar"] = args.csv_escapechar
        kwargs["doublequote"] = False
    else:
        kwargs["doublequote"] = True
    return csv.reader(f, **kwargs)


def header_index(header):
    idx = {}
    for i, name in enumerate(header):
        if name not in idx:
            idx[name] = i
    return idx


# ---------------------------------------------------------------------------
# Typed value conversion
# ---------------------------------------------------------------------------

def to_utc(dt):
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_text(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return fmt_float(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, datetime):
        return fmt_timestamp(to_utc(v))
    if isinstance(v, date):
        return fmt_date(v)
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    if isinstance(v, dt_time):
        return v.isoformat()
    return str(v)


def cast_typed(v, t):
    """Cast a natively typed (non-string, non-null) value to type t."""
    if t == "string":
        return to_text(v)
    if isinstance(v, bool):
        if t == "bool":
            return v
        raise CastError(v)
    if isinstance(v, int):
        if t == "int":
            return v
        if t == "float":
            try:
                return float(v)
            except OverflowError:
                raise CastError(v)
        if t == "bool" and v in (0, 1):
            return bool(v)
        raise CastError(v)
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            raise CastError(v)
        if t == "float":
            return v
        if t == "int" and v.is_integer():
            return int(v)
        raise CastError(v)
    if isinstance(v, Decimal):
        if t == "int" and v == v.to_integral_value():
            return int(v)
        try:
            return cast_typed(float(v), t)
        except (OverflowError, ValueError):
            raise CastError(v)
    if isinstance(v, datetime):
        if t == "timestamp":
            return to_utc(v)
        raise CastError(v)
    if isinstance(v, date):
        if t == "date":
            return v
        if t == "timestamp":
            return datetime(v.year, v.month, v.day, tzinfo=timezone.utc)
        raise CastError(v)
    return PARSERS[t](to_text(v))


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise UsageError("cannot read schema %s: %s" % (path, e))
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list) or not cols:
        raise UsageError("schema must contain a non-empty 'columns' list")
    names, types = [], []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or "name" not in c:
            raise UsageError("invalid schema column entry: %r" % (c,))
        name = str(c["name"])
        typ = str(c.get("type", "string")).lower()
        if typ not in VALID_TYPES:
            raise UsageError("invalid type %r for column %r" % (typ, name))
        if name in seen:
            raise UsageError("duplicate column %r in schema" % name)
        seen.add(name)
        names.append(name)
        types.append(typ)
    return names, types


_EMPTY = frozenset()


def typed_cands(v):
    """Candidate types for a natively typed (JSON/Parquet) value."""
    if isinstance(v, bool):
        return {"bool"}
    if isinstance(v, int):
        return {"int", "float"}
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return set()
        return {"float"}
    if isinstance(v, str):
        # JSON has native numbers/bools; strings only infer temporal types.
        out = set()
        try:
            parse_timestamp(v, allow_date=False)
            out.add("timestamp")
        except CastError:
            pass
        try:
            parse_date(v)
            out.add("date")
        except CastError:
            pass
        return out
    return set()


def scan_file(src, args, ctx):
    """Return (columns, {col: candidate set}) for one input."""
    null_lit = args.csv_null_literal
    cands = {}
    with Reader(src, args, ctx) as rd:
        if src.fmt == "parquet":
            for name, t in zip(rd.fields, rd.arrow_types):
                if name not in cands:
                    cands[name] = arrow_cands(t)
            return list(rd.fields), cands
        cache = {}
        if rd.fields is not None:
            idx = header_index(rd.fields)
            items = list(idx.items())
            for row in rd:
                n = len(row)
                for name, i in items:
                    if i >= n:
                        continue
                    v = row[i]
                    if v == null_lit or v == "":
                        continue
                    cur = cands.get(name)
                    if cur is not None and not cur:
                        continue
                    c = cache.get(v)
                    if c is None:
                        c = candidate_types(v)
                        if len(cache) < 5000:
                            cache[v] = c
                    if cur is None:
                        cands[name] = set(c)
                    else:
                        cur &= c
            return list(rd.fields), cands
        cols = set()
        for obj in rd:
            for name, v in obj.items():
                cols.add(name)
                if v is None or v == "":
                    continue
                cur = cands.get(name)
                if cur is not None and not cur:
                    continue
                if isinstance(v, str):
                    c = cache.get(v)
                    if c is None:
                        c = typed_cands(v)
                        if len(cache) < 5000:
                            cache[v] = c
                else:
                    c = typed_cands(v)
                if cur is None:
                    cands[name] = set(c)
                else:
                    cur &= c
        return list(cols), cands


# Most specific first, valid for widened candidate sets.
SPECIFIC = ("bool", "date", "int", "timestamp", "float")


def widen(c):
    c = set(c)
    if "int" in c:
        c.add("float")
    if "date" in c:
        c.add("timestamp")
    return c


def most_specific(c):
    for t in SPECIFIC:
        if t in c:
            return t
    return "string"


def combine_infer(cs, loose):
    if loose:
        inter = set(cs[0])
        for c in cs[1:]:
            inter &= c
        return best_type(inter)
    ts = set(best_type(c) for c in cs)
    return ts.pop() if len(ts) == 1 else "string"


def resolve_type(obs, args):
    """obs: list of (tier, candidate set) per file observing the column."""
    if not obs:
        return "string"
    strategy = args.schema_strategy
    if strategy == "union":
        inter = widen(obs[0][1])
        for _, c in obs[1:]:
            inter &= widen(c)
        return most_specific(inter)
    if strategy == "consensus":
        n = len(obs)
        counts = {}
        for _, c in obs:
            for t in widen(c):
                counts[t] = counts.get(t, 0) + 1
        for t in SPECIFIC:
            if counts.get(t, 0) * 2 > n:
                return t
        return "string"
    top = min(t for t, _ in obs)
    cs = [c for t, c in obs if t == top]
    if top < TIER["csv"]:
        # Natively typed sources: reconcile by widening (int+float -> float).
        inter = widen(cs[0])
        for c in cs[1:]:
            inter &= widen(c)
        return most_specific(inter)
    return combine_infer(cs, args.infer == "loose")


def infer_schema(sources, args, ctx):
    all_cols = set()
    obs = {}
    for src in sources:
        cols, cands = scan_file(src, args, ctx)
        all_cols.update(cols)
        tier = TIER[src.fmt]
        for name, c in cands.items():
            obs.setdefault(name, []).append((tier, c))
    names = sorted(all_cols)
    types = [resolve_type(obs.get(n, []), args) for n in names]
    return names, types


# ---------------------------------------------------------------------------
# Sorting keys
# ---------------------------------------------------------------------------

class Desc(object):
    """Wrapper reversing comparison order."""
    __slots__ = ("v",)

    def __init__(self, v):
        self.v = v

    def __lt__(self, other):
        return other.v < self.v

    def __gt__(self, other):
        return other.v > self.v

    def __eq__(self, other):
        return self.v == other.v

    def __le__(self, other):
        return other.v <= self.v

    def __ge__(self, other):
        return other.v >= self.v

    def __reduce__(self):
        return (Desc, (self.v,))


def sortable(val):
    """Convert typed value to (class, comparable) tuple."""
    if isinstance(val, bool):
        return (1, int(val))
    if isinstance(val, (int, float)):
        return (1, val)
    if isinstance(val, datetime):
        return (1, (val.toordinal(),
                    val.hour * 3600 + val.minute * 60 + val.second,
                    val.microsecond))
    if isinstance(val, date):
        return (1, val.toordinal())
    return (2, val)  # strings (incl. keep-string fallbacks)


def build_key(key_vals, desc):
    parts = []
    for v in key_vals:
        if v is None:
            # nulls lowest in asc (first); in desc, nulls last
            parts.append((0,) if not desc else (1,))
        else:
            s = sortable(v)
            parts.append((1, s) if not desc else (0, Desc(s)))
    return tuple(parts)

def estimate_size(out):
    s = 120
    for c in out:
        s += 60 if c is None else 60 + len(c)
    return s * 2


def write_chunk(records, tmpdir, counter):
    path = os.path.join(tmpdir, "chunk_%06d.bin" % counter)
    batch = []
    with open(path, "wb") as f:
        for rec in records:
            batch.append(rec)
            if len(batch) >= BATCH:
                pickle.dump(batch, f, protocol=pickle.HIGHEST_PROTOCOL)
                batch = []
        if batch:
            pickle.dump(batch, f, protocol=pickle.HIGHEST_PROTOCOL)
    return path


BATCH = 256


def read_chunk(path):
    with open(path, "rb", buffering=1 << 16) as f:
        while True:
            try:
                batch = pickle.load(f)
            except EOFError:
                return
            for rec in batch:
                yield rec


def rec_key(rec):
    return rec[0]


def merge_chunks(paths, tmpdir, counter, fan_in=64):
    """Reduce chunk list to at most fan_in files."""
    while len(paths) > fan_in:
        new_paths = []
        for i in range(0, len(paths), fan_in):
            group = paths[i:i + fan_in]
            if len(group) == 1:
                new_paths.append(group[0])
                continue
            counter[0] += 1
            merged = heapq.merge(*[read_chunk(p) for p in group], key=rec_key)
            new_paths.append(write_chunk(merged, tmpdir, counter[0]))
            for p in group:
                os.remove(p)
        paths = new_paths
    return paths


# ---------------------------------------------------------------------------
# Main processing
# ---------------------------------------------------------------------------

def row_stream(sources, names, types, args, ctx):
    """Yield (typed_values, output_cells) per row, in input order."""
    null_lit = args.csv_null_literal
    on_err = args.on_type_error
    ncol = len(names)
    rng = range(ncol)
    for src in sources:
        with Reader(src, args, ctx) as rd:
            textual = rd.textual
            mapping = None
            if rd.fields is not None:
                idx = header_index(rd.fields)
                mapping = [idx.get(n) for n in names]
            for row in rd:
                if mapping is None:
                    vals = [row.get(n) for n in names]
                else:
                    n = len(row)
                    vals = [row[i] if i is not None and i < n else None
                            for i in mapping]
                typed = [None] * ncol
                out = [None] * ncol
                for j in rng:
                    v = vals[j]
                    if v is None:
                        continue
                    t = types[j]
                    try:
                        if isinstance(v, str):
                            if textual and (v == null_lit or v == ""):
                                continue
                            if t == "string":
                                typed[j] = v
                                out[j] = v
                                continue
                            if v.strip() == "":
                                continue
                            tv = PARSERS[t](v)
                        else:
                            tv = cast_typed(v, t)
                    except CastError:
                        if on_err == "fail":
                            raise CastError(
                                "%s:%d: cannot cast %r to %s for column %r"
                                % (src.path, rd.lineno, v, t, names[j]))
                        if on_err == "keep-string":
                            s = to_text(v)
                            typed[j] = s
                            out[j] = s
                        continue
                    typed[j] = tv
                    out[j] = tv if t == "string" else FORMATTERS[t](tv)
                yield typed, out


def open_output(path):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".merge_tmp_", dir=d)
    return os.fdopen(fd, "w", encoding="utf-8", newline=""), tmp


_SAFE = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
                  b"0123456789._-")


def pct_encode(s):
    out = []
    for b in s.encode("utf-8"):
        if b in _SAFE:
            out.append(chr(b))
        else:
            out.append("%%%02X" % b)
    return "".join(out)


def partition_dir(part_names, cells):
    segs = []
    for name, v in zip(part_names, cells):
        if v is None or v == "":
            ev = "_null"
        else:
            ev = pct_encode(v)
        segs.append("%s=%s" % (pct_encode(name), ev))
    return "/".join(segs)


class LineFormatter(object):
    def __init__(self, wkw):
        self.buf = io.StringIO()
        self.w = csv.writer(self.buf, **wkw)

    def line(self, row):
        self.w.writerow(row)
        s = self.buf.getvalue()
        self.buf.seek(0)
        self.buf.truncate()
        return s


def write_partitioned(source, names, args, wkw, by_field):
    """Write the sorted record stream as a directory of part files."""
    null_lit = args.csv_null_literal
    max_rows = args.max_rows_per_file
    max_bytes = args.max_bytes_per_file
    fmt = LineFormatter(wkw)
    header = fmt.line(names).encode("utf-8")

    out_path = os.path.abspath(args.output)
    parent = os.path.dirname(out_path)
    os.makedirs(parent, exist_ok=True)
    tmp_root = tempfile.mkdtemp(prefix="." + os.path.basename(out_path)
                                + ".tmp-", dir=parent)
    state = {"f": None, "dir": None, "idx": 0, "rows": 0, "bytes": 0}

    def close_file():
        if state["f"] is not None:
            f = state["f"]
            state["f"] = None
            f.close()

    def open_file():
        close_file()
        d = state["dir"]
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "part-%05d.csv" % state["idx"])
        state["idx"] += 1
        f = open(path, "wb", buffering=1 << 16)
        state["f"] = f
        f.write(header)
        state["rows"] = 0
        state["bytes"] = len(header)

    try:
        cur_part = None
        for rec, out in source:
            if by_field:
                pdir = rec[0]
                if pdir != cur_part:
                    close_file()
                    cur_part = pdir
                    state["dir"] = os.path.join(tmp_root, *pdir.split("/"))
                    state["idx"] = 0
            elif state["dir"] is None:
                state["dir"] = tmp_root
            data = fmt.line([null_lit if c is None else c
                             for c in out]).encode("utf-8")
            if state["f"] is None:
                open_file()
            elif state["rows"] > 0 and (
                    (max_rows is not None and state["rows"] >= max_rows)
                    or (max_bytes is not None
                        and state["bytes"] + len(data) > max_bytes)):
                open_file()
            state["f"].write(data)
            state["rows"] += 1
            state["bytes"] += len(data)
        if not by_field and state["dir"] is None:
            # No rows: still emit a single header-only part file.
            state["dir"] = tmp_root
            open_file()
        close_file()

        if os.path.isdir(out_path):
            old = tempfile.mkdtemp(prefix="." + os.path.basename(out_path)
                                   + ".old-", dir=parent)
            os.rmdir(old)
            os.rename(out_path, old)
            try:
                os.rename(tmp_root, out_path)
            except OSError:
                os.rename(old, out_path)
                raise
            shutil.rmtree(old, ignore_errors=True)
        else:
            os.rename(tmp_root, out_path)
        tmp_root = None
    finally:
        try:
            close_file()
        except Exception:
            pass
        if tmp_root is not None:
            shutil.rmtree(tmp_root, ignore_errors=True)


def run(args):
    paths = args.inputs
    for p in paths:
        if not os.path.isfile(p):
            raise UsageError("input file not found: %s" % p)
    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        raise UsageError("invalid --key value")

    part_names = []
    if args.partition_by is not None:
        part_names = [k.strip() for k in args.partition_by.split(",")]
        if any(k == "" for k in part_names):
            raise UsageError("invalid --partition-by value")
    partitioned = (args.partition_by is not None
                   or args.max_rows_per_file is not None
                   or args.max_bytes_per_file is not None)
    if partitioned:
        if args.output == "-":
            raise UsageError("--output must be a directory path when "
                             "partitioning options are used")
        if os.path.exists(args.output) and not os.path.isdir(args.output):
            raise UsageError("--output %s exists and is not a directory"
                             % args.output)

    sources = [resolve_source(p, args) for p in paths]

    tmp_parent = args.temp_dir
    if tmp_parent:
        os.makedirs(tmp_parent, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="merge_files_", dir=tmp_parent)
    ctx = {"tmpdir": tmpdir}
    out_tmp = None
    try:
        if args.schema:
            names, types = load_schema(args.schema)
        else:
            names, types = infer_schema(sources, args, ctx)

        part_idx = []
        for k in part_names:
            if k not in names:
                raise KeyColumnError(
                    "partition column %r not present in resolved schema" % k)
            part_idx.append(names.index(k))

        key_idx = []
        for k in keys:
            if k not in names:
                raise KeyColumnError(
                    "key column %r not present in resolved schema" % k)
            key_idx.append(names.index(k))

        desc = args.desc
        budget = max(1, args.memory_limit_mb) * 1024 * 1024 // 4
        budget = max(budget, 256 * 1024)

        chunk_paths = []
        counter = [0]
        buf = []
        used = 0
        seq = 0
        for typed, out in row_stream(sources, names, types, args, ctx):
            key = build_key([typed[i] for i in key_idx], desc)
            if part_idx:
                pdir = partition_dir(part_names, [out[i] for i in part_idx])
                buf.append(((pdir, key, seq), out))
            else:
                buf.append(((key, seq), out))
            seq += 1
            used += estimate_size(out) + 64 * len(key_idx)
            if used >= budget:
                buf.sort(key=rec_key)
                counter[0] += 1
                chunk_paths.append(write_chunk(buf, tmpdir, counter[0]))
                buf = []
                used = 0

        if chunk_paths:
            if buf:
                buf.sort(key=rec_key)
                counter[0] += 1
                chunk_paths.append(write_chunk(buf, tmpdir, counter[0]))
                buf = []
            chunk_paths = merge_chunks(chunk_paths, tmpdir, counter)
            source = heapq.merge(*[read_chunk(p) for p in chunk_paths],
                                 key=rec_key)
        else:
            buf.sort(key=rec_key)
            source = iter(buf)

        null_lit = args.csv_null_literal
        wkw = dict(delimiter=",", quotechar=args.csv_quotechar,
                   lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
        if args.csv_escapechar:
            wkw["escapechar"] = args.csv_escapechar
            wkw["doublequote"] = False
        else:
            wkw["doublequote"] = True
        if partitioned:
            write_partitioned(source, names, args, wkw, bool(part_idx))
            return
        if args.output == "-":
            out_f = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                     newline="", write_through=False)
        else:
            out_f, out_tmp = open_output(args.output)
        try:
            w = csv.writer(out_f, **wkw)
            w.writerow(names)
            for _, out in source:
                w.writerow([null_lit if c is None else c for c in out])
            out_f.flush()
        finally:
            if out_tmp is not None:
                out_f.close()
            else:
                try:
                    out_f.detach()
                except Exception:
                    pass
        if out_tmp is not None:
            os.replace(out_tmp, args.output)
            out_tmp = None
    finally:
        if out_tmp is not None:
            try:
                os.remove(out_tmp)
            except OSError:
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)


def parse_args(argv):
    p = argparse.ArgumentParser(description="Merge and sort tabular files.")
    p.add_argument("--output", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--desc", action="store_true")
    p.add_argument("--schema")
    p.add_argument("--infer", choices=["strict", "loose"], default="strict")
    p.add_argument("--schema-strategy",
                   choices=["authoritative", "consensus", "union"],
                   default="authoritative")
    p.add_argument("--on-type-error",
                   choices=["coerce-null", "fail", "keep-string"],
                   default="coerce-null")
    p.add_argument("--memory-limit-mb", type=int, default=256)
    p.add_argument("--temp-dir")
    p.add_argument("--csv-quotechar", default='"')
    p.add_argument("--csv-escapechar", default=None)
    p.add_argument("--csv-null-literal", default="")
    p.add_argument("--input-format",
                   choices=["auto", "csv", "tsv", "jsonl", "parquet"],
                   default="auto")
    p.add_argument("--compression", choices=["auto", "none", "gzip"],
                   default="auto")
    p.add_argument("--parquet-row-group-bytes", type=int, default=None)
    p.add_argument("--partition-by", default=None)
    p.add_argument("--max-rows-per-file", type=int, default=None)
    p.add_argument("--max-bytes-per-file", type=int, default=None)
    p.add_argument("inputs", nargs="+")
    args = p.parse_args(argv)
    if len(args.csv_quotechar) != 1:
        p.error("--csv-quotechar must be a single character")
    if args.csv_escapechar is not None and len(args.csv_escapechar) != 1:
        p.error("--csv-escapechar must be a single character")
    if args.memory_limit_mb <= 0:
        p.error("--memory-limit-mb must be positive")
    if (args.parquet_row_group_bytes is not None
            and args.parquet_row_group_bytes <= 0):
        p.error("--parquet-row-group-bytes must be positive")
    if args.max_rows_per_file is not None and args.max_rows_per_file <= 0:
        p.error("--max-rows-per-file must be positive")
    if args.max_bytes_per_file is not None and args.max_bytes_per_file <= 0:
        p.error("--max-bytes-per-file must be positive")
    return args


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        run(args)
    except UsageError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    except KeyColumnError as e:
        sys.stderr.write("error: %s\n" % e)
        return 3
    except InputError as e:
        sys.stderr.write("error: %s\n" % e)
        return e.code
    except CastError as e:
        sys.stderr.write("error: type cast failed: %s\n" % e)
        return 1
    except (OSError, csv.Error, UnicodeDecodeError) as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
