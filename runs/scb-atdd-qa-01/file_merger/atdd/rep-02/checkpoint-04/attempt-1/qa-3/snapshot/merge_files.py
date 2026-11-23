#!/usr/bin/env python3
"""Merge heterogeneous inputs (CSV, TSV, JSONL, Parquet) into one sorted CSV.

Schemas are reconciled across inputs, every cell is cast to the resolved
schema, and rows are external-sorted by key with bounded memory.
"""

import argparse
import csv
import datetime as dt
import gzip
import heapq
import io
import json
import math
import os
import pickle
import re
import shutil
import signal
import sys
import tempfile
import zlib

VALID_TYPES = ("string", "int", "float", "bool", "date", "timestamp")

INT_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|z|[+-]\d{2}(:?\d{2})?)?$"
)
BOOL_TRUE = {"true", "1"}
BOOL_FALSE = {"false", "0"}

CHUNK = 2000  # records per pickle chunk in run files
MERGE_FANIN = 64
INT64_MIN, INT64_MAX = -(1 << 63), (1 << 63) - 1

# exit codes
EXIT_GENERIC = 1
EXIT_FORMAT = 2       # input format cannot be determined
EXIT_KEY = 3          # key column missing from resolved schema
EXIT_INPUT = 5        # malformed input / compression mismatch
EXIT_NESTED = 6       # nested structures in JSONL / Parquet


class CastError(Exception):
    pass


class UserError(Exception):
    def __init__(self, msg, code=EXIT_GENERIC):
        super().__init__(msg)
        self.code = code


# --------------------------------------------------------------------- casting


def parse_int(s):
    t = s.strip()
    if not INT_RE.match(t):
        raise CastError
    return int(t)


def parse_float(s):
    t = s.strip()
    try:
        v = float(t)
    except ValueError:
        raise CastError
    if v != v or v in (float("inf"), float("-inf")):
        raise CastError
    return v


def parse_bool(s):
    t = s.strip().lower()
    if t in BOOL_TRUE:
        return True
    if t in BOOL_FALSE:
        return False
    raise CastError


def parse_date(s):
    t = s.strip()
    if not DATE_RE.match(t):
        raise CastError
    try:
        return dt.date.fromisoformat(t)
    except ValueError:
        raise CastError


def parse_timestamp(s):
    t = s.strip()
    if not (TS_RE.match(t) or DATE_RE.match(t)):
        raise CastError
    if t[-1] in "zZ":
        t = t[:-1] + "+00:00"
    try:
        v = dt.datetime.fromisoformat(t)
    except ValueError:
        raise CastError
    return norm_ts(v)


def norm_ts(v):
    if v.tzinfo is None:
        return v.replace(tzinfo=dt.timezone.utc)
    return v.astimezone(dt.timezone.utc)


def fmt_float(v):
    return repr(v)


def fmt_timestamp(v):
    if v.microsecond:
        return v.strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0") + "Z"
    return v.strftime("%Y-%m-%dT%H:%M:%SZ")


def to_text(v):
    """Render a typed (non-string) value as text."""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return fmt_float(v)
    if isinstance(v, dt.datetime):
        return fmt_timestamp(norm_ts(v))
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, (dict, list, tuple)):
        return _orig_text(v)
    return str(v)


def _ts_out(v):
    return v.strftime("%Y-%m-%dT%H:%M:%S.%f"), fmt_timestamp(v)


def make_caster(typ):
    """Return fn(value) -> (sort_value, output_text); raises CastError.

    `value` is either a raw string (CSV/TSV/JSON string) or a typed Python
    value coming from JSONL or Parquet.
    """
    if typ == "string":
        def c(v):
            t = v if isinstance(v, str) else to_text(v)
            return t, t
        return c
    if typ == "int":
        def c(v):
            if isinstance(v, str):
                n = parse_int(v)
            elif isinstance(v, bool):
                raise CastError
            elif isinstance(v, int):
                n = v
            elif isinstance(v, float) and math.isfinite(v) and v.is_integer():
                n = int(v)
            else:
                raise CastError
            return n, str(n)
        return c
    if typ == "float":
        def c(v):
            if isinstance(v, str):
                f = parse_float(v)
            elif isinstance(v, bool):
                raise CastError
            elif isinstance(v, (int, float)):
                f = float(v)
                if not math.isfinite(f):
                    raise CastError
            else:
                raise CastError
            return f, fmt_float(f)
        return c
    if typ == "bool":
        def c(v):
            if isinstance(v, str):
                b = parse_bool(v)
            elif isinstance(v, bool):
                b = v
            elif isinstance(v, int) and v in (0, 1):
                b = bool(v)
            else:
                raise CastError
            return int(b), ("true" if b else "false")
        return c
    if typ == "date":
        def c(v):
            if isinstance(v, str):
                d = parse_date(v)
            elif isinstance(v, dt.datetime):
                raise CastError
            elif isinstance(v, dt.date):
                d = v
            else:
                raise CastError
            iso = d.isoformat()
            return iso, iso
        return c
    if typ == "timestamp":
        def c(v):
            if isinstance(v, str):
                t = parse_timestamp(v)
            elif isinstance(v, dt.datetime):
                t = norm_ts(v)
            elif isinstance(v, dt.date):
                t = dt.datetime(v.year, v.month, v.day, tzinfo=dt.timezone.utc)
            else:
                raise CastError
            return _ts_out(t)
        return c
    raise UserError(f"unknown type: {typ}")


def _reject_containers(caster):
    def c(v):
        if isinstance(v, (dict, list, tuple)):
            raise CastError
        return caster(v)
    return c


# ---------------------------------------------------------------- nested types
#
# A type is either a primitive name (one of VALID_TYPES), "json", or a tuple:
#   ("struct", ((name, type), ...)), ("array", type), ("map", type)

BUILTIN_ALIASES = {
    "integer": "int", "long": "int", "double": "float", "number": "float",
    "boolean": "bool", "datetime": "timestamp", "timestamptz": "timestamp",
    "text": "string", "varchar": "string", "list": "array",
}


def is_primitive(t):
    return isinstance(t, str) and t in VALID_TYPES


def is_nested_type(t):
    return not is_primitive(t)


def type_str(t):
    if isinstance(t, str):
        return t
    if t[0] == "struct":
        return "struct<" + ",".join(f"{n}:{type_str(ft)}" for n, ft in t[1]) + ">"
    if t[0] == "array":
        return f"array<{type_str(t[1])}>"
    return f"map<string,{type_str(t[1])}>"


def load_aliases(path):
    aliases = {}
    if path:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise UserError(f"cannot read type alias file {path}: {e}", EXIT_FORMAT)
        raw = data.get("aliases") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            raise UserError("type alias file must contain an 'aliases' object", EXIT_FORMAT)
        for k, v in raw.items():
            if not isinstance(v, str):
                raise UserError(f"alias {k!r} must map to a type name", EXIT_FORMAT)
            aliases[k.strip().lower()] = v.strip().lower()
    for k, v in BUILTIN_ALIASES.items():
        aliases[k] = v
    # cycle detection over every alias
    for start in sorted(aliases):
        seen = [start]
        name = start
        while True:
            t = aliases.get(name)
            if t is None or name in VALID_TYPES or name == "json" or "<" in t:
                break
            if t in seen:
                raise UserError(
                    f"type alias cycle: {' -> '.join(seen + [t])}", EXIT_FORMAT)
            seen.append(t)
            name = t
    return aliases


def _split_top(s):
    depth = 0
    for i, ch in enumerate(s):
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        elif ch == "," and depth == 0:
            return s[:i], s[i + 1:]
    return None


def _resolve_name(name, aliases):
    seen = set()
    while True:
        name = name.strip().lower()
        if name in VALID_TYPES or name in ("json", "array", "map", "struct"):
            return name
        if name in seen:
            raise UserError(f"type alias cycle at {name!r}", EXIT_FORMAT)
        seen.add(name)
        if name not in aliases:
            raise UserError(f"unknown type {name!r}", EXIT_FORMAT)
        target = aliases[name]
        if "<" in target:
            return target
        name = target


def parse_type(spec, aliases, depth=0):
    if depth > 64:
        raise UserError("type nesting too deep", EXIT_FORMAT)
    if isinstance(spec, str):
        s = spec.strip().lower()
        if "<" in s:
            if not s.endswith(">"):
                raise UserError(f"invalid type {spec!r}", EXIT_FORMAT)
            base, inner = s.split("<", 1)
            inner = inner[:-1]
            base = _resolve_name(base, aliases)
            if base == "array":
                return ("array", parse_type(inner, aliases, depth + 1))
            if base == "map":
                parts = _split_top(inner)
                if parts is None:
                    raise UserError(f"invalid map type {spec!r}", EXIT_FORMAT)
                if parse_type(parts[0], aliases, depth + 1) != "string":
                    raise UserError(f"map keys must be string in {spec!r}", EXIT_FORMAT)
                return ("map", parse_type(parts[1], aliases, depth + 1))
            raise UserError(f"invalid type {spec!r}", EXIT_FORMAT)
        r = _resolve_name(s, aliases)
        if "<" in r:
            return parse_type(r, aliases, depth + 1)
        if r == "struct":
            return "json"
        if r in ("array", "map"):
            raise UserError(f"type {spec!r} needs an element type", EXIT_FORMAT)
        return r
    if isinstance(spec, dict):
        if "type" in spec and len(spec) == 1:
            return parse_type(spec["type"], aliases, depth + 1)
        if len(spec) != 1:
            raise UserError(f"invalid type {spec!r}", EXIT_FORMAT)
        (kind, body), = spec.items()
        kind = _resolve_name(str(kind), aliases)
        if "<" in kind:
            kind = kind.split("<", 1)[0]
        if kind == "struct":
            fields = body.get("fields") if isinstance(body, dict) else None
            if not isinstance(fields, list):
                raise UserError("struct type needs a 'fields' list", EXIT_FORMAT)
            out = []
            seen = set()
            for f in fields:
                if not isinstance(f, dict) or not isinstance(f.get("name"), str):
                    raise UserError("each struct field needs a 'name'", EXIT_FORMAT)
                if f["name"] in seen:
                    raise UserError(f"duplicate struct field {f['name']!r}", EXIT_FORMAT)
                seen.add(f["name"])
                out.append((f["name"], parse_type(f.get("type", "string"), aliases,
                                                  depth + 1)))
            return ("struct", tuple(out))
        if kind == "array":
            if not isinstance(body, dict) or "element" not in body:
                raise UserError("array type needs an 'element'", EXIT_FORMAT)
            return ("array", parse_type(body["element"], aliases, depth + 1))
        if kind == "map":
            if not isinstance(body, dict) or "value" not in body:
                raise UserError("map type needs a 'value'", EXIT_FORMAT)
            if parse_type(body.get("key", "string"), aliases, depth + 1) != "string":
                raise UserError("map keys must be string", EXIT_FORMAT)
            return ("map", parse_type(body["value"], aliases, depth + 1))
        raise UserError(f"invalid type {spec!r}", EXIT_FORMAT)
    raise UserError(f"invalid type {spec!r}", EXIT_FORMAT)


def canonical_json(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def normalize_json(v):
    """Normalize an arbitrary JSON-like value (for the `json` type)."""
    if isinstance(v, dict):
        return {str(k): normalize_json(v[k]) for k in sorted(v, key=str)}
    if isinstance(v, tuple) and len(v) == 2 and isinstance(v[0], str):
        return [v[0], normalize_json(v[1])]
    if isinstance(v, (list, tuple)):
        return [normalize_json(x) for x in v]
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if v is None or isinstance(v, (str, bool, int, float)):
        return v
    return to_text(v)


class NestedCastFail(Exception):
    def __init__(self, value, typ, path):
        super().__init__(path)
        self.value = value
        self.typ = typ
        self.path = path


def _orig_text(v):
    if isinstance(v, str):
        return v
    if isinstance(v, (dict, list, tuple)):
        try:
            return canonical_json(normalize_json(v))
        except ValueError:
            return str(v)
    return to_text(v)


def make_nested_caster(typ, on_err):
    """Return fn(value, path) -> JSON-able value with canonical ordering."""
    if typ == "json":
        return lambda v, path: normalize_json(v)
    if is_primitive(typ):
        base = make_caster(typ)

        def prim(v, path):
            if isinstance(v, (dict, list, tuple)):
                raise CastError
            sv, ov = base(v)
            if typ in ("int", "float"):
                return sv
            if typ == "bool":
                return bool(sv)
            return ov
        inner = prim
    elif typ[0] == "struct":
        fields = [(n, make_nested_caster(ft, on_err)) for n, ft in typ[1]]

        def inner(v, path):
            if not isinstance(v, dict):
                raise CastError
            return {n: (None if v.get(n) is None else c(v[n], f"{path}.{n}"))
                    for n, c in fields}
    elif typ[0] == "array":
        ec = make_nested_caster(typ[1], on_err)

        def inner(v, path):
            if not isinstance(v, list):
                raise CastError
            return [None if x is None else ec(x, f"{path}.{i}") for i, x in enumerate(v)]
    else:
        vc = make_nested_caster(typ[1], on_err)

        def inner(v, path):
            if isinstance(v, list) and all(isinstance(p, tuple) and len(p) == 2
                                           for p in v):
                v = dict(v)
            if not isinstance(v, dict):
                raise CastError
            out = {}
            for k in sorted(v, key=str):
                x = v[k]
                ks = str(k)
                out[ks] = None if x is None else vc(x, f"{path}[{json.dumps(ks)}]")
            return out

    def c(v, path):
        try:
            return inner(v, path)
        except CastError:
            if on_err == "fail":
                raise NestedCastFail(v, typ, path)
            if on_err == "keep-string":
                return _orig_text(v)
            return None
    return c


# ------------------------------------------------------------------ field paths


def parse_path(p):
    """Split a field path into tokens: ('name', s) | ('idx', n) | ('key', s)."""
    tokens = []
    cur = ""
    i = 0
    after_bracket = False
    n = len(p)
    while i < n:
        ch = p[i]
        if ch == ".":
            if cur:
                tokens.append(("name", cur))
            elif not after_bracket:
                return None
            cur = ""
            after_bracket = False
            i += 1
        elif ch == "[":
            if cur:
                tokens.append(("name", cur))
                cur = ""
            if i + 1 < n and p[i + 1] == '"':
                try:
                    s, end = json.JSONDecoder().raw_decode(p, i + 1)
                except ValueError:
                    return None
                if not isinstance(s, str) or end >= n or p[end] != "]":
                    return None
                tokens.append(("key", s))
                i = end + 1
            else:
                end = p.find("]", i)
                if end < 0 or not p[i + 1:end].isdigit():
                    return None
                tokens.append(("idx", int(p[i + 1:end])))
                i = end + 1
            after_bracket = True
        else:
            cur += ch
            after_bracket = False
            i += 1
    if cur:
        tokens.append(("name", cur))
    elif not after_bracket:
        return None
    if not tokens or tokens[0][0] != "name":
        return None
    return tokens


def resolve_field_path(path, col_index, schema, what):
    """Return (col_idx, steps, leaf_type). steps=() for a plain column."""
    if path in col_index:
        idx = col_index[path]
        return idx, (), schema[idx][1]
    tokens = parse_path(path)
    if tokens is None or tokens[0][1] not in col_index:
        raise UserError(f"{what} column {path!r} not in resolved schema", EXIT_KEY)
    idx = col_index[tokens[0][1]]
    typ = schema[idx][1]
    steps = []
    for kind, val in tokens[1:]:
        if typ == "json":
            raise UserError(f'ERR 3 key column "{path}" does not resolve to a primitive',
                            EXIT_KEY)
        if is_primitive(typ):
            raise UserError(f"{what} column {path!r} not in resolved schema", EXIT_KEY)
        if typ[0] == "struct":
            if kind == "idx":
                raise UserError(f"{what} column {path!r} not in resolved schema", EXIT_KEY)
            ft = dict(typ[1]).get(val)
            if ft is None:
                raise UserError(f"{what} column {path!r} not in resolved schema", EXIT_KEY)
            steps.append(("field", val))
            typ = ft
        elif typ[0] == "array":
            if kind == "idx":
                steps.append(("idx", val))
            elif kind == "name" and val.isdigit():
                steps.append(("idx", int(val)))
            else:
                raise UserError(f"{what} column {path!r}: invalid array index", EXIT_KEY)
            typ = typ[1]
        else:
            if kind == "idx":
                raise UserError(f"{what} column {path!r}: map lookups need [\"key\"]",
                                EXIT_KEY)
            steps.append(("field", val))
            typ = typ[1]
    return idx, tuple(steps), typ


def extract_path(v, steps):
    for kind, s in steps:
        if v is None:
            return None
        if kind == "field":
            v = v.get(s) if isinstance(v, dict) else None
        else:
            v = v[s] if isinstance(v, list) and s < len(v) else None
    return v


# ------------------------------------------------------------------- inference


# When several candidate types remain for a column, pick the most specific
# natural reading: a pure 0/1 column stays int, pure dates stay date.
RESOLVE_ORDER = ("date", "timestamp", "int", "bool", "float")

# Types a declared (typed-source) type can be widened to without loss.
WIDEN = {
    "int": frozenset(("int", "float")),
    "float": frozenset(("float",)),
    "bool": frozenset(("bool",)),
    "date": frozenset(("date", "timestamp")),
    "timestamp": frozenset(("timestamp",)),
    "string": frozenset(),
}


def classify(s):
    """Return the frozenset of types the value can be cast to (empty = string)."""
    t = s.strip()
    out = set()
    if INT_RE.match(t):
        out.update(("int", "float"))
    elif FLOAT_RE.match(t):
        out.add("float")
    if t.lower() in BOOL_TRUE or t.lower() in BOOL_FALSE:
        out.add("bool")
    if DATE_RE.match(t):
        try:
            dt.date.fromisoformat(t)
            out.update(("date", "timestamp"))
        except ValueError:
            pass
    elif TS_RE.match(t):
        try:
            parse_timestamp(t)
            out.add("timestamp")
        except CastError:
            pass
    return frozenset(out)


def combine(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return a & b


def resolve(cands):
    if cands is None:
        return None
    for t in RESOLVE_ORDER:
        if t in cands:
            return t
    return "string"


def value_type(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, dt.datetime):
        return "timestamp"
    if isinstance(v, dt.date):
        return "date"
    return "string"


def join_declared(a, b):
    if a is None:
        return b
    if b is None or a == b:
        return a
    common = WIDEN[a] & WIDEN[b]
    return resolve(common) if common else "string"


class FileInfo:
    """Per-file inference result.

    kind: 'raw' (CSV/TSV), 'jsonl' or 'parquet'.
    types: column -> candidate frozenset (raw) or declared type (typed);
           None means the column only held nulls in this file.
    """

    def __init__(self, kind, types):
        self.kind = kind
        self.types = types

    def support(self, name):
        """Candidate set (empty = string only), or None if no information."""
        t = self.types.get(name)
        if t is None:
            return None
        if self.kind == "raw":
            return t
        return WIDEN[t]

    def natural(self, name):
        t = self.types.get(name)
        if t is None:
            return None
        return resolve(t) if self.kind == "raw" else t


def resolve_raw(name, infos, mode):
    """Checkpoint-1 behaviour for columns that only appear in CSV/TSV inputs."""
    raws = [fi for fi in infos if fi.kind == "raw" and name in fi.types]
    if mode == "loose":
        t = None
        for fi in raws:
            t = combine(t, fi.types[name])
        return resolve(t)
    sets = [fi.types[name] for fi in raws if fi.types[name] is not None]
    seen = {resolve(c) for c in sets}
    if len(seen) == 1:
        return seen.pop()
    if not seen:
        return None
    common = sets[0]
    for c in sets[1:]:
        common = common & c
    return "bool" if seen <= {"int", "bool"} and "bool" in common else "string"


def widen_for_raw(t, name, infos):
    """Widen a typed-source type so it can also hold CSV/TSV values.

    The typed type stays authoritative: it is only widened along lossless
    paths (e.g. int -> float, date -> timestamp) when raw values need it.
    Values that fit no widening are left to --on-type-error.
    """
    for fi in infos:
        if fi.kind != "raw":
            continue
        c = fi.types.get(name)
        if c is None or t in c:
            continue
        common = WIDEN[t] & c
        if common:
            t = resolve(common)
    return t


def resolve_column(name, infos, strategy, mode):
    if strategy == "authoritative":
        for kind in ("parquet", "jsonl"):
            t = None
            for fi in infos:
                if fi.kind == kind:
                    t = join_declared(t, fi.types.get(name))
            if t is not None:
                return widen_for_raw(t, name, infos)
        return resolve_raw(name, infos, mode)
    if strategy == "union":
        cands = None
        for fi in infos:
            cands = combine(cands, fi.support(name))
        return resolve(cands)
    # consensus
    voters = [fi.support(name) for fi in infos]
    voters = [v for v in voters if v is not None]
    if not voters:
        return None
    n = len(voters)
    for t in RESOLVE_ORDER:
        if sum(1 for v in voters if t in v) * 2 > n:
            return t
    return "string"


# ------------------------------------------------------------------- sources


class Source:
    """An input file with a resolved format and compression."""

    def __init__(self, path, fmt, gz, args):
        self.path = path
        self.fmt = fmt
        self.gz = gz
        self.args = args

    @property
    def kind(self):
        return "raw" if self.fmt in ("csv", "tsv") else self.fmt

    def open_text(self):
        if self.gz:
            return gzip.open(self.path, "rt", encoding="utf-8", newline="")
        return open(self.path, "r", encoding="utf-8", newline="")

    def rows(self):
        """Yield (line_no, names, values); values: None for null."""
        if self.fmt == "csv":
            return self._csv_rows()
        if self.fmt == "tsv":
            return self._tsv_rows()
        if self.fmt == "jsonl":
            return self._jsonl_rows()
        return self._parquet_rows()

    # -- CSV
    def _csv_rows(self):
        args = self.args
        null_lit = args.csv_null_literal
        kwargs = dict(delimiter=",", quotechar=args.csv_quotechar, doublequote=True)
        if args.csv_escapechar:
            kwargs["escapechar"] = args.csv_escapechar
        with self.open_text() as f:
            reader = csv.reader(f, **kwargs)
            header = next(reader, None)
            if header is None:
                return
            names = tuple(header)
            n = len(names)
            line_no = 1
            for row in reader:
                line_no += 1
                if not row:
                    continue
                if len(row) < n:
                    row = row + [""] * (n - len(row))
                yield line_no, names, [
                    None if (c == "" or c == null_lit) else c for c in row[:n]]

    # -- TSV
    def _tsv_rows(self):
        null_lit = self.args.csv_null_literal
        def strip_eol(line):
            if line.endswith("\n"):
                line = line[:-1]
            if line.endswith("\r"):
                line = line[:-1]
            return line

        with self.open_text() as f:
            names = None
            line_no = 0
            pending = []
            it = iter(f)

            def next_line():
                if pending:
                    return pending.pop()
                return next(it, None)

            while True:
                raw = next_line()
                if raw is None:
                    break
                line_no += 1
                line = strip_eol(raw)
                if names is None:
                    if line == "":
                        continue
                    names = tuple(line.split("\t"))
                    n = len(names)
                    continue
                if line == "":
                    continue
                if _tsv_open_quote(line):
                    # a CSV-quoted cell spanning several physical lines
                    extra = []
                    joined = line
                    qparts = None
                    while len(extra) < TSV_MAX_JOIN:
                        nxt = next_line()
                        if nxt is None:
                            break
                        extra.append(nxt)
                        joined += "\n" + strip_eol(nxt)
                        if not _tsv_open_quote(joined):
                            try:
                                qparts = next(csv.reader(
                                    [joined], delimiter="\t", quotechar='"',
                                    doublequote=True, strict=True), None)
                            except csv.Error:
                                qparts = None
                            break
                    if qparts is not None and len(qparts) <= n:
                        start = line_no
                        line_no += len(extra)
                        if len(qparts) < n:
                            qparts += [""] * (n - len(qparts))
                        yield start, names, [
                            None if (c == "" or c == null_lit) else c for c in qparts]
                        continue
                    pending.extend(reversed(extra))
                parts = line.split("\t")
                if len(parts) > n and '"' in line:
                    # a CSV-quoted cell containing a tab (standard CSV writer
                    # output with a tab delimiter); otherwise this is an error
                    try:
                        qparts = next(csv.reader([line], delimiter="\t",
                                                 quotechar='"', doublequote=True,
                                                 strict=True), None)
                    except csv.Error:
                        qparts = None
                    if qparts is not None and len(qparts) <= n:
                        parts = qparts
                if len(parts) > n and "\\\t" in line:
                    # backslash-escaped tabs (writer with an escape character)
                    eparts = re.split(r"(?<!\\)((?:\\\\)*)\t", line)
                    # re.split keeps the captured even-backslash runs; rejoin them
                    merged = []
                    for k in range(0, len(eparts), 2):
                        seg = eparts[k]
                        if k + 1 < len(eparts):
                            seg += eparts[k + 1]
                        merged.append(seg)
                    if len(merged) <= n:
                        parts = merged
                if len(parts) > n:
                    raise UserError(
                        f"{self.path}:{line_no}: TSV row has {len(parts)} fields, "
                        f"header has {n} (literal tab inside field?)", EXIT_INPUT)
                if len(parts) < n:
                    parts += [""] * (n - len(parts))
                yield line_no, names, [
                    None if (c == "" or c == null_lit) else c for c in parts]

    # -- JSONL
    def _jsonl_rows(self):
        cache = {}
        allow_nested = bool(self.args.schema)
        with self.open_text() as f:
            line_no = 0
            for line in f:
                line_no += 1
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError as e:
                    raise UserError(f"{self.path}:{line_no}: invalid JSON: {e}", EXIT_INPUT)
                if not isinstance(obj, dict):
                    if isinstance(obj, list):
                        raise UserError(
                            f"{self.path}:{line_no}: expected a flat JSON object, "
                            "got an array", EXIT_NESTED)
                    raise UserError(
                        f"{self.path}:{line_no}: expected a JSON object", EXIT_INPUT)
                keys = tuple(obj.keys())
                names = cache.get(keys)
                if names is None:
                    names = cache.setdefault(keys, keys)
                vals = []
                for k, v in obj.items():
                    if isinstance(v, (dict, list)):
                        if not allow_nested:
                            raise UserError(
                                "ERR 6 nested structure requires provided --schema "
                                f"(file={self.path} line={line_no} field={k!r})",
                                EXIT_NESTED)
                    elif isinstance(v, int) and not isinstance(v, bool):
                        if not (INT64_MIN <= v <= INT64_MAX):
                            v = float(v)
                    elif isinstance(v, float):
                        if not math.isfinite(v):
                            v = None
                        elif v.is_integer() and INT64_MIN <= v <= INT64_MAX:
                            v = int(v)
                    vals.append(v)
                yield line_no, names, vals

    # -- Parquet
    def _parquet_file(self):
        try:
            import pyarrow.parquet as pq
        except ImportError:
            raise UserError("reading Parquet requires the 'pyarrow' package")
        try:
            pf = pq.ParquetFile(self.path)
        except Exception as e:  # pyarrow raises a variety of errors
            raise UserError(f"{self.path}: cannot read Parquet file: {e}", EXIT_INPUT)
        return pf

    def parquet_types(self):
        import pyarrow as pa
        pf = self._parquet_file()
        schema = pf.schema_arrow
        types = {}
        for field in schema:
            t = field.type
            if pa.types.is_dictionary(t):
                t = t.value_type
            if pa.types.is_nested(t):
                if not self.args.schema:
                    raise UserError(
                        "ERR 6 nested structure requires provided --schema "
                        f"(file={self.path} column={field.name!r})", EXIT_NESTED)
                types[field.name] = "json"
            elif pa.types.is_null(t):
                types[field.name] = None
            elif pa.types.is_boolean(t):
                types[field.name] = "bool"
            elif pa.types.is_integer(t):
                types[field.name] = "int"
            elif pa.types.is_floating(t) or pa.types.is_decimal(t):
                types[field.name] = "float"
            elif pa.types.is_date(t):
                types[field.name] = "date"
            elif pa.types.is_timestamp(t):
                types[field.name] = "timestamp"
            else:
                types[field.name] = "string"
        return pf, types

    def _parquet_rows(self):
        import decimal
        pf, _ = self.parquet_types()
        names = tuple(pf.schema_arrow.names)
        md = pf.metadata
        row_bytes = 64
        if md is not None and md.num_rows > 0:
            total = sum(md.row_group(i).total_byte_size for i in range(md.num_row_groups))
            row_bytes = max(1, total // md.num_rows)
        target = self.args.parquet_row_group_bytes or (8 << 20)
        mem_cap = max(1 << 20, self.args.memory_limit_mb * (1 << 20) // 8)
        batch_rows = max(1, min(target, mem_cap) // row_bytes)
        batch_rows = min(batch_rows, 65536)
        line_no = 0
        for batch in pf.iter_batches(batch_size=batch_rows):
            cols = [batch.column(i).to_pylist() for i in range(batch.num_columns)]
            for vals in zip(*cols):
                line_no += 1
                out = []
                for v in vals:
                    if isinstance(v, (dict, list)):
                        v = _clean_parquet(v)
                    elif isinstance(v, decimal.Decimal):
                        v = float(v)
                    elif isinstance(v, (bytes, bytearray)):
                        v = bytes(v).decode("utf-8", errors="replace")
                    elif v is not None and not isinstance(
                            v, (str, bool, int, float, dt.date)):
                        v = str(v)
                    elif isinstance(v, float) and not math.isfinite(v):
                        v = None
                    out.append(v)
                yield line_no, names, out
        if not names:
            return


TSV_MAX_JOIN = 10000


def _tsv_open_quote(line):
    """True if the line ends inside a CSV-quoted (tab-delimited) cell."""
    inq = False
    at_start = True
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if inq:
            if ch == '"':
                if i + 1 < n and line[i + 1] == '"':
                    i += 1
                else:
                    inq = False
        elif ch == "\t":
            at_start = True
            i += 1
            continue
        elif ch == '"' and at_start:
            inq = True
        at_start = False
        i += 1
    return inq


def _py_literal_to_json(v, depth=0):
    if depth > 200:
        raise ValueError("too deep")
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if not math.isfinite(v):
            raise ValueError("non-finite")
        return v
    if isinstance(v, (list, tuple)):
        return [_py_literal_to_json(x, depth + 1) for x in v]
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if not isinstance(k, str):
                raise ValueError("non-string key")
            out[k] = _py_literal_to_json(x, depth + 1)
        return out
    raise ValueError("unsupported literal")


def _parse_py_literal(s):
    """Parse a Python container literal (str(dict)/str(list)) as JSON data."""
    t = s.strip()
    if not t or t[0] not in "{[(" or len(t) > (1 << 20):
        raise ValueError("not a Python literal")
    import ast
    try:
        v = ast.literal_eval(t)
    except Exception:
        raise ValueError("not a Python literal")
    if not isinstance(v, (dict, list, tuple)):
        raise ValueError("not a Python literal")
    return _py_literal_to_json(v)


def _unquote_csv_cell(s):
    """Undo standard CSV quoting ("...", inner quotes doubled); None if not quoted."""
    t = s.strip()
    if len(t) < 2 or t[0] != '"' or t[-1] != '"':
        return None
    inner = t[1:-1]
    if inner.replace('""', "").count('"'):
        return None
    return inner.replace('""', '"')


def _parse_json_cell(s, allow_csv_quoted):
    """Parse a CSV/TSV cell holding a JSON literal.

    TSV has no quoting of its own, but files produced by standard CSV writers
    with a tab delimiter wrap cells containing double quotes in CSV quoting.
    For nested/json targets, such a cell is unquoted when it is not valid JSON.
    """
    try:
        return json.loads(s)
    except ValueError:
        u = _unquote_csv_cell(s) if allow_csv_quoted else None
        if u is not None:
            try:
                return json.loads(u)
            except ValueError:
                pass
        if "\\" in s:
            # backslash-escaped TSV (writer with no quoting and an escape
            # character): every special character is preceded by a backslash
            try:
                return json.loads(_unescape_backslashes(s))
            except ValueError:
                pass
        # cells written by generic tooling from Python objects (str(dict))
        for cand in (s, u):
            if cand is not None:
                try:
                    return _parse_py_literal(cand)
                except ValueError:
                    pass
        raise


def _unescape_backslashes(s):
    return re.sub(r"\\(.)", lambda m: m.group(1), s, flags=re.S)


def _clean_parquet(v):
    import decimal
    if isinstance(v, dict):
        return {k: _clean_parquet(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean_parquet(x) for x in v]
    if isinstance(v, tuple):
        return tuple(_clean_parquet(x) for x in v)
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", errors="replace")
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if v is not None and not isinstance(v, (str, bool, int, float, dt.date)):
        return str(v)
    return v


EXT_FORMATS = {".csv": "csv", ".tsv": "tsv", ".jsonl": "jsonl",
               ".ndjson": "jsonl", ".parquet": "parquet"}


def read_magic(path, n=4):
    with open(path, "rb") as f:
        return f.read(n)


def detect_source(path, args):
    magic = read_magic(path)
    lower = path.lower()
    base = lower[:-3] if lower.endswith(".gz") else lower
    if args.compression == "gzip":
        gz = True
    elif args.compression == "none":
        gz = False
    else:
        gz = lower.endswith(".gz")
    is_gzip_data = magic[:2] == b"\x1f\x8b"
    if gz and not is_gzip_data:
        raise UserError(f"{path}: expected gzip-compressed data", EXIT_INPUT)
    if not gz and is_gzip_data:
        raise UserError(f"{path}: data is gzip-compressed but compression is "
                        f"'{args.compression}'", EXIT_INPUT)

    fmt = args.input_format
    if fmt == "auto":
        ext = os.path.splitext(base)[1]
        fmt = EXT_FORMATS.get(ext)
        if fmt is None:
            if not gz and magic == b"PAR1":
                fmt = "parquet"
            else:
                raise UserError(f"{path}: cannot determine input format", EXIT_FORMAT)
    if fmt == "parquet":
        if gz:
            raise UserError(f"{path}: gzip-compressed Parquet is not supported", EXIT_INPUT)
        if magic != b"PAR1":
            raise UserError(f"{path}: not a Parquet file", EXIT_INPUT)
    return Source(path, fmt, gz, args)


def scan_source(src):
    """Collect per-column type information for one input."""
    if src.fmt == "parquet":
        _, types = src.parquet_types()
        return FileInfo("parquet", types)
    types = {}
    if src.kind == "raw":
        for _, names, vals in src.rows():
            if not types:
                types = {n: None for n in names}
            for n, v in zip(names, vals):
                if v is None:
                    continue
                cur = types[n]
                if cur is not None and not cur:
                    continue
                types[n] = combine(cur, classify(v))
        if not types:
            # header-only file still contributes its columns
            types = header_names(src)
        return FileInfo("raw", types)
    for _, names, vals in src.rows():
        for n, v in zip(names, vals):
            if n not in types:
                types[n] = None
            if v is None:
                continue
            types[n] = join_declared(types[n], value_type(v))
    return FileInfo("jsonl", types)


def header_names(src):
    """Columns of a CSV/TSV file that has a header but no data rows."""
    with src.open_text() as f:
        if src.fmt == "tsv":
            for line in f:
                line = line.rstrip("\n").rstrip("\r")
                if line:
                    return {n: None for n in line.split("\t")}
            return {}
        kwargs = dict(delimiter=",", quotechar=src.args.csv_quotechar, doublequote=True)
        if src.args.csv_escapechar:
            kwargs["escapechar"] = src.args.csv_escapechar
        header = next(csv.reader(f, **kwargs), None)
        return {n: None for n in header} if header else {}


def infer_schema(sources, args):
    infos = [scan_source(s) for s in sources]
    names = set()
    for fi in infos:
        names.update(fi.types)
    return [(n, resolve_column(n, infos, args.schema_strategy, args.infer) or "string")
            for n in sorted(names)]


def load_schema(path, aliases):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise UserError(f"cannot read schema {path}: {e}")
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list) or not cols:
        raise UserError("schema must contain a non-empty 'columns' list")
    result = []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or "name" not in c:
            raise UserError("each schema column needs a 'name'")
        typ = parse_type(c.get("type", "string"), aliases)
        if c["name"] in seen:
            raise UserError(f"duplicate column {c['name']!r} in schema")
        seen.add(c["name"])
        result.append((c["name"], typ))
    return result


# ---------------------------------------------------------------- run storage


def write_run(records, tmpdir, idx):
    path = os.path.join(tmpdir, f"run-{idx:06d}.bin")
    with open(path, "wb") as f:
        for i in range(0, len(records), CHUNK):
            pickle.dump(records[i:i + CHUNK], f, protocol=pickle.HIGHEST_PROTOCOL)
    return path


def read_run(path):
    with open(path, "rb") as f:
        while True:
            try:
                chunk = pickle.load(f)
            except EOFError:
                return
            yield from chunk


def merge_runs(paths, reverse):
    iters = [read_run(p) for p in paths]
    return heapq.merge(*iters, key=lambda r: r[0], reverse=reverse)


# ----------------------------------------------------------------------- main


def build_parser():
    p = argparse.ArgumentParser(description="Merge and sort CSV/TSV/JSONL/Parquet files.")
    p.add_argument("--output", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--desc", action="store_true")
    p.add_argument("--schema")
    p.add_argument("--type-alias-file")
    p.add_argument("--infer", choices=["strict", "loose"], default="strict")
    p.add_argument("--schema-strategy", choices=["authoritative", "consensus", "union"],
                   default="authoritative")
    p.add_argument("--on-type-error", choices=["coerce-null", "fail", "keep-string"],
                   default="coerce-null")
    p.add_argument("--memory-limit-mb", type=int, default=256)
    p.add_argument("--temp-dir")
    p.add_argument("--csv-quotechar", default='"')
    p.add_argument("--csv-escapechar", default=None)
    p.add_argument("--csv-null-literal", default="")
    p.add_argument("--input-format", choices=["auto", "csv", "tsv", "jsonl", "parquet"],
                   default="auto")
    p.add_argument("--compression", choices=["auto", "none", "gzip"], default="auto")
    p.add_argument("--parquet-row-group-bytes", type=int, default=None)
    p.add_argument("--partition-by")
    p.add_argument("--max-rows-per-file", type=int, default=None)
    p.add_argument("--max-bytes-per-file", type=int, default=None)
    p.add_argument("inputs", nargs="+")
    return p


def run(args):
    if len(args.csv_quotechar) != 1:
        raise UserError("--csv-quotechar must be a single character")
    if args.csv_escapechar is not None and len(args.csv_escapechar) != 1:
        raise UserError("--csv-escapechar must be a single character")
    if args.memory_limit_mb <= 0:
        raise UserError("--memory-limit-mb must be positive")
    if args.parquet_row_group_bytes is not None and args.parquet_row_group_bytes <= 0:
        raise UserError("--parquet-row-group-bytes must be positive")
    if args.max_rows_per_file is not None and args.max_rows_per_file <= 0:
        raise UserError("--max-rows-per-file must be positive")
    if args.max_bytes_per_file is not None and args.max_bytes_per_file <= 0:
        raise UserError("--max-bytes-per-file must be positive")
    part_cols = []
    if args.partition_by is not None:
        part_cols = [c.strip() for c in args.partition_by.split(",")]
        if not part_cols or any(not c for c in part_cols):
            raise UserError("invalid --partition-by")
    dir_mode = bool(part_cols) or args.max_rows_per_file is not None \
        or args.max_bytes_per_file is not None
    if dir_mode and args.output == "-":
        raise UserError("--output must be a directory path (not '-') when "
                        "partitioning options are used")
    for p in args.inputs:
        if not os.path.isfile(p):
            raise UserError(f"input file not found: {p}")

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(not k for k in keys):
        raise UserError("invalid --key")

    sources = [detect_source(p, args) for p in args.inputs]

    if args.schema:
        schema = load_schema(args.schema, load_aliases(args.type_alias_file))
        # fail early on nested Parquet schemas
        for s in sources:
            if s.fmt == "parquet":
                s.parquet_types()
    else:
        schema = infer_schema(sources, args)
    col_names = [n for n, _ in schema]
    col_index = {n: i for i, n in enumerate(col_names)}
    if args.type_alias_file and not args.schema:
        load_aliases(args.type_alias_file)

    def resolve_all(paths, what):
        out = []
        for path in paths:
            idx, steps, leaf = resolve_field_path(path, col_index, schema, what)
            if not is_primitive(leaf):
                raise UserError(
                    f'ERR 3 key column "{path}" does not resolve to a primitive', EXIT_KEY)
            out.append((idx, steps, make_caster(leaf)))
        return out

    key_specs = resolve_all(keys, "key")
    part_specs = resolve_all(part_cols, "partition")
    part_idx = part_specs
    on_err = args.on_type_error
    nested_cols = [is_nested_type(t) for _, t in schema]
    casters = [make_nested_caster(t, on_err) if nested_cols[i]
               else _reject_containers(make_caster(t))
               for i, (_, t) in enumerate(schema)]
    ncols = len(schema)
    null_lit = args.csv_null_literal

    def path_sort(steps, leaf_caster, sortv, pyvals, out, idx):
        """Return (sort_tuple, text) for a field path; text None when null."""
        if not steps:
            sv = sortv[idx]
            return (sv if sv is not None else (0,)), (out[idx] if sv is not None else None)
        v = extract_path(pyvals[idx], steps)
        if v is None:
            return (0,), None
        try:
            ssv, ov = leaf_caster(v)
            return (1, ssv), ov
        except CastError:
            t = to_text(v)
            return (2, t), t
    reverse = args.desc
    seq_sign = -1 if reverse else 1

    budget = max(1 << 20, args.memory_limit_mb * (1 << 20) // 4)

    tmpdir = None
    runs = []
    buf = []
    buf_bytes = 0
    seq = 0
    try:
        for src in sources:
            mappings = {}
            for line_no, names, vals in src.rows():
                mapping = mappings.get(names)
                if mapping is None:
                    mapping = [(i, col_index[h]) for i, h in enumerate(names)
                               if h in col_index]
                    mappings[names] = mapping
                out = [null_lit] * ncols
                sortv = [None] * ncols
                pyvals = [None] * ncols
                for srci, dst in mapping:
                    v = vals[srci]
                    if v is None:
                        continue
                    if nested_cols[dst]:
                        name, typ = schema[dst]
                        if isinstance(v, str) and src.kind == "raw":
                            try:
                                v = _parse_json_cell(v, src.fmt == "tsv")
                            except ValueError:
                                if on_err == "fail":
                                    raise UserError(
                                        f'ERR 4 cannot cast {json.dumps(v)} to '
                                        f'{type_str(typ)} in field "{name}" '
                                        f'(file={src.path} line={line_no})', 4)
                                if on_err == "keep-string":
                                    sortv[dst] = (2, v)
                                    out[dst] = v
                                continue
                            if v is None:
                                continue
                        try:
                            pv = casters[dst](v, name)
                        except NestedCastFail as e:
                            raise UserError(
                                f'ERR 4 cannot cast {json.dumps(_orig_text(e.value))} to '
                                f'{type_str(e.typ)} in field "{e.path}" '
                                f'(file={src.path} line={line_no})', 4)
                        except ValueError as e:
                            raise UserError(f"{src.path}:{line_no}: {e}", EXIT_INPUT)
                        if pv is None:
                            continue
                        pyvals[dst] = pv
                        t = pv if isinstance(pv, str) and typ != "json" \
                            else canonical_json(pv)
                        sortv[dst] = (1, t)
                        out[dst] = t
                        continue
                    try:
                        sv, ov = casters[dst](v)
                        sortv[dst] = (1, sv)
                        out[dst] = ov
                    except CastError:
                        if on_err == "fail":
                            raise UserError(
                                f"{src.path}:{line_no}: cannot cast {v!r} to "
                                f"{schema[dst][1]} for column {schema[dst][0]!r}")
                        if on_err == "keep-string":
                            t = to_text(v)
                            sortv[dst] = (2, t)
                            out[dst] = t
                key = tuple(path_sort(st, kc, sortv, pyvals, out, i)[0]
                            for i, st, kc in key_specs)
                if part_specs:
                    segs = []
                    for pname, (i, st, kc) in zip(part_cols, part_specs):
                        _, txt = path_sort(st, kc, sortv, pyvals, out, i)
                        segs.append(f"{pname}=" + (encode_segment(txt)
                                                   if txt is not None else "_null"))
                    key = ("/".join(segs),) + key
                buf.append(((key, seq * seq_sign), out))
                seq += 1
                buf_bytes += 200 + sum(len(c) for c in out) * 2
                if buf_bytes >= budget:
                    buf.sort(key=lambda r: r[0], reverse=reverse)
                    if tmpdir is None:
                        tmpdir = tempfile.mkdtemp(prefix="merge_files-", dir=args.temp_dir)
                    runs.append(write_run(buf, tmpdir, len(runs)))
                    buf = []
                    buf_bytes = 0

        buf.sort(key=lambda r: r[0], reverse=reverse)
        if runs:
            if buf:
                runs.append(write_run(buf, tmpdir, len(runs)))
            buf = []
            counter = len(runs)
            while len(runs) > MERGE_FANIN:
                new_runs = []
                for i in range(0, len(runs), MERGE_FANIN):
                    group = runs[i:i + MERGE_FANIN]
                    path = os.path.join(tmpdir, f"run-{counter:06d}.bin")
                    counter += 1
                    with open(path, "wb") as fo:
                        chunk = []
                        for rec in merge_runs(group, reverse):
                            chunk.append(rec)
                            if len(chunk) >= CHUNK:
                                pickle.dump(chunk, fo, protocol=pickle.HIGHEST_PROTOCOL)
                                chunk = []
                        if chunk:
                            pickle.dump(chunk, fo, protocol=pickle.HIGHEST_PROTOCOL)
                    for g in group:
                        os.remove(g)
                    new_runs.append(path)
                runs = new_runs
            records = merge_runs(runs, reverse)
        else:
            records = iter(buf)

        if dir_mode:
            write_dir_output(args.output, col_names, records, bool(part_idx),
                             args.max_rows_per_file, args.max_bytes_per_file)
        else:
            write_output(args.output, col_names, records)
    finally:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)


def _write_csv(fo, header, records):
    w = csv.writer(fo, delimiter=",", quotechar='"', doublequote=True,
                   lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow(header)
    for _, out in records:
        w.writerow(out)
    fo.flush()


def write_output(dest, header, records):
    if dest == "-":
        fo = sys.stdout
        try:
            fo.reconfigure(newline="", encoding="utf-8")
        except (AttributeError, ValueError):
            pass
        _write_csv(fo, header, records)
        return
    d = os.path.dirname(os.path.abspath(dest))
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(dest) + ".", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fo:
            _write_csv(fo, header, records)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


_SAFE = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")


def encode_segment(value):
    return "".join(chr(b) if b in _SAFE else f"%{b:02X}" for b in value.encode("utf-8"))


class _LineFormatter:
    def __init__(self):
        self.buf = io.StringIO()
        self.w = csv.writer(self.buf, delimiter=",", quotechar='"', doublequote=True,
                            lineterminator="\n", quoting=csv.QUOTE_MINIMAL)

    def __call__(self, row):
        self.buf.seek(0)
        self.buf.truncate()
        self.w.writerow(row)
        return self.buf.getvalue().encode("utf-8")


class _ShardWriter:
    """Writes rows to part-NNNNN.csv files in one directory, honoring limits."""

    def __init__(self, directory, header_bytes, max_rows, max_bytes):
        self.dir = directory
        self.header = header_bytes
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self.index = 0
        self.fo = None
        self.rows = 0
        self.size = 0

    def _open(self):
        os.makedirs(self.dir, exist_ok=True)
        path = os.path.join(self.dir, f"part-{self.index:05d}.csv")
        self.index += 1
        self.fo = open(path, "wb")
        self.fo.write(self.header)
        self.rows = 0
        self.size = len(self.header)

    def write(self, line):
        if self.fo is not None and self.rows > 0:
            if (self.max_rows is not None and self.rows + 1 > self.max_rows) or \
                    (self.max_bytes is not None and self.size + len(line) > self.max_bytes):
                self.close()
        if self.fo is None:
            self._open()
        self.fo.write(line)
        self.rows += 1
        self.size += len(line)

    def close(self):
        if self.fo is not None:
            self.fo.close()
            self.fo = None

    def finish_empty(self):
        if self.index == 0:
            self._open()
        self.close()


def write_dir_output(dest, header, records, partitioned, max_rows, max_bytes):
    dest = os.path.abspath(dest)
    parent = os.path.dirname(dest)
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="." + os.path.basename(dest) + ".", suffix=".tmp",
                           dir=parent)
    fmt = _LineFormatter()
    header_bytes = fmt(header)
    try:
        writer = None
        current = None
        for rec in records:
            if partitioned:
                part = rec[0][0][0]
                if writer is None or part != current:
                    if writer is not None:
                        writer.close()
                    current = part
                    writer = _ShardWriter(os.path.join(tmp, *part.split("/")),
                                          header_bytes, max_rows, max_bytes)
            elif writer is None:
                writer = _ShardWriter(tmp, header_bytes, max_rows, max_bytes)
            writer.write(fmt(rec[1]))
        if writer is not None:
            writer.close()
        elif not partitioned:
            _ShardWriter(tmp, header_bytes, max_rows, max_bytes).finish_empty()
        backup = None
        if os.path.lexists(dest):
            if os.path.isdir(dest) and not os.path.islink(dest):
                backup = tempfile.mkdtemp(prefix="." + os.path.basename(dest) + ".",
                                          suffix=".old", dir=parent)
                os.rmdir(backup)
                os.rename(dest, backup)
            else:
                os.remove(dest)
        os.rename(tmp, dest)
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
    except BaseException:
        if writer is not None:
            writer.close()
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _on_signal(signum, frame):
    raise SystemExit(128 + signum)


def main(argv=None):
    for s in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if s is not None:
            try:
                signal.signal(s, _on_signal)
            except (ValueError, OSError):
                pass
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except UserError as e:
        msg = str(e)
        print(msg if msg.startswith("ERR ") else f"error: {msg}", file=sys.stderr)
        return e.code
    except csv.Error as e:
        print(f"error: CSV parse error: {e}", file=sys.stderr)
        return EXIT_GENERIC
    except UnicodeDecodeError as e:
        print(f"error: input is not valid UTF-8: {e}", file=sys.stderr)
        return EXIT_GENERIC
    except (gzip.BadGzipFile, EOFError, zlib.error) as e:
        print(f"error: corrupt gzip input: {e}", file=sys.stderr)
        return EXIT_INPUT
    except BrokenPipeError:
        return EXIT_GENERIC
    return 0


if __name__ == "__main__":
    sys.exit(main())
