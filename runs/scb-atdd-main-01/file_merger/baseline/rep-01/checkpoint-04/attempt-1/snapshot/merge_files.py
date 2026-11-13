#!/usr/bin/env python3
"""Multi-format merger: merges CSV/TSV/JSONL/Parquet inputs, reconciles schemas, external-sorts to CSV."""

import argparse
import csv
import datetime as _dt
import gzip
import heapq
import io
import json
import os
import pickle
import re
import shutil
import signal
import sys
import tempfile
import zlib

TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Priority for inference (highest first)
PRIORITY = ("timestamp", "date", "bool", "int", "float")

UTC = _dt.timezone.utc

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,9}))?)?"
    r"\s*(Z|z|UTC|[+-]\d{2}(?::?\d{2})?)?$"
)
_BOOL_TRUE = {"true", "t", "yes", "y", "1"}
_BOOL_FALSE = {"false", "f", "no", "n", "0"}


class CastError(Exception):
    pass



# ---------------------------------------------------------------- parsing

def parse_int(s):
    t = s.strip()
    if not _INT_RE.match(t):
        raise CastError
    return int(t)


def parse_float(s):
    t = s.strip()
    if not _FLOAT_RE.match(t):
        raise CastError
    v = float(t)
    if v != v or v in (float("inf"), float("-inf")):
        raise CastError
    return v


def parse_bool(s):
    t = s.strip().lower()
    if t in _BOOL_TRUE:
        return True
    if t in _BOOL_FALSE:
        return False
    raise CastError


def parse_date(s):
    m = _DATE_RE.match(s.strip())
    if not m:
        raise CastError
    try:
        return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise CastError


def parse_timestamp(s):
    m = _TS_RE.match(s.strip())
    if not m:
        raise CastError
    y, mo, d, hh, mi, ss, frac, tz = m.groups()
    us = 0
    if frac:
        us = int((frac + "000000")[:6])
    tzinfo = UTC
    if tz and tz.upper() not in ("Z", "UTC"):
        sign = -1 if tz[0] == "-" else 1
        digits = tz[1:].replace(":", "")
        oh = int(digits[:2])
        om = int(digits[2:4]) if len(digits) > 2 else 0
        if oh > 23 or om > 59:
            raise CastError
        tzinfo = _dt.timezone(sign * _dt.timedelta(hours=oh, minutes=om))
    try:
        v = _dt.datetime(int(y), int(mo), int(d), int(hh), int(mi),
                         int(ss) if ss else 0, us, tzinfo=tzinfo)
    except ValueError:
        raise CastError
    return v.astimezone(UTC)


PARSERS = {
    "int": parse_int,
    "float": parse_float,
    "bool": parse_bool,
    "date": parse_date,
    "timestamp": parse_timestamp,
}


def fmt_value(typ, v):
    if typ == "string":
        return v
    if typ == "int":
        return str(v)
    if typ == "float":
        return repr(v)
    if typ == "bool":
        return "true" if v else "false"
    if typ == "date":
        return v.isoformat()
    if typ == "timestamp":
        out = v.strftime("%Y-%m-%dT%H:%M:%S")
        if v.microsecond:
            out += ".%06d" % v.microsecond
        return out + "Z"
    return str(v)


def candidate_types(s):
    """Set of non-string types the value parses as."""
    out = set()
    for t in PRIORITY:
        try:
            PARSERS[t](s)
            out.add(t)
        except CastError:
            pass
    return out


def best_type(cands):
    for t in PRIORITY:
        if t in cands:
            return t
    return "string"

# ---------------------------------------------------------------- sorting

class Desc(object):
    __slots__ = ("k",)

    def __init__(self, k):
        self.k = k

    def __lt__(self, other):
        return other.k < self.k

    def __gt__(self, other):
        return other.k > self.k

    def __eq__(self, other):
        return self.k == other.k

    def __le__(self, other):
        return other.k <= self.k

    def __ge__(self, other):
        return other.k >= self.k


def iter_run(path):
    with open(path, "rb") as f:
        while True:
            try:
                batch = pickle.load(f)
            except EOFError:
                return
            for rec in batch:
                yield rec


def write_run(records, tmpdir, counter):
    path = os.path.join(tmpdir, "run_%06d.bin" % counter)
    with open(path, "wb") as f:
        for i in range(0, len(records), 256):
            pickle.dump(records[i:i + 256], f, protocol=pickle.HIGHEST_PROTOCOL)
    return path


# ---------------------------------------------------------------- errors

EXIT_GENERIC = 1
EXIT_USAGE = 2      # bad arguments, missing files, undetectable format
EXIT_SCHEMA = 3     # schema / key problems
EXIT_CAST = 4       # cast failure with --on-type-error=fail
EXIT_DATA = 5       # malformed input data / compression mismatch
EXIT_NESTED = 6     # nested structures in JSONL / Parquet


class FatalError(Exception):
    def __init__(self, msg, code=EXIT_GENERIC, raw=False):
        Exception.__init__(self, msg)
        self.code = code
        self.raw = raw


# ---------------------------------------------------------------- typed values

_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1


def _is_decimal(v):
    return type(v).__name__ == "Decimal"


def typed_to_str(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, _dt.datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=UTC)
        return fmt_value("timestamp", v.astimezone(UTC))
    if isinstance(v, _dt.date):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    if isinstance(v, (dict, list, tuple)):
        return generic_json(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def cast_typed(v, t):
    """Cast an already-typed (JSONL/Parquet) value to type t; return python value."""
    if isinstance(v, str):
        if t == "string":
            return v
        return PARSERS[t](v)
    if isinstance(v, (dict, list, tuple)):
        raise CastError
    if t == "string":
        return typed_to_str(v)
    if t == "int":
        if isinstance(v, bool):
            raise CastError
        if isinstance(v, int):
            return v
        if isinstance(v, float):
            if v == v and v not in (float("inf"), float("-inf")) and v.is_integer():
                return int(v)
            raise CastError
        if _is_decimal(v):
            try:
                if v == v.to_integral_value():
                    return int(v)
            except Exception:
                pass
        raise CastError
    if t == "float":
        if isinstance(v, bool):
            raise CastError
        if isinstance(v, (int, float)) or _is_decimal(v):
            try:
                f = float(v)
            except (OverflowError, ValueError):
                raise CastError
            if f != f or f in (float("inf"), float("-inf")):
                raise CastError
            return f
        raise CastError
    if t == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, int) and v in (0, 1):
            return bool(v)
        raise CastError
    if t == "date":
        if isinstance(v, _dt.datetime):
            raise CastError
        if isinstance(v, _dt.date):
            return v
        raise CastError
    if t == "timestamp":
        if isinstance(v, _dt.datetime):
            if v.tzinfo is None:
                v = v.replace(tzinfo=UTC)
            return v.astimezone(UTC)
        if isinstance(v, _dt.date):
            return _dt.datetime(v.year, v.month, v.day, tzinfo=UTC)
        raise CastError
    raise CastError


def typed_candidates(v):
    """Candidate types for a typed JSON value (None => no observation)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return {"bool"}
    if isinstance(v, int):
        return {"int", "float"}
    if isinstance(v, float):
        return {"float"}
    if isinstance(v, str):
        # JSON strings stay strings unless they are temporal values
        return candidate_types(v) & {"date", "timestamp"}
    return set()


# ---------------------------------------------------------------- sources

EXT_FORMATS = {
    ".csv": "csv",
    ".tsv": "tsv",
    ".jsonl": "jsonl",
    ".ndjson": "jsonl",
    ".parquet": "parquet",
}


class Source(object):
    def __init__(self, path, fmt, gz, order):
        self.path = path
        self.fmt = fmt
        self.gz = gz
        self.order = order
        self.local_path = path  # for parquet (possibly decompressed copy)

    @property
    def typed(self):
        return self.fmt in ("jsonl", "parquet")


def _read_magic(path, n=4):
    try:
        with open(path, "rb") as f:
            return f.read(n)
    except OSError as e:
        raise FatalError("cannot read %s: %s" % (path, e), EXIT_USAGE)


def detect_source(path, args, order):
    lower = os.path.basename(path).lower()
    has_gz_ext = lower.endswith(".gz")
    base = lower[:-3] if has_gz_ext else lower
    magic = _read_magic(path)
    is_gz_magic = magic[:2] == b"\x1f\x8b"

    if args.compression == "gzip":
        gz = True
    elif args.compression == "none":
        gz = False
    else:
        gz = has_gz_ext
    if gz and not is_gz_magic:
        raise FatalError("%s: expected gzip-compressed data but file is not gzip" % path,
                         EXIT_DATA)
    if not gz and is_gz_magic:
        raise FatalError("%s: file is gzip-compressed but compression is 'none'" % path,
                         EXIT_DATA)

    if args.input_format != "auto":
        fmt = args.input_format
    else:
        fmt = None
        for ext, f in EXT_FORMATS.items():
            if base.endswith(ext):
                fmt = f
                break
        if fmt is None:
            head = magic
            if gz:
                try:
                    with gzip.open(path, "rb") as g:
                        head = g.read(4)
                except (OSError, EOFError, zlib.error):
                    raise FatalError("%s: invalid gzip data" % path, EXIT_DATA)
            if head == b"PAR1":
                fmt = "parquet"
            else:
                raise FatalError("cannot determine input format of %s" % path, EXIT_USAGE)
    return Source(path, fmt, gz, order)


def open_text(src):
    if src.gz:
        return gzip.open(src.path, "rt", encoding="utf-8-sig", newline="")
    return open(src.path, "r", encoding="utf-8-sig", newline="")


def make_reader(f, args):
    kw = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True,
          "strict": False}
    if args.csv_escapechar:
        kw["escapechar"] = args.csv_escapechar
    return csv.reader(f, **kw)


def _data_errors():
    return (UnicodeDecodeError, EOFError, zlib.error, csv.Error, OSError)


def iter_tsv(f, path):
    lineno = 0
    for line in f:
        lineno += 1
        if line.endswith("\n"):
            line = line[:-1]
        if line.endswith("\r"):
            line = line[:-1]
        yield lineno, line


class TabularReader(object):
    """Iterates (lineno, header, row) for CSV/TSV sources."""

    def __init__(self, src, args):
        self.src = src
        self.args = args

    def __iter__(self):
        src = self.src
        with open_text(src) as f:
            if src.fmt == "csv":
                r = make_reader(f, self.args)
                try:
                    header = next(r)
                except StopIteration:
                    return
                yield 1, header, None
                for row in r:
                    if not row:
                        continue
                    yield r.line_num, header, row
            else:
                it = iter_tsv(f, src.path)
                header = None
                for lineno, line in it:
                    if header is None:
                        if line == "":
                            continue
                        header = line.split("\t")
                        yield lineno, header, None
                        continue
                    if line == "":
                        continue
                    row = line.split("\t")
                    if len(row) > len(header):
                        raise FatalError(
                            "%s:%d: literal tab inside field (expected %d fields, got %d)"
                            % (src.path, lineno, len(header), len(row)), EXIT_DATA)
                    yield lineno, header, row


NESTED_MSG = "ERR 6 nested structure requires provided --schema"


def iter_jsonl(src, allow_nested=True):
    with open_text(src) as f:
        lineno = 0
        for line in f:
            lineno += 1
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError as e:
                raise FatalError("%s:%d: invalid JSON: %s" % (src.path, lineno, e), EXIT_DATA)
            if not isinstance(obj, dict):
                raise FatalError("%s:%d: JSON line is not an object" % (src.path, lineno),
                                 EXIT_DATA)
            for k, v in obj.items():
                if isinstance(v, (dict, list)):
                    if not allow_nested:
                        raise FatalError(NESTED_MSG, EXIT_NESTED, raw=True)
                    continue
                if isinstance(v, int) and not isinstance(v, bool) and \
                        not (_INT64_MIN <= v <= _INT64_MAX):
                    obj[k] = float(v)
            yield lineno, obj


# ---- parquet

_pa = None
_pq = None


def _arrow():
    global _pa, _pq
    if _pa is None:
        try:
            import pyarrow
            import pyarrow.parquet
        except ImportError:
            raise FatalError("pyarrow is required to read Parquet files", EXIT_GENERIC)
        _pa = pyarrow
        _pq = pyarrow.parquet
    return _pa, _pq


def _arrow_type_name(t):
    pa, _ = _arrow()
    at = pa.types
    if at.is_dictionary(t):
        return _arrow_type_name(t.value_type)
    if at.is_null(t):
        return None
    if at.is_boolean(t):
        return "bool"
    if at.is_integer(t):
        return "int"
    if at.is_floating(t) or at.is_decimal(t):
        return "float"
    if at.is_date(t):
        return "date"
    if at.is_timestamp(t):
        return "timestamp"
    return "string"


def _arrow_is_nested(t):
    pa, _ = _arrow()
    at = pa.types
    if at.is_dictionary(t):
        return _arrow_is_nested(t.value_type)
    return at.is_nested(t) or at.is_union(t) or \
        (hasattr(at, "is_map") and at.is_map(t))


def _arrow_converter(t):
    """Return a function converting to_pylist() output of type t to plain JSON-like data."""
    pa, _ = _arrow()
    at = pa.types
    if at.is_dictionary(t):
        return _arrow_converter(t.value_type)
    if hasattr(at, "is_map") and at.is_map(t):
        kc = _arrow_converter(t.key_type)
        vc = _arrow_converter(t.item_type)

        def conv_map(v):
            if v is None:
                return None
            if isinstance(v, dict):
                return {typed_to_str(kc(k)): vc(x) for k, x in v.items()}
            return {typed_to_str(kc(k)): vc(x) for k, x in v}
        return conv_map
    if at.is_struct(t):
        subs = [(t.field(i).name, _arrow_converter(t.field(i).type))
                for i in range(t.num_fields)]

        def conv_struct(v):
            if v is None:
                return None
            return {n: c(v.get(n)) for n, c in subs}
        return conv_struct
    if at.is_list(t) or at.is_large_list(t) or at.is_fixed_size_list(t) or \
            (hasattr(at, "is_list_view") and (at.is_list_view(t) or at.is_large_list_view(t))):
        ec = _arrow_converter(t.value_type)

        def conv_list(v):
            if v is None:
                return None
            return [ec(x) for x in v]
        return conv_list
    return lambda v: v


def prepare_parquet(src, tmpdir, allow_nested=False):
    if src.gz:
        local = os.path.join(tmpdir, "pq_%04d.parquet" % src.order)
        try:
            with gzip.open(src.path, "rb") as g, open(local, "wb") as o:
                shutil.copyfileobj(g, o, 1 << 20)
        except (OSError, EOFError, zlib.error) as e:
            raise FatalError("%s: invalid gzip data: %s" % (src.path, e), EXIT_DATA)
        src.local_path = local
    _, pq = _arrow()
    try:
        pf = pq.ParquetFile(src.local_path)
    except Exception as e:
        raise FatalError("%s: cannot read Parquet file: %s" % (src.path, e), EXIT_DATA)
    schema = pf.schema_arrow
    for field in schema:
        if _arrow_is_nested(field.type) and not allow_nested:
            raise FatalError(NESTED_MSG, EXIT_NESTED, raw=True)
    src.pq_fields = [(field.name, field.type) for field in schema]
    return pf


def parquet_columns(src):
    seen = {}
    for name, t in src.pq_fields:
        if name not in seen:
            seen[name] = _arrow_type_name(t)
    return seen


def iter_parquet_rows(src, col_names, args):
    """Yield (rowno, list-of-values aligned to col_names)."""
    pa, pq = _arrow()
    try:
        pf = pq.ParquetFile(src.local_path, pre_buffer=False, buffer_size=1 << 20)
    except Exception as e:
        raise FatalError("%s: cannot read Parquet file: %s" % (src.path, e), EXIT_DATA)
    present = {}
    for i, (name, _) in enumerate(src.pq_fields):
        present.setdefault(name, i)
    wanted = [n for n in col_names if n in present]
    ncols_all = max(1, len(src.pq_fields))
    rg_bytes = args.parquet_row_group_bytes
    if not rg_bytes or rg_bytes <= 0:
        rg_bytes = max(256 << 10, min(4 << 20, args.memory_limit_mb * (1 << 20) // 64))
    batch_rows = int(max(64, min(65536, rg_bytes // (ncols_all * 64))))
    rowno = 0
    if not wanted:
        md = pf.metadata
        for _ in range(md.num_rows):
            rowno += 1
            yield rowno, [None] * len(col_names)
        return
    pos = {n: j for j, n in enumerate(col_names)}
    try:
        for rg in range(pf.num_row_groups):
            for batch in pf.iter_batches(batch_size=batch_rows, row_groups=[rg],
                                         columns=wanted, use_threads=False):
                cols = []
                for i, name in enumerate(batch.schema.names):
                    arr = batch.column(i)
                    t = arr.type
                    if pa.types.is_dictionary(t):
                        arr = arr.dictionary_decode()
                        t = arr.type
                    if pa.types.is_timestamp(t) and t.unit == "ns":
                        arr = arr.cast(pa.timestamp("us", tz=t.tz), safe=False)
                    elif pa.types.is_time(t) and getattr(t, "unit", "") == "ns":
                        arr = arr.cast(pa.time64("us"), safe=False)
                    elif pa.types.is_duration(t) and t.unit == "ns":
                        arr = arr.cast(pa.duration("us"), safe=False)
                    vals = arr.to_pylist()
                    if _arrow_is_nested(t):
                        conv = _arrow_converter(t)
                        vals = [conv(x) for x in vals]
                    cols.append((pos[name], vals))
                n = batch.num_rows
                ncol = len(col_names)
                for r in range(n):
                    row = [None] * ncol
                    for j, vals in cols:
                        row[j] = vals[r]
                    rowno += 1
                    yield rowno, row
    except FatalError:
        raise
    except Exception as e:
        raise FatalError("%s: error reading Parquet data: %s" % (src.path, e), EXIT_DATA)


# ---------------------------------------------------------------- nested types
#
# Type representation:
#   primitive: one of TYPES (str)
#   "json": any JSON value
#   ("struct", ((name, T), ...)), ("array", T), ("map", T)   (map keys are strings)

BUILTIN_ALIASES = {
    "integer": "int", "long": "int", "double": "float", "number": "float",
    "boolean": "bool", "datetime": "timestamp", "timestamptz": "timestamp",
    "text": "string", "varchar": "string",
}


def is_nested(t):
    return isinstance(t, tuple) or t == "json"


def type_str(t):
    if isinstance(t, str):
        return t
    kind = t[0]
    if kind == "struct":
        return "struct<%s>" % ",".join("%s:%s" % (n, type_str(ft)) for n, ft in t[1])
    if kind == "array":
        return "array<%s>" % type_str(t[1])
    return "map<string,%s>" % type_str(t[1])


def _split_top(s):
    parts, depth, cur = [], 0, []
    for ch in s:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return [p.strip() for p in parts]


class TypeResolver(object):
    def __init__(self, user_aliases=None):
        self.user = dict(user_aliases or {})

    def _bad(self, spec):
        raise FatalError("unknown type %s" % json.dumps(spec, sort_keys=True), EXIT_SCHEMA)

    def resolve(self, spec, stack=()):
        if isinstance(spec, str):
            return self._resolve_str(spec, stack)
        if isinstance(spec, dict):
            return self._resolve_dict(spec, stack)
        self._bad(spec)

    def _resolve_str(self, spec, stack):
        s = spec.strip().lower()
        m = re.match(r"^([a-z_][a-z0-9_]*)\s*<(.*)>$", s, re.S)
        if m:
            base, inner = m.group(1), m.group(2)
            args = _split_top(inner)
            base = self._alias_base(base, stack)
            if base in ("array", "list") and len(args) == 1:
                return ("array", self.resolve(args[0], stack))
            if base == "map" and len(args) == 2:
                if self.resolve(args[0], stack) != "string":
                    raise FatalError("map key type must be string: %s" % spec, EXIT_SCHEMA)
                return ("map", self.resolve(args[1], stack))
            if base == "struct":
                fields = []
                for a in args:
                    if not a:
                        continue
                    if ":" not in a:
                        self._bad(spec)
                    n, ft = a.split(":", 1)
                    fields.append({"name": n.strip(), "type": ft.strip()})
                return self._struct(fields, stack)
            self._bad(spec)
        if s in TYPES or s == "json":
            return s
        if s in self.user:
            if s in stack:
                raise FatalError("type alias cycle detected involving %r" % s, EXIT_USAGE)
            return self.resolve(self.user[s], stack + (s,))
        if s in BUILTIN_ALIASES:
            return BUILTIN_ALIASES[s]
        self._bad(spec)

    def _alias_base(self, base, stack):
        # allow aliases that name a container kind (e.g. "list" -> "array")
        seen = set(stack)
        while base not in ("array", "list", "map", "struct") and base in self.user:
            if base in seen:
                raise FatalError("type alias cycle detected involving %r" % base, EXIT_USAGE)
            seen.add(base)
            v = self.user[base]
            if not isinstance(v, str):
                break
            base = v.strip().lower()
        return base

    def _struct(self, fields, stack):
        if isinstance(fields, dict) and "fields" in fields:
            fields = fields["fields"]
        if not isinstance(fields, list):
            raise FatalError("struct type requires a 'fields' list", EXIT_SCHEMA)
        out, seen = [], set()
        for f in fields:
            if not isinstance(f, dict) or "name" not in f:
                raise FatalError("invalid struct field entry: %r" % (f,), EXIT_SCHEMA)
            n = str(f["name"])
            if n in seen:
                raise FatalError("duplicate field %r in struct" % n, EXIT_SCHEMA)
            seen.add(n)
            out.append((n, self.resolve(f.get("type", "string"), stack)))
        return ("struct", tuple(out))

    def _resolve_dict(self, spec, stack):
        if len(spec) != 1:
            if "type" in spec:
                return self.resolve(spec["type"], stack)
            self._bad(spec)
        k, v = next(iter(spec.items()))
        k = str(k).strip().lower()
        if k == "struct":
            return self._struct(v, stack)
        if k in ("array", "list"):
            if isinstance(v, dict) and "element" in v:
                v = v["element"]
            elif isinstance(v, dict) and "items" in v:
                v = v["items"]
            return ("array", self.resolve(v, stack))
        if k == "map":
            if not isinstance(v, dict) or "value" not in v:
                raise FatalError("map type requires a 'value' type", EXIT_SCHEMA)
            if self.resolve(v.get("key", "string"), stack) != "string":
                raise FatalError("map key type must be string", EXIT_SCHEMA)
            return ("map", self.resolve(v["value"], stack))
        if k == "type":
            return self.resolve(v, stack)
        self._bad(spec)


def load_aliases(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise FatalError("cannot read type alias file %s: %s" % (path, e), EXIT_USAGE)
    al = data.get("aliases") if isinstance(data, dict) else None
    if al is None and isinstance(data, dict):
        al = data
    if not isinstance(al, dict):
        raise FatalError("type alias file must contain an 'aliases' object", EXIT_USAGE)
    out = {}
    for k, v in al.items():
        if not isinstance(v, (str, dict)):
            raise FatalError("invalid alias target for %r" % k, EXIT_USAGE)
        out[str(k).strip().lower()] = v
    # eagerly validate all aliases (cycles -> exit 2)
    r = TypeResolver(out)
    for k in out:
        r.resolve(k)
    return out


class KeptStr(str):
    """A value kept as its original string after a failed cast (keep-string)."""
    __slots__ = ()


def _json_str(s):
    return json.dumps(s, ensure_ascii=False)


def _finite(f):
    return f == f and f not in (float("inf"), float("-inf"))


def generic_json(v):
    """Canonical JSON text for an arbitrary (json-typed) value."""
    if v is None:
        return "null"
    if isinstance(v, str):
        return _json_str(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v) if _finite(v) else "null"
    if isinstance(v, dict):
        items = sorted((str(k), x) for k, x in v.items())
        return "{" + ",".join(_json_str(k) + ":" + generic_json(x) for k, x in items) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(generic_json(x) for x in v) + "]"
    if _is_decimal(v):
        try:
            f = float(v)
            if _finite(f):
                return repr(f)
        except (OverflowError, ValueError):
            pass
        return "null"
    return _json_str(typed_to_str(v))


def nested_json(v, t):
    """Canonical JSON text for a casted value of type t."""
    if v is None:
        return "null"
    if isinstance(v, KeptStr):
        return _json_str(str(v))
    if t == "json":
        return generic_json(v)
    if isinstance(t, tuple):
        kind = t[0]
        if kind == "struct":
            return "{" + ",".join(_json_str(n) + ":" + nested_json(v.get(n), ft)
                                  for n, ft in t[1]) + "}"
        if kind == "array":
            et = t[1]
            return "[" + ",".join(nested_json(x, et) for x in v) + "]"
        vt = t[1]
        return "{" + ",".join(_json_str(k) + ":" + nested_json(v[k], vt)
                              for k in sorted(v)) + "}"
    if t == "string":
        return _json_str(v)
    if t in ("int", "float", "bool"):
        return fmt_value(t, v)
    return _json_str(fmt_value(t, v))


def _stringify(v):
    if isinstance(v, str):
        return v
    if isinstance(v, (dict, list, tuple)):
        return generic_json(v)
    return typed_to_str(v)


class CastCtx(object):
    __slots__ = ("on_err", "path", "lineno")

    def __init__(self, on_err, path, lineno):
        self.on_err = on_err
        self.path = path
        self.lineno = lineno


def _cast_fail(v, t, fpath, ctx):
    sv = _stringify(v)
    if ctx.on_err == "fail":
        raise FatalError('ERR 4 cannot cast %s to %s in field %s (file=%s line=%s)'
                         % (_json_str(sv), type_str(t), _json_str(fpath), ctx.path,
                            ctx.lineno), EXIT_CAST, raw=True)
    if ctx.on_err == "keep-string":
        return KeptStr(sv)
    return None


def cast_nested(v, t, fpath, ctx):
    """Recursively cast a JSON-like value v to type t."""
    if v is None:
        return None
    if t == "json":
        return v
    if isinstance(t, tuple):
        kind = t[0]
        if kind == "struct":
            if not isinstance(v, dict):
                return _cast_fail(v, t, fpath, ctx)
            return {n: cast_nested(v.get(n), ft, "%s.%s" % (fpath, n), ctx)
                    for n, ft in t[1]}
        if kind == "array":
            if not isinstance(v, (list, tuple)):
                return _cast_fail(v, t, fpath, ctx)
            et = t[1]
            return [cast_nested(x, et, "%s.%d" % (fpath, i), ctx) for i, x in enumerate(v)]
        if not isinstance(v, dict):
            return _cast_fail(v, t, fpath, ctx)
        vt = t[1]
        return {str(k): cast_nested(x, vt, "%s[%s]" % (fpath, _json_str(str(k))), ctx)
                for k, x in v.items()}
    if isinstance(v, (dict, list, tuple)):
        return _cast_fail(v, t, fpath, ctx)
    try:
        return cast_typed(v, t)
    except CastError:
        return _cast_fail(v, t, fpath, ctx)


# ---- field paths

def parse_field_path(p):
    """Parse 'a.b.0["k"]' into a list of (kind, value) segments."""
    segs = []
    i, n = 0, len(p)
    cur = []

    def flush(required):
        tok = "".join(cur)
        del cur[:]
        if tok == "":
            if required:
                raise FatalError("invalid field path %r" % p, EXIT_SCHEMA)
            return
        segs.append(("name", tok))

    expect_name = True
    while i < n:
        ch = p[i]
        if ch == ".":
            flush(expect_name)
            expect_name = True
            i += 1
        elif ch == "[":
            flush(expect_name and not segs and not cur)
            expect_name = False
            j = i + 1
            if j < n and p[j] in "\"'":
                q = p[j]
                k = j + 1
                buf = []
                while k < n and p[k] != q:
                    if p[k] == "\\" and k + 1 < n:
                        k += 1
                    buf.append(p[k])
                    k += 1
                if k >= n or k + 1 >= n or p[k + 1] != "]":
                    raise FatalError("invalid field path %r" % p, EXIT_SCHEMA)
                if q == '"':
                    try:
                        key = json.loads(p[j:k + 1])
                    except ValueError:
                        key = "".join(buf)
                else:
                    key = "".join(buf)
                segs.append(("key", key))
                i = k + 2
            else:
                k = p.find("]", j)
                if k < 0:
                    raise FatalError("invalid field path %r" % p, EXIT_SCHEMA)
                segs.append(("idx", p[j:k].strip()))
                i = k + 1
            if i < n and p[i] not in ".[":
                raise FatalError("invalid field path %r" % p, EXIT_SCHEMA)
            if i < n and p[i] == ".":
                i += 1
                expect_name = True
                if i >= n:
                    raise FatalError("invalid field path %r" % p, EXIT_SCHEMA)
        else:
            cur.append(ch)
            expect_name = False
            i += 1
    if cur or expect_name:
        flush(True)
    if not segs or segs[0][0] != "name":
        raise FatalError("invalid field path %r" % p, EXIT_SCHEMA)
    return segs


class FieldRef(object):
    """A resolved key/partition path: top-level column position + nested steps."""
    __slots__ = ("path", "pos", "steps", "type")

    def __init__(self, path, pos, steps, typ):
        self.path = path
        self.pos = pos
        self.steps = steps
        self.type = typ


def resolve_field(path, name_to_pos, col_types, what):
    if path in name_to_pos:
        pos = name_to_pos[path]
        steps = []
    else:
        segs = parse_field_path(path)
        if segs[0][1] not in name_to_pos:
            raise FatalError("%s column %r not present in schema" % (what, path), EXIT_SCHEMA)
        pos = name_to_pos[segs[0][1]]
        steps = segs[1:]
    t = col_types[pos]
    not_prim = FatalError('ERR 3 %s column %s does not resolve to a primitive'
                          % (what, _json_str(path)), EXIT_SCHEMA, raw=True)
    out = []
    for kind, val in steps:
        if not isinstance(t, tuple):
            if t == "json":
                raise not_prim
            raise FatalError("%s column %r not present in schema" % (what, path), EXIT_SCHEMA)
        tk = t[0]
        if tk == "struct":
            if kind == "idx":
                raise FatalError("%s column %r: cannot index a struct" % (what, path),
                                 EXIT_SCHEMA)
            fmap = dict(t[1])
            if val not in fmap:
                raise FatalError("%s column %r not present in schema" % (what, path),
                                 EXIT_SCHEMA)
            out.append(("f", val))
            t = fmap[val]
        elif tk == "array":
            if kind == "key" or not re.match(r"^\d+$", val):
                raise FatalError("%s column %r: array index must be a non-negative integer"
                                 % (what, path), EXIT_SCHEMA)
            out.append(("i", int(val)))
            t = t[1]
        else:
            out.append(("k", val))
            t = t[1]
    if is_nested(t):
        raise not_prim
    return FieldRef(path, pos, out, t)


def extract_ref(val, ref):
    """Walk a casted nested value along ref.steps; return leaf or None."""
    for kind, s in ref.steps:
        if val is None or isinstance(val, KeptStr):
            return None
        if kind == "i":
            if not isinstance(val, list) or s >= len(val):
                return None
            val = val[s]
        else:
            if not isinstance(val, dict):
                return None
            val = val.get(s)
    return val


# ---------------------------------------------------------------- schema

def load_schema(path, resolver):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise FatalError("cannot read schema %s: %s" % (path, e), EXIT_SCHEMA)
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list):
        raise FatalError("schema must contain a 'columns' list", EXIT_SCHEMA)
    out = []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or "name" not in c:
            raise FatalError("invalid schema column entry: %r" % (c,), EXIT_SCHEMA)
        name = str(c["name"])
        typ = resolver.resolve(c.get("type", "string"))
        if name in seen:
            raise FatalError("duplicate column %r in schema" % name, EXIT_SCHEMA)
        seen.add(name)
        out.append((name, typ))
    return out


_PARQUET_CANDS = {
    "int": {"int", "float"},
    "float": {"float"},
    "bool": {"bool"},
    "date": {"date"},
    "timestamp": {"timestamp"},
    "string": set(),
}


def _raw_missing(v, null_lit, loose):
    if v is None or v == "" or v == null_lit:
        return True
    return loose and v.strip() == ""


def scan_source(src, args):
    """Return (names in order of appearance, dict name -> candidate set or None)."""
    loose = args.infer == "loose"
    null_lit = args.csv_null_literal
    if src.fmt == "parquet":
        cols = parquet_columns(src)
        return list(cols), {n: (None if t is None else set(_PARQUET_CANDS[t]))
                            for n, t in cols.items()}
    if src.fmt == "jsonl":
        cands = {}
        names = []
        for _, obj in iter_jsonl(src, allow_nested=False):
            for k, v in obj.items():
                if k not in cands:
                    cands[k] = None
                    names.append(k)
                cur = cands[k]
                if cur is not None and not cur:
                    continue
                c = typed_candidates(v)
                if c is None:
                    continue
                cands[k] = c if cur is None else (cur & c)
        return names, cands
    cands = {}
    names = []
    items = []
    is_str = {}
    for _, header, row in TabularReader(src, args):
        if row is None:
            names = list(header)
            idx = {}
            for i, h in enumerate(header):
                idx.setdefault(h, i)
            cands = {h: None for h in idx}
            is_str = {h: False for h in idx}
            items = list(idx.items())
            continue
        rl = len(row)
        for h, i in items:
            if is_str[h] or i >= rl:
                continue
            v = row[i]
            if _raw_missing(v, null_lit, loose):
                continue
            c = candidate_types(v)
            cur = cands[h]
            cur = c if cur is None else (cur & c)
            cands[h] = cur
            if not cur:
                is_str[h] = True
    return names, cands


def _intersect_type(cand_list):
    total = None
    for c in cand_list:
        total = set(c) if total is None else (total & c)
    return "string" if total is None else best_type(total)


def infer_schema(sources, args):
    names = set()
    per_file = []  # (src, cands dict)
    for src in sources:
        n, c = scan_source(src, args)
        names.update(n)
        per_file.append((src, c))

    strategy = args.schema_strategy
    loose = args.infer == "loose"
    schema = []
    for name in sorted(names):
        obs = [(src, fc[name]) for src, fc in per_file
               if fc.get(name) is not None]
        if not obs:
            schema.append((name, "string"))
            continue
        if strategy == "union":
            typ = _intersect_type([c for _, c in obs])
        elif strategy == "consensus":
            votes = {}
            for _, c in obs:
                t = best_type(c)
                votes[t] = votes.get(t, 0) + 1
            top = max(votes.values())
            winners = [t for t, v in votes.items() if v == top]
            if len(winners) == 1:
                typ = winners[0]
            else:
                tied = [c for _, c in obs if best_type(c) in winners]
                typ = _intersect_type(tied)
        else:  # authoritative
            typed = [(0 if s.fmt == "parquet" else 1, s.order, c)
                     for s, c in obs if s.typed]
            if typed:
                typed.sort(key=lambda x: (x[0], x[1]))
                typ = best_type(typed[0][2])
            elif loose:
                typ = _intersect_type([c for _, c in obs])
            else:
                types = set(best_type(c) for _, c in obs)
                typ = types.pop() if len(types) == 1 else "string"
        schema.append((name, typ))
    return schema


# ---------------------------------------------------------------- rows

def iter_source_rows(src, col_names, args):
    """Yield (lineno, values aligned to col_names) for any source."""
    if src.fmt == "parquet":
        for item in iter_parquet_rows(src, col_names, args):
            yield item
        return
    if src.fmt == "jsonl":
        for lineno, obj in iter_jsonl(src):
            yield lineno, [obj.get(n) for n in col_names]
        return
    srcidx = None
    for lineno, header, row in TabularReader(src, args):
        if row is None:
            hidx = {}
            for i, h in enumerate(header):
                hidx.setdefault(h, i)
            srcidx = [hidx.get(n) for n in col_names]
            continue
        rl = len(row)
        yield lineno, [row[si] if si is not None and si < rl else None for si in srcidx]


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description="Merge and sort CSV/TSV/JSONL/Parquet files.")
    ap.add_argument("--output", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--desc", action="store_true")
    ap.add_argument("--schema")
    ap.add_argument("--type-alias-file", default=None)
    ap.add_argument("--infer", choices=["strict", "loose"], default="strict")
    ap.add_argument("--schema-strategy", choices=["authoritative", "consensus", "union"],
                    default="authoritative")
    ap.add_argument("--on-type-error", choices=["coerce-null", "fail", "keep-string"],
                    default="coerce-null")
    ap.add_argument("--memory-limit-mb", type=int, default=256)
    ap.add_argument("--temp-dir")
    ap.add_argument("--csv-quotechar", default='"')
    ap.add_argument("--csv-escapechar", default=None)
    ap.add_argument("--csv-null-literal", default="")
    ap.add_argument("--input-format", choices=["auto", "csv", "tsv", "jsonl", "parquet"],
                    default="auto")
    ap.add_argument("--compression", choices=["auto", "none", "gzip"], default="auto")
    ap.add_argument("--parquet-row-group-bytes", type=int, default=None)
    ap.add_argument("--partition-by", default=None)
    ap.add_argument("--max-rows-per-file", type=int, default=None)
    ap.add_argument("--max-bytes-per-file", type=int, default=None)
    ap.add_argument("inputs", nargs="+")
    args = ap.parse_args(argv)

    if len(args.csv_quotechar) != 1:
        raise FatalError("--csv-quotechar must be a single character", EXIT_USAGE)
    if args.csv_escapechar is not None:
        if args.csv_escapechar == "":
            args.csv_escapechar = None
        elif len(args.csv_escapechar) != 1:
            raise FatalError("--csv-escapechar must be a single character", EXIT_USAGE)
    if args.memory_limit_mb is not None and args.memory_limit_mb <= 0:
        raise FatalError("--memory-limit-mb must be positive", EXIT_USAGE)
    if args.parquet_row_group_bytes is not None and args.parquet_row_group_bytes <= 0:
        raise FatalError("--parquet-row-group-bytes must be positive", EXIT_USAGE)

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        raise FatalError("invalid --key value", EXIT_USAGE)

    part_cols = []
    if args.partition_by is not None:
        part_cols = [c.strip() for c in args.partition_by.split(",")]
        if not part_cols or any(c == "" for c in part_cols):
            raise FatalError("invalid --partition-by value", EXIT_USAGE)
    if args.max_rows_per_file is not None and args.max_rows_per_file <= 0:
        raise FatalError("--max-rows-per-file must be positive", EXIT_USAGE)
    if args.max_bytes_per_file is not None and args.max_bytes_per_file <= 0:
        raise FatalError("--max-bytes-per-file must be positive", EXIT_USAGE)
    partitioned = bool(part_cols) or args.max_rows_per_file is not None or \
        args.max_bytes_per_file is not None
    if partitioned:
        if args.output == "-":
            raise FatalError("--output must be a directory when partitioning is enabled",
                             EXIT_USAGE)
        if os.path.exists(args.output) and not os.path.isdir(args.output):
            raise FatalError("--output %s exists and is not a directory" % args.output,
                             EXIT_USAGE)

    for p in args.inputs:
        if not os.path.isfile(p):
            raise FatalError("input file not found: %s" % p, EXIT_USAGE)

    aliases = load_aliases(args.type_alias_file) if args.type_alias_file else {}
    schema = load_schema(args.schema, TypeResolver(aliases)) if args.schema else None
    sources = [detect_source(p, args, i) for i, p in enumerate(args.inputs)]

    tmp_parent = args.temp_dir
    if tmp_parent:
        try:
            os.makedirs(tmp_parent, exist_ok=True)
        except OSError as e:
            raise FatalError("cannot create temp dir %s: %s" % (tmp_parent, e), EXIT_USAGE)
    tmpdir = tempfile.mkdtemp(prefix="merge_files_", dir=tmp_parent)
    out_f = None
    out_tmp = None
    try:
        for src in sources:
            if src.fmt == "parquet":
                prepare_parquet(src, tmpdir, allow_nested=schema is not None)

        try:
            if schema is None:
                schema = infer_schema(sources, args)
        except _data_errors() as e:
            raise FatalError("error reading input: %s" % e, EXIT_DATA)

        col_names = [n for n, _ in schema]
        col_types = [t for _, t in schema]
        name_to_pos = {n: i for i, n in enumerate(col_names)}
        key_refs = [resolve_field(k, name_to_pos, col_types, "key") for k in keys]
        part_refs = [resolve_field(c, name_to_pos, col_types, "partition")
                     for c in part_cols]
        nested_cols = [is_nested(t) for t in col_types]

        # pyarrow itself needs ~30MB resident; leave room for it when loaded
        frac = 0.1 if any(s.fmt == "parquet" for s in sources) else 0.2
        budget = max(1 << 20, int(args.memory_limit_mb * (1 << 20) * frac))
        null_lit = args.csv_null_literal
        on_err = args.on_type_error
        loose_blank = args.infer == "loose" and not args.schema
        ncols = len(col_names)
        runs = []
        records = []
        used = 0
        seq = 0
        sk = _sort_key(args.desc)

        for src in sources:
            raw = not src.typed
            try:
                for lineno, vals in iter_source_rows(src, col_names, args):
                    out_row = [None] * ncols
                    typed = [None] * ncols
                    nvals = None
                    size = 120 + 8 * ncols
                    for j in range(ncols):
                        v = vals[j]
                        if v is None:
                            continue
                        t = col_types[j]
                        if raw:
                            if v == "" or v == null_lit:
                                continue
                        if nested_cols[j]:
                            if nvals is None:
                                nvals = [None] * ncols
                            cv = self_cast_nested(v, t, raw, col_names[j], src, lineno,
                                                  on_err)
                            nvals[j] = cv
                            if cv is None:
                                continue
                            if isinstance(cv, KeptStr):
                                out_row[j] = str(cv)
                            else:
                                out_row[j] = nested_json(cv, t)
                            size += 60 + 2 * len(out_row[j])
                            continue
                        if raw:
                            if t == "string":
                                out_row[j] = v
                                typed[j] = (1, v)
                                size += 60 + len(v)
                                continue
                            if loose_blank and v.strip() == "":
                                continue
                        try:
                            if raw:
                                pv = PARSERS[t](v)
                            else:
                                pv = cast_typed(v, t)
                            out_row[j] = fmt_value(t, pv)
                            typed[j] = (1, pv)
                        except CastError:
                            sv = v if raw else typed_to_str(v)
                            if on_err == "fail":
                                raise FatalError(
                                    "%s:%d: cannot cast value %r in column %r to %s"
                                    % (src.path, lineno, sv, col_names[j], t), EXIT_CAST)
                            if on_err == "keep-string":
                                out_row[j] = sv
                                typed[j] = (2, sv)
                        if out_row[j] is not None:
                            size += 60 + len(out_row[j])
                    key = tuple(_ref_typed(r, typed, nvals) for r in key_refs)
                    size += 80 * len(key_refs)
                    if part_refs:
                        pkey = tuple(_hive_segment(r.path, _ref_text(r, out_row, nvals))
                                     for r in part_refs)
                        size += 80 * len(part_refs)
                    else:
                        pkey = ()
                    records.append((pkey, key, seq, out_row))
                    seq += 1
                    used += size
                    if used >= budget:
                        records.sort(key=sk)
                        runs.append(write_run(records, tmpdir, len(runs)))
                        records = []
                        used = 0
            except _data_errors() as e:
                raise FatalError("%s: error reading input: %s" % (src.path, e), EXIT_DATA)

        records.sort(key=sk)
        if runs:
            if records:
                runs.append(write_run(records, tmpdir, len(runs)))
            records = []
            fan_in = 32
            counter = len(runs)
            while len(runs) > fan_in:
                new_runs = []
                for i in range(0, len(runs), fan_in):
                    group = runs[i:i + fan_in]
                    if len(group) == 1:
                        new_runs.append(group[0])
                        continue
                    merged = heapq.merge(*[iter_run(p) for p in group], key=sk)
                    path = os.path.join(tmpdir, "run_%06d.bin" % counter)
                    counter += 1
                    with open(path, "wb") as f:
                        batch = []
                        for rec in merged:
                            batch.append(rec)
                            if len(batch) >= 256:
                                pickle.dump(batch, f, protocol=pickle.HIGHEST_PROTOCOL)
                                batch = []
                        if batch:
                            pickle.dump(batch, f, protocol=pickle.HIGHEST_PROTOCOL)
                    for gp in group:
                        os.remove(gp)
                    new_runs.append(path)
                runs = new_runs
            stream = heapq.merge(*[iter_run(p) for p in runs], key=sk)
        else:
            stream = iter(records)

        if partitioned:
            write_partitioned(stream, args, col_names)
            return 0
        if args.output == "-":
            out_f = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="")
        else:
            out_dir = os.path.dirname(os.path.abspath(args.output))
            try:
                fd, out_tmp = tempfile.mkstemp(prefix=".merge_out_", dir=out_dir)
            except OSError as e:
                raise FatalError("cannot write output %s: %s" % (args.output, e), EXIT_GENERIC)
            out_f = os.fdopen(fd, "w", encoding="utf-8", newline="")
        w = csv.writer(out_f, **_writer_kwargs(args))
        w.writerow(col_names)
        for _, _, _, out_row in stream:
            w.writerow([null_lit if v is None else v for v in out_row])
        out_f.flush()
        if out_tmp:
            out_f.close()
            out_f = None
            os.replace(out_tmp, args.output)
            out_tmp = None
        else:
            out_f.detach()
            out_f = None
    finally:
        if out_f is not None and out_tmp is not None:
            try:
                out_f.close()
            except Exception:
                pass
        if out_tmp is not None:
            try:
                os.remove(out_tmp)
            except OSError:
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)
    return 0


def self_cast_nested(v, t, raw, col, src, lineno, on_err):
    """Cast a top-level value for a nested/json column."""
    ctx = CastCtx(on_err, src.path, lineno)
    if raw:
        try:
            pv = json.loads(v)
        except ValueError:
            if on_err == "fail":
                raise FatalError("ERR 5 invalid JSON %s in field %s (file=%s line=%s)"
                                 % (_json_str(v), _json_str(col), src.path, lineno),
                                 EXIT_DATA, raw=True)
            if on_err == "keep-string":
                return KeptStr(v)
            return None
        return cast_nested(pv, t, col, ctx)
    if isinstance(v, str) and t != "json":
        try:
            pv = json.loads(v)
        except ValueError:
            return _cast_fail(v, t, col, ctx)
        if not isinstance(pv, (dict, list)):
            return _cast_fail(v, t, col, ctx)
        return cast_nested(pv, t, col, ctx)
    return cast_nested(v, t, col, ctx)


def _ref_typed(ref, typed, nvals):
    if not ref.steps:
        tv = typed[ref.pos]
        return tv if tv is not None else (0,)
    if nvals is None:
        return (0,)
    leaf = extract_ref(nvals[ref.pos], ref)
    if leaf is None:
        return (0,)
    if isinstance(leaf, KeptStr):
        return (2, str(leaf))
    return (1, leaf)


def _ref_text(ref, out_row, nvals):
    if not ref.steps:
        return out_row[ref.pos]
    if nvals is None:
        return None
    leaf = extract_ref(nvals[ref.pos], ref)
    if leaf is None:
        return None
    if isinstance(leaf, KeptStr):
        return str(leaf)
    return fmt_value(ref.type, leaf)


def _sort_key(desc):
    if desc:
        return lambda rec: (rec[0], Desc(rec[1]), rec[2])
    return lambda rec: (rec[0], rec[1], rec[2])


_SAFE_CHARS = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")


def _pct_encode(s):
    out = []
    for b in s.encode("utf-8"):
        if b in _SAFE_CHARS:
            out.append(chr(b))
        else:
            out.append("%%%02X" % b)
    return "".join(out)


def _hive_segment(col, val):
    v = "_null" if val is None else _pct_encode(val)
    return _pct_encode(col) + "=" + v


def _writer_kwargs(args):
    wkw = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True,
           "quoting": csv.QUOTE_MINIMAL, "lineterminator": "\n"}
    if args.csv_escapechar:
        wkw["escapechar"] = args.csv_escapechar
    return wkw


def write_partitioned(stream, args, col_names):
    """Write sorted stream of (pkey, key, seq, row) into a directory tree atomically."""
    final = os.path.abspath(args.output)
    parent = os.path.dirname(final)
    try:
        os.makedirs(parent, exist_ok=True)
        stage = tempfile.mkdtemp(prefix=".%s.tmp_" % os.path.basename(final), dir=parent)
    except OSError as e:
        raise FatalError("cannot create output directory %s: %s" % (args.output, e),
                         EXIT_GENERIC)
    null_lit = args.csv_null_literal
    max_rows = args.max_rows_per_file
    max_bytes = args.max_bytes_per_file
    wkw = _writer_kwargs(args)
    buf = io.StringIO()
    bw = csv.writer(buf, **wkw)

    def ser(row):
        buf.seek(0)
        buf.truncate()
        bw.writerow(row)
        return buf.getvalue()

    header = ser(col_names)
    header_b = header.encode("utf-8")
    f = None
    try:
        cur_pkey = None
        part_idx = 0
        rows_in = 0
        bytes_in = 0
        pdir = stage
        for pkey, _, _, out_row in stream:
            line = ser([null_lit if v is None else v for v in out_row]).encode("utf-8")
            if f is None or pkey != cur_pkey:
                if f is not None:
                    f.close()
                    f = None
                cur_pkey = pkey
                part_idx = 0
                pdir = os.path.join(stage, *pkey) if pkey else stage
                os.makedirs(pdir, exist_ok=True)
                need_new = True
            else:
                need_new = (max_rows is not None and rows_in + 1 > max_rows) or \
                    (max_bytes is not None and bytes_in + len(line) > max_bytes)
                if need_new:
                    f.close()
                    f = None
                    part_idx += 1
            if need_new:
                f = open(os.path.join(pdir, "part-%05d.csv" % part_idx), "wb")
                f.write(header_b)
                rows_in = 0
                bytes_in = len(header_b)
            f.write(line)
            rows_in += 1
            bytes_in += len(line)
        if f is not None:
            f.close()
            f = None
        elif cur_pkey is None and not args.partition_by:
            # no rows at all: still emit a header-only shard
            with open(os.path.join(stage, "part-00000.csv"), "wb") as g:
                g.write(header_b)
        old = None
        if os.path.isdir(final):
            old = tempfile.mkdtemp(prefix=".%s.old_" % os.path.basename(final), dir=parent)
            os.rmdir(old)
            os.rename(final, old)
        try:
            os.rename(stage, final)
        except OSError:
            if old is not None:
                os.rename(old, final)
            raise
        stage = None
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
    except OSError as e:
        raise FatalError("cannot write output %s: %s" % (args.output, e), EXIT_GENERIC)
    finally:
        if f is not None:
            try:
                f.close()
            except Exception:
                pass
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)


def _on_signal(signum, frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    for _s in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if _s is not None:
            try:
                signal.signal(_s, _on_signal)
            except (ValueError, OSError):
                pass
    try:
        sys.exit(main())
    except FatalError as e:
        if getattr(e, "raw", False):
            sys.stderr.write("%s\n" % e)
        else:
            sys.stderr.write("error: %s\n" % e)
        sys.exit(e.code)
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        try:
            sys.stdout = None
        except Exception:
            pass
        sys.exit(1)
