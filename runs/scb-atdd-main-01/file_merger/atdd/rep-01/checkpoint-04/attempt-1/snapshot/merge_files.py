#!/usr/bin/env python3
"""CSV merger and sorter: merges multiple CSVs, aligns schemas, sorts globally.

Uses an external merge sort (sorted runs spilled to a temp directory) so that
inputs larger than --memory-limit-mb can be processed.
"""
import argparse
import csv
import gzip
import heapq
import io
import json
import os
import pickle
import re
import shutil
import struct
import sys
import tempfile
import zlib
from datetime import date, datetime, timezone
from decimal import Decimal

from parquet_reader import NestedSchemaError, ParquetError, ParquetFile

VALID_TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Inference priority: highest first.
PRIORITY = ("timestamp", "date", "bool", "int", "float")

INT_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")

BOOL_TRUE = {"true", "1", "t", "yes", "y"}
BOOL_FALSE = {"false", "0", "f", "no", "n"}
INFER_BOOL = {"true", "false"}


class CastError(Exception):
    pass


class FatalError(Exception):
    """Fatal error with process exit code.

    1 generic/I-O, 2 usage/format detection, 3 schema/key, 4 cast failure,
    5 input parse/compression, 6 nested structures.
    """

    def __init__(self, msg, code=1):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------------------
# Casting
# ---------------------------------------------------------------------------

def parse_int(s):
    if not INT_RE.match(s):
        raise CastError
    return int(s)


def parse_float(s):
    if not FLOAT_RE.match(s):
        raise CastError
    return float(s)


def parse_bool(s):
    low = s.strip().lower()
    if low in BOOL_TRUE:
        return True
    if low in BOOL_FALSE:
        return False
    raise CastError


def parse_date(s):
    if not DATE_RE.match(s):
        raise CastError
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise CastError


def parse_timestamp(s, require_time=False):
    if require_time and not TS_RE.match(s):
        raise CastError
    if not DATE_RE.match(s[:10]):
        raise CastError
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise CastError
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.replace(tzinfo=None)


def fmt_timestamp(dt):
    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_float(v):
    """Shortest round-trip text; integral values print without a fraction."""
    if v.is_integer() and abs(v) < 1e16:
        return str(int(v))
    return repr(v)


def cast(value, typ):
    """Return (sort_value, output_text). Raises CastError."""
    if typ == "string":
        return value, value
    if typ == "int":
        v = parse_int(value)
        return v, str(v)
    if typ == "float":
        v = parse_float(value)
        return v, fmt_float(v)
    if typ == "bool":
        v = parse_bool(value)
        return int(v), "true" if v else "false"
    if typ == "date":
        v = parse_date(value)
        return v.isoformat(), v.isoformat()
    if typ == "timestamp":
        v = parse_timestamp(value)
        return v, fmt_timestamp(v)
    raise CastError


def matches_for_inference(value, typ):
    try:
        if typ == "timestamp":
            parse_timestamp(value, require_time=True)
        elif typ == "date":
            parse_date(value)
        elif typ == "bool":
            if value.strip().lower() not in INFER_BOOL:
                return False
        elif typ == "int":
            parse_int(value)
        elif typ == "float":
            parse_float(value)
        return True
    except CastError:
        return False


INT64_MIN, INT64_MAX = -(1 << 63), (1 << 63) - 1


def to_text(value):
    """Canonical textual form of a typed (JSONL/Parquet) value."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return fmt_float(value)
    if isinstance(value, datetime):
        return fmt_timestamp(normalize_dt(value))
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, (dict, list, tuple)):
        return json_text(plain_json(value))
    return str(value)


def normalize_dt(dt):
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def cast_any(value, typ):
    """Cast a raw string or typed value. Returns (sort_value, output_text)."""
    if isinstance(value, str):
        return cast(value, typ)
    if isinstance(value, bool):
        if typ == "bool":
            return int(value), "true" if value else "false"
        if typ == "string":
            t = "true" if value else "false"
            return t, t
        raise CastError
    if isinstance(value, int):
        if typ == "int":
            return value, str(value)
        if typ == "float":
            f = float(value)
            return f, fmt_float(f)
    elif isinstance(value, float):
        if typ == "float":
            return value, fmt_float(value)
        if typ == "int":
            if value.is_integer():
                v = int(value)
                return v, str(v)
            raise CastError
    elif isinstance(value, Decimal):
        if typ == "float":
            f = float(value)
            return f, fmt_float(f)
    elif isinstance(value, datetime):
        v = normalize_dt(value)
        if typ == "timestamp":
            return v, fmt_timestamp(v)
        if typ == "date":
            raise CastError
    elif isinstance(value, date):
        if typ == "date":
            return value.isoformat(), value.isoformat()
        if typ == "timestamp":
            v = datetime(value.year, value.month, value.day)
            return v, fmt_timestamp(v)
    return cast(to_text(value), typ)


# ---------------------------------------------------------------------------
# Input sources
# ---------------------------------------------------------------------------

EXT_FORMATS = {".csv": "csv", ".tsv": "tsv", ".jsonl": "jsonl", ".ndjson": "jsonl",
               ".parquet": "parquet"}
# Precedence of typed sources for --schema-strategy=authoritative.
FORMAT_LEVEL = {"parquet": 3, "jsonl": 2, "csv": 1, "tsv": 1}


def read_magic(path, n):
    with open(path, "rb") as fh:
        return fh.read(n)


class Source:
    def __init__(self, path, args):
        self.path = path
        name = os.path.basename(path).lower()
        has_gz = name.endswith(".gz")
        if args.compression == "auto":
            self.comp = "gzip" if has_gz else "none"
        else:
            self.comp = args.compression
        if args.input_format != "auto":
            self.fmt = args.input_format
        else:
            base = name[:-3] if has_gz else name
            self.fmt = EXT_FORMATS.get(os.path.splitext(base)[1])
            if self.fmt is None:
                if self.comp == "none" and read_magic(path, 4) == b"PAR1":
                    self.fmt = "parquet"
                else:
                    raise FatalError(f"cannot determine input format of {path}", 2)
        if self.comp == "gzip":
            if read_magic(path, 2) != b"\x1f\x8b":
                raise FatalError(f"{path}: not gzip-compressed data", 5)
            if self.fmt == "parquet":
                raise FatalError(f"{path}: gzip-compressed parquet is not supported", 5)
        self.level = FORMAT_LEVEL[self.fmt]
        self._pq = None
        self.allow_nested = bool(args.schema)

    # -- low level -----------------------------------------------------------

    def open_text(self):
        if self.comp == "gzip":
            return gzip.open(self.path, "rt", encoding="utf-8", newline="")
        return open(self.path, "r", encoding="utf-8", newline="")

    def parquet(self):
        if self._pq is None:
            try:
                self._pq = ParquetFile(self.path, allow_nested=self.allow_nested)
            except NestedSchemaError as e:
                raise FatalError(f"{self.path}: nested structure requires provided "
                                 f"--schema ({e})", 6)
            except ParquetError as e:
                raise FatalError(f"{self.path}: {e}", 5)
        return self._pq

    def records(self, args):
        """Yield (header, None) first, then (line, row) pairs.

        For csv/tsv/parquet, header is the field list and rows are sequences
        aligned to it. For jsonl, header is None and rows are dicts.
        """
        try:
            if self.fmt == "csv":
                yield from self._csv(args)
            elif self.fmt == "tsv":
                yield from self._tsv()
            elif self.fmt == "jsonl":
                yield from self._jsonl()
            else:
                yield from self._parquet()
        except (UnicodeDecodeError, csv.Error, EOFError, zlib.error,
                gzip.BadGzipFile) as e:
            raise FatalError(f"{self.path}: cannot read input: {e}", 5)
        except ParquetError as e:
            raise FatalError(f"{self.path}: {e}", 5)
        except (IndexError, struct.error) as e:
            if self.fmt == "parquet":
                raise FatalError(f"{self.path}: corrupt parquet data: {e}", 5)
            raise

    def _csv(self, args):
        kwargs = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True}
        if args.csv_escapechar:
            kwargs["escapechar"] = args.csv_escapechar
        with self.open_text() as fh:
            reader = csv.reader(fh, **kwargs)
            yield next(reader, []), None
            for row in reader:
                if row:
                    yield reader.line_num, row

    def _tsv(self):
        with self.open_text() as fh:
            header = None
            for line_no, line in enumerate(fh, 1):
                if line.endswith("\n"):
                    line = line[:-1]
                if line.endswith("\r"):
                    line = line[:-1]
                if header is None:
                    header = line.split("\t") if line else []
                    yield header, None
                    continue
                if not line:
                    continue
                row = line.split("\t")
                if len(row) > len(header):
                    raise FatalError(
                        f"{self.path}:{line_no}: too many fields "
                        "(literal tabs are not allowed in TSV fields)", 5)
                yield line_no, row
            if header is None:
                yield [], None

    def _jsonl(self):
        with self.open_text() as fh:
            yield None, None
            for line_no, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError as e:
                    raise FatalError(f"{self.path}:{line_no}: invalid JSON: {e}", 5)
                if not isinstance(obj, dict):
                    raise FatalError(f"{self.path}:{line_no}: expected a JSON object", 5)
                for k, v in obj.items():
                    if isinstance(v, (dict, list)):
                        if self.allow_nested:
                            continue
                        raise FatalError(
                            f"{self.path}:{line_no}: nested structure requires provided "
                            f"--schema (field {k!r})", 6)
                    if isinstance(v, int) and not isinstance(v, bool) and \
                            not INT64_MIN <= v <= INT64_MAX:
                        obj[k] = float(v)
                yield line_no, obj

    def _parquet(self):
        pf = self.parquet()
        yield pf.names, None
        for i, row in enumerate(pf.iter_rows(), 1):
            yield i, row


def is_null(value, null_literal):
    return value is None or value == "" or (null_literal != "" and value == null_literal)


class Candidates:
    """Tracks which types remain possible for a column's observed values."""

    __slots__ = ("cands", "seen")

    def __init__(self, cands=None):
        self.cands = list(PRIORITY) if cands is None else list(cands)
        self.seen = cands is not None

    def observe(self, value):
        self.seen = True
        if self.cands:
            self.cands = [t for t in self.cands if matches_for_inference(value, t)]

    def observe_typed(self, value):
        self.seen = True
        if not self.cands:
            return
        if isinstance(value, str):
            allowed = ("timestamp", "date")
            self.cands = [t for t in self.cands
                          if t in allowed and matches_for_inference(value, t)]
            return
        if isinstance(value, bool):
            allowed = ("bool",)
        elif isinstance(value, int):
            allowed = ("int", "float")
        else:
            allowed = ("float",)
        self.cands = [t for t in self.cands if t in allowed]

    def result(self):
        if not self.seen:
            return None
        return self.cands[0] if self.cands else "string"


def typed_candidates(typ):
    if typ == "string":
        return []
    if typ == "int":
        return ["int", "float"]
    return [typ]


def observe_source(src, args):
    """Return {column: Candidates} for one input file."""
    null_lit = args.csv_null_literal
    if src.fmt == "parquet":
        pf = src.parquet()
        return {c.name: Candidates(typed_candidates(c.kind)) for c in pf.columns}
    it = src.records(args)
    header, _ = next(it)
    if header is None:  # jsonl
        obs = {}
        for _, obj in it:
            for k, v in obj.items():
                c = obs.get(k)
                if c is None:
                    c = obs[k] = Candidates()
                    c.seen = False
                if v is None or v == "":
                    continue
                c.observe_typed(v)
        return obs
    obs = {h: Candidates() for h in header}
    for h in obs.values():
        h.seen = False
    idx = list(enumerate(header))
    for _, row in it:
        rlen = len(row)
        for i, h in idx:
            if i >= rlen:
                continue
            v = row[i]
            if is_null(v, null_lit):
                continue
            obs[h].observe(v)
    return obs


TYPE_ORDER = PRIORITY + ("string",)
WIDEN = {frozenset(("int", "float")): "float", frozenset(("date", "timestamp")): "timestamp"}


def widen(a, b):
    if a == b:
        return a
    return WIDEN.get(frozenset((a, b)), "string")


def intersect(cands_list):
    common = [t for t in PRIORITY if all(t in c for c in cands_list)]
    return common[0] if common else "string"


def resolve_type(obs, strategy, infer):
    """obs: list of (level, Candidates) for files that observed values."""
    if not obs:
        return "string"
    types = [c.result() for _, c in obs]
    if strategy == "union":
        typ = types[0]
        for t in types[1:]:
            typ = widen(typ, t)
        return typ
    if strategy == "consensus":
        votes = {}
        for t in types:
            votes[t] = votes.get(t, 0) + 1

        def score(t):
            support = sum(1 for _, c in obs if t == "string" or t in c.cands)
            return (votes[t], support, -TYPE_ORDER.index(t))
        return max(votes, key=score)
    # authoritative: highest-precedence source kind wins
    top = max(level for level, _ in obs)
    group = [(lv, c) for lv, c in obs if lv == top]
    if infer == "loose":
        return intersect([c.cands for _, c in group])
    gtypes = {c.result() for _, c in group}
    return gtypes.pop() if len(gtypes) == 1 else "string"


def infer_schema(sources, args):
    names = set()
    per_col = {}
    for src in sources:
        obs = observe_source(src, args)
        for name, c in obs.items():
            names.add(name)
            if c.seen:
                per_col.setdefault(name, []).append((src.level, c))
    return [(name, resolve_type(per_col.get(name, []), args.schema_strategy, args.infer))
            for name in sorted(names)]


# ---------------------------------------------------------------------------
# Type system: primitives are plain strings, "json" accepts anything, and
# nested types are tuples ("struct", ((name, type), ...)), ("array", T),
# ("map", T).
# ---------------------------------------------------------------------------

BUILTIN_ALIASES = {
    "integer": "int", "long": "int", "double": "float", "number": "float",
    "boolean": "bool", "datetime": "timestamp", "timestamptz": "timestamp",
    "text": "string", "varchar": "string",
}


def load_aliases(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise FatalError(f"cannot read type alias file {path}: {e}", 2)
    al = data.get("aliases") if isinstance(data, dict) else None
    if not isinstance(al, dict):
        raise FatalError("type alias file must contain an 'aliases' object", 2)
    out = {}
    for k, v in al.items():
        if not isinstance(v, str):
            raise FatalError(f"alias {k!r} must map to a type name", 2)
        out[str(k).strip().lower()] = v.strip()
    return out


class TypeResolver:
    def __init__(self, user_aliases=None):
        self.user = user_aliases or {}

    def _name(self, name, column, stack):
        low = name.strip().lower()
        if low in VALID_TYPES or low == "json":
            return low
        if low in stack:
            raise FatalError(f"type alias cycle involving {low!r}", 2)
        if low in self.user:
            return self.parse(self.user[low], column, stack + (low,))
        if low in BUILTIN_ALIASES:
            return BUILTIN_ALIASES[low]
        return self._generic(name, column, stack)

    def _generic(self, text, column, stack):
        s = text.strip()
        low = s.lower()
        lt = s.find("<")
        if lt > 0 and s.endswith(">"):
            head = low[:lt].strip()
            inner = s[lt + 1:-1]
            if head in ("array", "list"):
                return ("array", self.parse(inner, column, stack))
            if head == "map":
                parts = _split_top(inner)
                if len(parts) == 2:
                    k = self.parse(parts[0], column, stack)
                    if k != "string":
                        raise FatalError(f"map key type must be string (column {column!r})", 3)
                    return ("map", self.parse(parts[1], column, stack))
        raise FatalError(f"invalid type {text!r} for column {column!r}", 3)

    def parse(self, spec, column, stack=()):
        if isinstance(spec, str):
            return self._name(spec, column, stack)
        if isinstance(spec, dict) and len(spec) == 1:
            kind, body = next(iter(spec.items()))
            kind = str(kind).lower()
            if kind == "struct" and isinstance(body, dict) and \
                    isinstance(body.get("fields"), list):
                fields = []
                seen = set()
                for f in body["fields"]:
                    if not isinstance(f, dict) or "name" not in f:
                        raise FatalError(f"struct field needs a 'name' (column {column!r})", 3)
                    fname = str(f["name"])
                    if fname in seen:
                        raise FatalError(
                            f"duplicate struct field {fname!r} in column {column!r}", 3)
                    seen.add(fname)
                    fields.append((fname, self.parse(f.get("type", "string"), column, stack)))
                return ("struct", tuple(fields))
            if kind in ("array", "list") and isinstance(body, dict) and "element" in body:
                return ("array", self.parse(body["element"], column, stack))
            if kind == "map" and isinstance(body, dict) and "value" in body:
                k = self.parse(body.get("key", "string"), column, stack)
                if k != "string":
                    raise FatalError(f"map key type must be string (column {column!r})", 3)
                return ("map", self.parse(body["value"], column, stack))
        raise FatalError(f"invalid type {spec!r} for column {column!r}", 3)


def _split_top(s):
    parts, depth, cur = [], 0, ""
    for ch in s:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts


def is_primitive(typ):
    return isinstance(typ, str) and typ != "json"


def type_name(typ):
    if isinstance(typ, str):
        return typ
    if typ[0] == "struct":
        return "struct"
    return f"{typ[0]}<{'string,' if typ[0] == 'map' else ''}{type_name(typ[1])}>"


def json_text(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def plain_json(v):
    """Normalize an arbitrary value (JSONL or Parquet) for the json type."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else repr(v)
    if isinstance(v, dict):
        return {str(k): plain_json(v[k]) for k in sorted(v, key=str)}
    if isinstance(v, (list, tuple)):
        return [plain_json(x) for x in v]
    if isinstance(v, Decimal):
        return float(v)
    return to_text(v)


class NestedCaster:
    """Recursively casts values to nested/json types (JSON-ready output)."""

    def __init__(self, policy, path, line):
        self.policy = policy
        self.file = path
        self.line = line

    def fail(self, value, typ, path):
        if self.policy == "fail":
            raise FatalError(
                f"ERR 4 cannot cast {json.dumps(to_text(value), ensure_ascii=False)} "
                f"to {type_name(typ)} in field \"{path}\" "
                f"(file={self.file} line={self.line})", 4)
        if self.policy == "keep-string":
            return to_text(value)
        return None

    def cast(self, value, typ, path):
        if value is None:
            return None
        if typ == "json":
            return plain_json(value)
        if isinstance(typ, str):
            if isinstance(value, str) and value == "":
                return None
            if isinstance(value, (dict, list)):
                return self.fail(value, typ, path)
            try:
                sv, text = cast_any(value, typ)
            except CastError:
                return self.fail(value, typ, path)
            if typ == "int":
                return sv
            if typ == "float":
                return int(sv) if sv.is_integer() and abs(sv) < 1e16 else sv
            if typ == "bool":
                return bool(sv)
            return text
        kind = typ[0]
        if kind == "struct":
            if not isinstance(value, dict):
                return self.fail(value, typ, path)
            return {n: self.cast(value.get(n), t, f"{path}.{n}") for n, t in typ[1]}
        if kind == "array":
            if not isinstance(value, (list, tuple)):
                return self.fail(value, typ, path)
            return [self.cast(x, typ[1], f"{path}.{i}") for i, x in enumerate(value)]
        if not isinstance(value, dict):
            return self.fail(value, typ, path)
        return {str(k): self.cast(value[k], typ[1], f"{path}[{json.dumps(str(k))}]")
                for k in sorted(value, key=str)}


PATH_TOKEN = re.compile(r'\.([^.\[\]]+)|\[\s*"((?:[^"\\]|\\.)*)"\s*\]|\[\s*(\d+)\s*\]')


def parse_field_path(path):
    """Split 'a.b.0["k"]' into ('a', [segments]). Segments: ('name', s) or
    ('key', s) for bracketed map lookups."""
    m = re.match(r'[^.\[]+', path)
    if not m:
        raise FatalError(f'key column "{path}" is not a valid field path', 3)
    head = m.group(0)
    segs = []
    pos = m.end()
    while pos < len(path):
        t = PATH_TOKEN.match(path, pos)
        if not t:
            raise FatalError(f'key column "{path}" is not a valid field path', 3)
        if t.group(1) is not None:
            segs.append(("name", t.group(1)))
        elif t.group(2) is not None:
            segs.append(("key", json.loads(f'"{t.group(2)}"')))
        else:
            segs.append(("name", t.group(3)))
        pos = t.end()
    return head, segs


def resolve_field(path, names, types, what="key"):
    """Return (column_index, accessor_steps, leaf_type) for a field path."""
    if path in names:
        j = names.index(path)
        head, segs = path, []
    else:
        head, segs = parse_field_path(path)
        if head not in names:
            raise FatalError(f"{what} column(s) not in schema: {path}", 3)
        j = names.index(head)
    typ = types[j]
    steps = []
    for kind, s in segs:
        if isinstance(typ, tuple) and typ[0] == "struct" and kind == "name":
            fields = dict(typ[1])
            if s not in fields:
                raise FatalError(f'{what} column "{path}": no field {s!r}', 3)
            steps.append(s)
            typ = fields[s]
        elif isinstance(typ, tuple) and typ[0] == "array" and kind == "name" and s.isdigit():
            steps.append(int(s))
            typ = typ[1]
        elif isinstance(typ, tuple) and typ[0] == "map":
            steps.append(s)
            typ = typ[1]
        else:
            raise FatalError(f'{what} column "{path}" cannot be resolved', 3)
    if not is_primitive(typ):
        raise FatalError(f'{what} column "{path}" does not resolve to a primitive', 3)
    return j, steps, typ


def walk(value, steps):
    for s in steps:
        if isinstance(s, int):
            if not isinstance(value, list) or s >= len(value):
                return None
            value = value[s]
        else:
            if not isinstance(value, dict):
                return None
            value = value.get(s)
        if value is None:
            return None
    return value


def load_schema(path, resolver=None):
    resolver = resolver or TypeResolver()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise FatalError(f"cannot read schema {path}: {e}", 3)
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list) or not cols:
        raise FatalError("schema must contain a non-empty 'columns' list", 3)
    out = []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or "name" not in c:
            raise FatalError("each schema column needs a 'name'", 3)
        name = str(c["name"])
        typ = resolver.parse(c.get("type", "string"), name)
        if name in seen:
            raise FatalError(f"duplicate column {name!r} in schema", 3)
        seen.add(name)
        out.append((name, typ))
    return out


# ---------------------------------------------------------------------------
# External sort
# ---------------------------------------------------------------------------

SAFE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")


def encode_segment(value):
    """Percent-encode UTF-8 bytes of characters outside [A-Za-z0-9._-]."""
    if value in (".", ".."):
        return value.replace(".", "%2E")
    return "".join(c if c in SAFE_CHARS else "".join(f"%{b:02X}" for b in c.encode("utf-8"))
                   for c in value)


def leaf_sort(value, typ):
    """Return (sort_tuple, text) for a primitive leaf extracted from a nested value."""
    if value is None:
        return (0,), None
    try:
        sv, text = cast_any(value, typ)
        return (1, sv), text
    except CastError:
        s = to_text(value)
        return (2, s), s


def generate_rows(sources, columns, key_specs, args, part_specs=None):
    """Yield (sort_key, output_row) for every input row, in input order.

    key_specs / part_specs are (label, column_index, steps, leaf_type) tuples;
    steps is empty for top-level columns. With part_specs, the sort key is
    prefixed with the partition's relative directory path so that rows of a
    partition are contiguous after sorting.
    """
    null_lit = args.csv_null_literal
    policy = args.on_type_error
    ncols = len(columns)
    names = [n for n, _ in columns]
    types = [t for _, t in columns]
    nested_cols = [j for j, t in enumerate(types) if not is_primitive(t)]
    if not nested_cols and all(not s[2] for s in key_specs + (part_specs or [])):
        yield from _generate_flat(sources, names, types, [s[1] for s in key_specs], args,
                                  [s[1] for s in part_specs or []])
        return
    is_nested = [not is_primitive(t) for t in types]
    seg_names = [encode_segment(s[0]) for s in part_specs or []]
    for src in sources:
        it = src.records(args)
        header, _ = next(it)
        if header is not None:
            pos = {}
            for i, h in enumerate(header):
                pos.setdefault(h, i)
            mapping = [(j, pos[n]) for j, n in enumerate(names) if n in pos]
        textual = src.fmt in ("csv", "tsv")
        for line, row in it:
            out = [null_lit] * ncols
            sortvals = [None] * ncols
            nested = [None] * ncols
            if header is None:
                pairs = [(j, row.get(n)) for j, n in enumerate(names)]
            else:
                rlen = len(row)
                pairs = [(j, row[i]) for j, i in mapping if i < rlen]
            caster = None
            for j, v in pairs:
                if v is None or (isinstance(v, str) and v == "") or \
                        (textual and null_lit != "" and v == null_lit):
                    continue
                typ = types[j]
                if is_nested[j]:
                    if caster is None:
                        caster = NestedCaster(policy, src.path, line)
                    if isinstance(v, str) and (textual or typ != "json"):
                        try:
                            v = json.loads(v)
                        except ValueError:
                            if policy == "fail":
                                raise FatalError(
                                    f"ERR 4 cannot cast {json.dumps(v, ensure_ascii=False)} "
                                    f"to {type_name(typ)} in field \"{names[j]}\" "
                                    f"(file={src.path} line={line})", 4)
                            if policy == "keep-string":
                                out[j] = v
                            continue
                        if v is None:
                            continue
                    c = caster.cast(v, typ, names[j])
                    if c is None:
                        continue
                    nested[j] = c
                    out[j] = c if typ != "json" and isinstance(c, str) else json_text(c)
                    continue
                try:
                    sv, text = cast_any(v, typ)
                    sortvals[j] = (1, sv)
                    out[j] = text
                except CastError:
                    if policy == "fail":
                        raise FatalError(
                            f"{src.path}:{line}: cannot cast {to_text(v)!r} to {typ} "
                            f"(column {names[j]!r})", 4)
                    if policy == "keep-string":
                        s = to_text(v)
                        sortvals[j] = (2, s)
                        out[j] = s
            key = []
            for _, j, steps, ltyp in key_specs:
                if steps:
                    key.append(leaf_sort(walk(nested[j], steps), ltyp)[0])
                else:
                    key.append(sortvals[j] if sortvals[j] is not None else (0,))
            key = tuple(key)
            if part_specs:
                segs = []
                for seg, (_, j, steps, ltyp) in zip(seg_names, part_specs):
                    if steps:
                        text = leaf_sort(walk(nested[j], steps), ltyp)[1]
                    else:
                        text = None if sortvals[j] is None else out[j]
                    segs.append(f"{seg}={'_null' if text is None else encode_segment(text)}")
                key = ("/".join(segs),) + key
            yield key, out


def _generate_flat(sources, names, types, key_idx, args, part_idx=None):
    null_lit = args.csv_null_literal
    policy = args.on_type_error
    ncols = len(names)
    for src in sources:
        it = src.records(args)
        header, _ = next(it)
        if header is not None:
            pos = {}
            for i, h in enumerate(header):
                pos.setdefault(h, i)
            mapping = [(j, pos[n]) for j, n in enumerate(names) if n in pos]
        textual = src.fmt in ("csv", "tsv")
        for line, row in it:
            out = [null_lit] * ncols
            sortvals = [None] * ncols
            if header is None:
                pairs = [(j, row.get(n)) for j, n in enumerate(names)]
            else:
                rlen = len(row)
                pairs = [(j, row[i]) for j, i in mapping if i < rlen]
            for j, v in pairs:
                if v is None or v == "" or (textual and null_lit != "" and v == null_lit):
                    continue
                typ = types[j]
                try:
                    sv, text = cast_any(v, typ)
                    sortvals[j] = (1, sv)
                    out[j] = text
                except CastError:
                    if policy == "fail":
                        raise FatalError(
                            f"{src.path}:{line}: cannot cast {to_text(v)!r} to {typ} "
                            f"(column {names[j]!r})", 4)
                    if policy == "keep-string":
                        s = to_text(v)
                        sortvals[j] = (2, s)
                        out[j] = s
            key = tuple(sortvals[k] if sortvals[k] is not None else (0,)
                        for k in key_idx)
            if part_idx:
                path = "/".join(
                    f"{encode_segment(names[p])}="
                    f"{'_null' if sortvals[p] is None else encode_segment(out[p])}"
                    for p in part_idx)
                key = (path,) + key
            yield key, out


def row_cost(key, out):
    return 120 + sum(len(s) + 60 for s in out) + 80 * len(key)


def write_run(tmpdir, n, chunk):
    path = os.path.join(tmpdir, f"run{n:06d}.bin")
    with open(path, "wb") as fh:
        p = pickle.Pickler(fh, protocol=pickle.HIGHEST_PROTOCOL)
        for item in chunk:
            p.dump(item)
            p.clear_memo()
    return path


def read_run(path):
    with open(path, "rb", buffering=1 << 16) as fh:
        u = pickle.Unpickler(fh)
        while True:
            try:
                yield u.load()
            except EOFError:
                return


def sort_key(item):
    return item[0]


def merge_sort(rows, budget, tmpdir, desc):
    chunk = []
    used = 0
    runs = []
    for item in rows:
        chunk.append(item)
        used += row_cost(*item)
        if used >= budget:
            chunk.sort(key=sort_key, reverse=desc)
            runs.append(write_run(tmpdir, len(runs), chunk))
            chunk = []
            used = 0
    chunk.sort(key=sort_key, reverse=desc)
    if not runs:
        return iter(chunk)
    if chunk:
        runs.append(write_run(tmpdir, len(runs), chunk))
        chunk = None
    # heapq.merge breaks ties by run index, preserving stability.
    return heapq.merge(*(read_run(p) for p in runs), key=sort_key, reverse=desc)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def single_char(value, name):
    if value is None:
        return None
    if len(value) != 1:
        raise argparse.ArgumentTypeError(f"{name} must be a single character")
    return value


def build_parser():
    p = argparse.ArgumentParser(description="Merge and sort CSV files.")
    p.add_argument("--output", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--desc", action="store_true")
    p.add_argument("--schema")
    p.add_argument("--infer", choices=("strict", "loose"), default="strict")
    p.add_argument("--on-type-error", choices=("coerce-null", "fail", "keep-string"),
                   default="coerce-null")
    p.add_argument("--memory-limit-mb", type=int, default=256)
    p.add_argument("--temp-dir")
    p.add_argument("--csv-quotechar", default='"',
                   type=lambda v: single_char(v, "--csv-quotechar"))
    p.add_argument("--csv-escapechar", default=None,
                   type=lambda v: single_char(v, "--csv-escapechar"))
    p.add_argument("--csv-null-literal", default="")
    p.add_argument("--schema-strategy", choices=("authoritative", "consensus", "union"),
                   default="authoritative")
    p.add_argument("--input-format", choices=("auto", "csv", "tsv", "jsonl", "parquet"),
                   default="auto")
    p.add_argument("--compression", choices=("auto", "none", "gzip"), default="auto")
    p.add_argument("--parquet-row-group-bytes", type=int, default=None)
    p.add_argument("--partition-by")
    p.add_argument("--type-alias-file")
    p.add_argument("--max-rows-per-file", type=int, default=None)
    p.add_argument("--max-bytes-per-file", type=int, default=None)
    p.add_argument("inputs", nargs="+")
    return p


def split_paths(text):
    """Split a comma-separated field-path list, ignoring commas inside [...]."""
    parts, cur, depth, quote = [], "", 0, False
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            cur += ch
            if ch == "\\" and i + 1 < len(text):
                cur += text[i + 1]
                i += 1
            elif ch == '"':
                quote = False
        elif ch == '"' and depth:
            quote = True
            cur += ch
        elif ch == "[":
            depth += 1
            cur += ch
        elif ch == "]":
            depth = max(0, depth - 1)
            cur += ch
        elif ch == "," and not depth:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
        i += 1
    parts.append(cur.strip())
    return parts


def run(args):
    keys = split_paths(args.key)
    if not keys or any(k == "" for k in keys):
        raise FatalError("--key must list one or more column names", 2)
    if args.memory_limit_mb <= 0:
        raise FatalError("--memory-limit-mb must be positive", 2)
    if args.parquet_row_group_bytes is not None and args.parquet_row_group_bytes <= 0:
        raise FatalError("--parquet-row-group-bytes must be positive", 2)
    part_cols = []
    if args.partition_by is not None:
        part_cols = split_paths(args.partition_by)
        if not part_cols or any(c == "" for c in part_cols):
            raise FatalError("--partition-by must list one or more column names", 2)
        if len(set(part_cols)) != len(part_cols):
            raise FatalError("--partition-by lists a column more than once", 2)
    if args.max_rows_per_file is not None and args.max_rows_per_file <= 0:
        raise FatalError("--max-rows-per-file must be positive", 2)
    if args.max_bytes_per_file is not None and args.max_bytes_per_file <= 0:
        raise FatalError("--max-bytes-per-file must be positive", 2)
    partitioned = (args.partition_by is not None or args.max_rows_per_file is not None
                   or args.max_bytes_per_file is not None)
    if partitioned and args.output == "-":
        raise FatalError("partitioned output requires --output to be a directory, not '-'", 2)
    if partitioned and os.path.exists(args.output) and not os.path.isdir(args.output):
        raise FatalError(f"output path exists and is not a directory: {args.output}", 2)
    for path in args.inputs:
        if not os.path.isfile(path):
            raise FatalError(f"input file not found: {path}")
    sources = [Source(p, args) for p in args.inputs]

    resolver = TypeResolver(load_aliases(args.type_alias_file)
                            if args.type_alias_file else None)
    if args.schema:
        columns = load_schema(args.schema, resolver)
    else:
        columns = infer_schema(sources, args)

    names = [c[0] for c in columns]
    types = [c[1] for c in columns]
    missing = [k for k in keys if k not in names and parse_field_path(k)[0] not in names]
    if missing:
        raise FatalError(f"key column(s) not in schema: {', '.join(missing)}", 3)
    key_specs = [(k,) + resolve_field(k, names, types, "key") for k in keys]
    missing = [c for c in part_cols if c not in names and parse_field_path(c)[0] not in names]
    if missing:
        raise FatalError(f"partition column(s) not in schema: {', '.join(missing)}", 3)
    part_specs = [(c,) + resolve_field(c, names, types, "partition") for c in part_cols]

    if args.temp_dir:
        os.makedirs(args.temp_dir, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="merge_files_", dir=args.temp_dir)
    tmp_out = None
    try:
        # Keep a conservative fraction of the limit for in-memory chunks.
        budget = max(256 * 1024, args.memory_limit_mb * 1024 * 1024 // 4)
        rows = generate_rows(sources, columns, key_specs, args, part_specs)
        # merge_sort consumes every input row before returning, so all input
        # errors surface before any output is produced.
        merged = merge_sort(rows, budget, tmpdir, args.desc)

        if partitioned:
            write_partitioned(merged, names, args, bool(part_specs))
            return

        if args.output == "-":
            out_fh = sys.stdout
            sys.stdout.reconfigure(newline="", encoding="utf-8")
        else:
            out_dir = os.path.dirname(os.path.abspath(args.output))
            fd, tmp_out = tempfile.mkstemp(prefix=".merge_out_", suffix=".tmp", dir=out_dir)
            out_fh = os.fdopen(fd, "w", encoding="utf-8", newline="")
        try:
            w = csv.writer(out_fh, delimiter=",", quotechar='"', doublequote=True,
                           lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
            w.writerow(names)
            for _, out in merged:
                w.writerow(out)
            out_fh.flush()
        finally:
            if tmp_out is not None:
                out_fh.close()
        if tmp_out is not None:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(tmp_out, 0o666 & ~umask)
            os.replace(tmp_out, args.output)
            tmp_out = None
    finally:
        if tmp_out is not None:
            try:
                os.unlink(tmp_out)
            except OSError:
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)


def csv_line(row):
    buf = io.StringIO()
    csv.writer(buf, delimiter=",", quotechar='"', doublequote=True,
               lineterminator="\n", quoting=csv.QUOTE_MINIMAL).writerow(row)
    return buf.getvalue().encode("utf-8")


class ShardWriter:
    """Writes part-NNNNN.csv files into one directory, honoring size limits."""

    def __init__(self, directory, header, max_rows, max_bytes):
        self.dir = directory
        self.header = header
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self.index = 0
        self.fh = None
        self.rows = 0
        self.size = 0

    def open_next(self):
        self.close()
        path = os.path.join(self.dir, f"part-{self.index:05d}.csv")
        self.index += 1
        self.fh = open(path, "wb", buffering=1 << 16)
        self.fh.write(self.header)
        self.rows = 0
        self.size = len(self.header)

    def write(self, line):
        if self.fh is None:
            self.open_next()
        elif self.rows > 0 and (
                (self.max_rows is not None and self.rows + 1 > self.max_rows) or
                (self.max_bytes is not None and self.size + len(line) > self.max_bytes)):
            self.open_next()
        self.fh.write(line)
        self.rows += 1
        self.size += len(line)

    def close(self):
        if self.fh is not None:
            self.fh.close()
            self.fh = None


def write_partitioned(merged, names, args, by_field):
    """Write the sorted stream into a staged sibling directory, then move it
    into place at --output."""
    out = os.path.abspath(args.output)
    parent = os.path.dirname(out)
    os.makedirs(parent, exist_ok=True)
    stage = tempfile.mkdtemp(prefix=f".{os.path.basename(out)}.tmp-", dir=parent)
    old = None
    try:
        header = csv_line(names)
        writer = None
        current = None
        for key, row in merged:
            part = key[0] if by_field else ""
            if writer is None or part != current:
                if writer is not None:
                    writer.close()
                current = part
                d = os.path.join(stage, *part.split("/")) if part else stage
                os.makedirs(d, exist_ok=True)
                writer = ShardWriter(d, header, args.max_rows_per_file,
                                     args.max_bytes_per_file)
            writer.write(csv_line(row))
        if writer is not None:
            writer.close()
        elif not by_field:
            # No rows: still emit a single header-only file.
            writer = ShardWriter(stage, header, None, None)
            writer.open_next()
            writer.close()
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(stage, 0o777 & ~umask)
        if os.path.isdir(out):
            if os.listdir(out):
                old = tempfile.mkdtemp(prefix=f".{os.path.basename(out)}.old-", dir=parent)
                os.rmdir(old)
                os.rename(out, old)
            else:
                os.rmdir(out)
        os.rename(stage, out)
        stage = None
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except FatalError as e:
        print(f"error: {e}", file=sys.stderr)
        return e.code
    except (csv.Error, UnicodeDecodeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 5
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
