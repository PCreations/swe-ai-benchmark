#!/usr/bin/env python3
"""Merge multiple CSV files, align their schemas and output one globally sorted CSV.

Uses an external merge sort (sorted runs spilled to a temp directory) so that
inputs larger than ``--memory-limit-mb`` can be processed.
"""
import argparse
import csv
import gzip
import heapq
import json
import os
import pickle
import re
import shutil
import sys
import tempfile
import zlib
from datetime import date, datetime, timezone

TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Inference priority (highest first).
PRIORITY = ("timestamp", "date", "bool", "int", "float")

TRUE_VALUES = {"true", "t", "yes", "y", "1"}
FALSE_VALUES = {"false", "f", "no", "n", "0"}
INT_RE = re.compile(r"^[+-]?\d+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")

csv.field_size_limit(min(sys.maxsize, 2**31 - 1))


class MergeError(Exception):
    def __init__(self, msg, code=1):
        super().__init__(msg)
        self.code = code


class CastError(Exception):
    pass


# ---------------------------------------------------------------- casting

def parse_int(s):
    s = s.strip()
    if not INT_RE.match(s):
        raise CastError
    return int(s)


def parse_float(s):
    s = s.strip()
    try:
        v = float(s)
    except ValueError:
        raise CastError
    if v != v or s.lower().lstrip("+-") in ("inf", "infinity"):
        raise CastError
    return v


def parse_bool(s):
    low = s.strip().lower()
    if low in TRUE_VALUES:
        return True
    if low in FALSE_VALUES:
        return False
    raise CastError


def parse_date(s):
    s = s.strip()
    if not DATE_RE.match(s):
        raise CastError
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise CastError


def parse_timestamp(s):
    s = s.strip()
    if not TS_RE.match(s):
        raise CastError
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise CastError
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def infer_bool(s):
    # During inference, 1/0 are treated as integers rather than booleans.
    # Single-character tokens (0/1/t/f/y/n) are not inferred as bool.
    if len(s.strip()) <= 1:
        raise CastError
    return parse_bool(s)


PARSERS = {
    "string": lambda s: s,
    "int": parse_int,
    "float": parse_float,
    "bool": parse_bool,
    "date": parse_date,
    "timestamp": parse_timestamp,
}


INFER_PARSERS = dict(PARSERS, bool=infer_bool)


def format_value(typ, v):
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
        base = v.strftime("%Y-%m-%dT%H:%M:%S")
        if v.microsecond:
            base += ".%06d" % v.microsecond
        return base + "Z"
    raise ValueError(typ)


# ---------------------------------------------------------------- input sources
#
# Every source yields (lineno, record) where record maps column name -> cell.
# A cell is None (missing / null), a str (raw text, subject to inference and
# parsing) or an already typed Python value (int, float, bool, date, datetime).

FORMAT_EXT = {".csv": "csv", ".tsv": "tsv", ".jsonl": "jsonl", ".ndjson": "jsonl",
              ".parquet": "parquet"}
GZIP_MAGIC = b"\x1f\x8b"
PARQUET_MAGIC = b"PAR1"
INT64_MIN, INT64_MAX = -(2 ** 63), 2 ** 63 - 1


def read_magic(path, gz, n=4):
    try:
        if gz:
            with gzip.open(path, "rb") as fh:
                return fh.read(n)
        with open(path, "rb") as fh:
            return fh.read(n)
    except (OSError, EOFError) as e:
        raise MergeError(f"{path}: cannot read input: {e}", 5)


class Source:
    def __init__(self, path, fmt, gz):
        self.path = path
        self.fmt = fmt
        self.gz = gz
        self.local_path = path  # parquet: decompressed copy for gzip inputs

    @property
    def typed(self):
        return self.fmt in ("jsonl", "parquet")


def detect_source(path, opts):
    name = os.path.basename(path).lower()
    has_gz = name.endswith(".gz")
    base = name[:-3] if has_gz else name
    with open(path, "rb") as fh:
        head = fh.read(4)
    is_gzip = head[:2] == GZIP_MAGIC
    if opts.compression == "gzip":
        gz = True
    elif opts.compression == "none":
        gz = False
    else:
        gz = has_gz
    if gz and not is_gzip:
        raise MergeError(f"{path}: expected gzip-compressed input but the file is not gzip", 5)
    if not gz and opts.compression == "auto" and is_gzip:
        raise MergeError(f"{path}: file is gzip-compressed but has no .gz suffix "
                         "(use --compression gzip)", 5)
    if opts.input_format != "auto":
        fmt = opts.input_format
    else:
        fmt = FORMAT_EXT.get(os.path.splitext(base)[1])
        if fmt is None:
            magic = read_magic(path, gz) if gz else head
            if magic[:4] == PARQUET_MAGIC:
                fmt = "parquet"
            else:
                raise MergeError(f"{path}: cannot determine input format from extension "
                                 "(use --input-format)", 2)
    return Source(path, fmt, gz)


def open_text(src):
    if src.gz:
        return gzip.open(src.path, "rt", encoding="utf-8", newline="")
    return open(src.path, "r", encoding="utf-8", newline="")


def iter_csv(src, dialect, null_literal):
    with open_text(src) as fh:
        reader = csv.reader(fh, **dialect)
        header = next(reader, None)
        if header is None:
            return
        idx = {}
        for i, n in enumerate(header):
            idx.setdefault(n, i)
        items = list(idx.items())
        for row in reader:
            if not row:
                continue
            n_cells = len(row)
            rec = {}
            for n, i in items:
                cell = row[i] if i < n_cells else ""
                rec[n] = None if (cell == "" or cell == null_literal) else cell
            yield reader.line_num, rec


def iter_tsv(src, null_literal):
    with open_text(src) as fh:
        header = None
        lineno = 0
        for line in fh:
            lineno += 1
            if line.endswith("\n"):
                line = line[:-1]
            if line.endswith("\r"):
                line = line[:-1]
            if header is None:
                header = line.split("\t")
                idx = {}
                for i, n in enumerate(header):
                    idx.setdefault(n, i)
                items = list(idx.items())
                width = len(header)
                continue
            if line == "":
                continue
            row = line.split("\t")
            if len(row) > width:
                raise MergeError(f"{src.path}:{lineno}: row has {len(row)} fields but "
                                 f"header has {width} (tabs are not allowed inside TSV fields)", 5)
            n_cells = len(row)
            rec = {}
            for n, i in items:
                cell = row[i] if i < n_cells else ""
                rec[n] = None if (cell == "" or cell == null_literal) else cell
            yield lineno, rec


def _json_number(v):
    if isinstance(v, int) and not (INT64_MIN <= v <= INT64_MAX):
        return float(v)
    return v


def _bad_json_constant(name):
    raise ValueError(f"invalid JSON constant {name}")


def _fix_json_ints(v):
    if type(v) is int:
        return _json_number(v)
    if isinstance(v, dict):
        return {k: _fix_json_ints(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_fix_json_ints(x) for x in v]
    return v


NESTED_NO_SCHEMA = "nested structure requires provided --schema"


def iter_jsonl(src, allow_nested=False):
    loads = json.JSONDecoder(parse_constant=_bad_json_constant).decode
    with open_text(src) as fh:
        lineno = 0
        for line in fh:
            lineno += 1
            if not line.strip():
                continue
            try:
                obj = loads(line)
            except ValueError as e:
                raise MergeError(f"{src.path}:{lineno}: invalid JSON: {e}", 5)
            if not isinstance(obj, dict):
                raise MergeError(f"{src.path}:{lineno}: each JSONL line must be a JSON object", 5)
            for k, v in obj.items():
                if isinstance(v, (dict, list)):
                    if not allow_nested:
                        raise MergeError(f"{src.path}:{lineno}: field {k!r}: "
                                         f"{NESTED_NO_SCHEMA}", 6)
                    obj[k] = _fix_json_ints(v)
                elif type(v) is int:
                    obj[k] = _json_number(v)
            yield lineno, obj


# --- parquet

def _pa():
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as e:  # pragma: no cover
        raise MergeError(f"pyarrow is required to read Parquet input: {e}", 1)
    return pa, pq


def parquet_type(pa, t):
    """Map an arrow type to a merge type, or None if nested."""
    types = pa.types
    if types.is_dictionary(t):
        return parquet_type(pa, t.value_type)
    if types.is_nested(t):
        return None
    if types.is_boolean(t):
        return "bool"
    if types.is_integer(t):
        return "int"
    if types.is_floating(t) or types.is_decimal(t):
        return "float"
    if types.is_date(t):
        return "date"
    if types.is_timestamp(t):
        return "timestamp"
    return "string"


def open_parquet(src, work_dir, allow_nested=False):
    pa, pq = _pa()
    if src.gz and src.local_path == src.path:
        fd, tmp = tempfile.mkstemp(prefix="pq-", suffix=".parquet", dir=work_dir)
        try:
            with os.fdopen(fd, "wb") as out, gzip.open(src.path, "rb") as inp:
                shutil.copyfileobj(inp, out, 1024 * 1024)
        except (OSError, EOFError) as e:
            raise MergeError(f"{src.path}: cannot decompress: {e}", 5)
        src.local_path = tmp
    try:
        pf = pq.ParquetFile(src.local_path)
    except Exception as e:  # pyarrow raises ArrowInvalid / OSError
        raise MergeError(f"{src.path}: not a valid Parquet file: {e}", 5)
    schema = pf.schema_arrow
    cols = []
    for field in schema:
        t = parquet_type(pa, field.type)
        if t is None:
            if not allow_nested:
                raise MergeError(f"{src.path}: Parquet column {field.name!r} "
                                 f"({field.type}): {NESTED_NO_SCHEMA}", 6)
            t = "nested"
        cols.append((field.name, t))
    return pf, cols


def parquet_columns(src, work_dir):
    return open_parquet(src, work_dir)[1]


def arrow_to_py(pa, v, t):
    """Convert a to_pylist() value of arrow type t (maps become dicts)."""
    if v is None:
        return None
    types = pa.types
    if types.is_dictionary(t):
        return arrow_to_py(pa, v, t.value_type)
    if types.is_map(t):
        return {_to_str(k): arrow_to_py(pa, x, t.item_type) for k, x in v}
    if types.is_struct(t):
        return {t.field(i).name: arrow_to_py(pa, v.get(t.field(i).name), t.field(i).type)
                for i in range(t.num_fields)}
    if types.is_list(t) or types.is_large_list(t) or types.is_fixed_size_list(t):
        return [arrow_to_py(pa, x, t.value_type) for x in v]
    if isinstance(v, bytes):
        return _to_str(v)
    if types.is_decimal(t):
        return float(v)
    if isinstance(v, (datetime, date, bool, int, float, str)):
        return v
    return str(v)


def iter_parquet(src, work_dir, row_group_bytes, allow_nested=False):
    pa, pq = _pa()
    pf, cols = open_parquet(src, work_dir, allow_nested)
    md = pf.metadata
    rows_total = md.num_rows or 0
    bytes_total = sum(md.row_group(i).total_byte_size for i in range(md.num_row_groups))
    avg = max(1, bytes_total // rows_total) if rows_total else 64
    batch_rows = max(1, min(65536, row_group_bytes // avg))
    names = [n for n, _ in cols]
    seen = {}
    pick = []  # first occurrence of each column name
    for i, n in enumerate(names):
        if n not in seen:
            seen[n] = i
            pick.append((n, i))
    lineno = 0
    for rg in range(pf.num_row_groups):
        for batch in pf.iter_batches(batch_size=batch_rows, row_groups=[rg]):
            columns = []
            for n, i in pick:
                arr = batch.column(i)
                t = arr.type
                if pa.types.is_dictionary(t):
                    arr = arr.dictionary_decode()
                    t = arr.type
                if pa.types.is_timestamp(t) and t.unit == "ns":
                    arr = arr.cast(pa.timestamp("us", t.tz), safe=False)
                vals = arr.to_pylist()
                ct = cols[i][1]
                if ct == "nested":
                    vals = [arrow_to_py(pa, v, t) for v in vals]
                elif ct == "string":
                    vals = [_to_str(v) for v in vals]
                elif ct == "float":
                    vals = [None if v is None else float(v) for v in vals]
                columns.append(vals)
            keys = [n for n, _ in pick]
            for row in zip(*columns):
                lineno += 1
                yield lineno, dict(zip(keys, row))


def _to_str(v):
    if v is None or isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    return str(v)


def iter_records(src, opts):
    if src.fmt == "csv":
        return iter_csv(src, opts.dialect, opts.csv_null_literal)
    if src.fmt == "tsv":
        return iter_tsv(src, opts.csv_null_literal)
    allow = getattr(opts, "allow_nested", False)
    if src.fmt == "jsonl":
        return iter_jsonl(src, allow)
    return iter_parquet(src, opts.work_dir, opts.parquet_row_group_bytes, allow)


# ---------------------------------------------------------------- schema

def value_kind(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, datetime):
        return "timestamp"
    if isinstance(v, date):
        return "date"
    return "string"


def union_types(ts):
    ts = set(ts)
    if not ts:
        return "string"
    if len(ts) == 1:
        return next(iter(ts))
    if ts <= {"int", "float"}:
        return "float"
    return "string"


class ColStats:
    """Per-file observations for one column."""
    __slots__ = ("cands", "text_seen", "empty", "kinds")

    def __init__(self):
        self.cands = list(PRIORITY)
        self.text_seen = False
        self.empty = False
        self.kinds = set()


def file_votes(src, opts):
    """Return {column: (tier, type, text_cands_or_None)} for one source.

    tier 1 = typed source information, tier 0 = inferred from text.
    """
    if src.fmt == "parquet":
        return {n: (1, t, None) for n, t in parquet_columns(src, opts.work_dir)}
    stats = {}
    strict = opts.infer == "strict"
    textual = src.fmt in ("csv", "tsv")
    for _, rec in iter_records(src, opts):
        for n, cell in rec.items():
            st = stats.get(n)
            if st is None:
                st = stats[n] = ColStats()
            if cell is None:
                if textual:
                    st.empty = True
                continue
            if textual:
                st.text_seen = True
                c = st.cands
                if c:
                    c[:] = [t for t in c if _infers(t, cell)]
            else:
                st.kinds.add(value_kind(cell))
    votes = {}
    for n, st in stats.items():
        if st.kinds:
            votes[n] = (1, union_types(st.kinds), None)
        elif st.text_seen:
            if strict and st.empty:
                votes[n] = (0, "string", [])
            else:
                votes[n] = (0, st.cands[0] if st.cands else "string", list(st.cands))
        elif textual:
            # only empty cells: untyped, no evidence
            votes[n] = (0, "string", [] if strict else None)
        else:
            votes[n] = None  # JSONL: only nulls -> present but no vote
    return votes


def _infers(t, cell):
    try:
        INFER_PARSERS[t](cell)
        return True
    except CastError:
        return False


def text_header(src, opts):
    """Column names of a CSV/TSV source (header row), for header-only files."""
    with open_text(src) as fh:
        if src.fmt == "csv":
            header = next(csv.reader(fh, **opts.dialect), None)
        else:
            line = fh.readline()
            header = line.rstrip("\n").rstrip("\r").split("\t") if line else None
    return header or []


def resolve_type(votes, strategy, mode):
    """votes: list of (tier, type, cands) in input order (None entries removed)."""
    if not votes:
        return "string"
    if strategy == "authoritative":
        typed = [t for tier, t, _ in votes if tier == 1]
        if typed:
            return union_types(typed)
        if mode == "loose":
            cand_lists = [c for _, _, c in votes if c is not None]
            if not cand_lists:
                return "string"
            common = [t for t in PRIORITY if all(t in c for c in cand_lists)]
            return common[0] if common else "string"
        ts = {t for _, t, _ in votes}
        return next(iter(ts)) if len(ts) == 1 else "string"
    if mode == "loose":
        # files without any evidence do not vote
        votes = [v for v in votes if v[0] == 1 or v[2] is not None] or votes
    types = [t for _, t, _ in votes]
    if strategy == "union":
        return union_types(types)
    counts = {}
    for t in types:
        counts[t] = counts.get(t, 0) + 1
    best = max(counts.values())
    return union_types(t for t, c in counts.items() if c == best)


def infer_schema(sources, opts):
    """Return list of (name, type) sorted lexicographically by name."""
    names = set()
    per_col = {}
    for src in sources:
        votes = file_votes(src, opts)
        if src.fmt in ("csv", "tsv"):
            for n in text_header(src, opts):
                if n not in votes:
                    votes[n] = (0, "string", [] if opts.infer == "strict" else None)
        for n, v in votes.items():
            names.add(n)
            if v is not None:
                per_col.setdefault(n, []).append(v)
    return [(n, resolve_type(per_col.get(n, []), opts.schema_strategy, opts.infer))
            for n in sorted(names)]

# Resolved types: a primitive name (str) or a tuple
#   ("struct", ((name, T), ...)) | ("array", T) | ("map", T) | ("json",)

BUILTIN_ALIASES = {
    "integer": "int", "long": "int", "double": "float", "number": "float",
    "boolean": "bool", "datetime": "timestamp", "timestamptz": "timestamp",
    "text": "string", "varchar": "string",
}
JSON_T = ("json",)


def is_primitive(t):
    return isinstance(t, str)


def type_name(t):
    if isinstance(t, str):
        return t
    if t[0] == "json":
        return "json"
    if t[0] == "array":
        return f"array<{type_name(t[1])}>"
    if t[0] == "map":
        return f"map<string,{type_name(t[1])}>"
    return "struct<" + ",".join(f"{n}:{type_name(x)}" for n, x in t[1]) + ">"


def load_aliases(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise MergeError(f"cannot read type alias file {path}: {e}", 2)
    al = data.get("aliases") if isinstance(data, dict) else None
    if not isinstance(al, dict):
        raise MergeError("type alias file must contain an 'aliases' object", 2)
    out = {}
    for k, v in al.items():
        if not isinstance(v, (str, dict)):
            raise MergeError(f"invalid alias target for {k!r}", 2)
        out[str(k).strip().lower()] = v
    return out


def _split_top(s):
    """Split s on top-level commas (outside <>)."""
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


class TypeResolver:
    def __init__(self, aliases):
        self.aliases = aliases or {}

    def resolve(self, spec, where, stack=()):
        if isinstance(spec, dict):
            return self._resolve_obj(spec, where, stack)
        if not isinstance(spec, str):
            raise MergeError(f"invalid type {spec!r} for {where}", 2)
        s = spec.strip().lower()
        m = re.match(r"^(array|list)\s*<(.*)>$", s, re.S)
        if m:
            return ("array", self.resolve(m.group(2), where, stack))
        m = re.match(r"^map\s*<(.*)>$", s, re.S)
        if m:
            parts = _split_top(m.group(1))
            if len(parts) != 2:
                raise MergeError(f"invalid map type {spec!r} for {where}", 2)
            k = self.resolve(parts[0], where, stack)
            if k != "string":
                raise MergeError(f"map keys must be string for {where}", 2)
            return ("map", self.resolve(parts[1], where, stack))
        if s in TYPES:
            return s
        if s == "json":
            return JSON_T
        if s in self.aliases:
            if s in stack:
                raise MergeError(f"type alias cycle: {' -> '.join(stack + (s,))}", 2)
            return self.resolve(self.aliases[s], where, stack + (s,))
        if s in BUILTIN_ALIASES:
            return BUILTIN_ALIASES[s]
        raise MergeError(f"unknown type {spec!r} for {where}", 2)

    def _resolve_obj(self, spec, where, stack):
        if len(spec) != 1:
            if "type" in spec:
                return self.resolve(spec["type"], where, stack)
            raise MergeError(f"invalid type {json.dumps(spec)} for {where}", 2)
        kind, body = next(iter(spec.items()))
        kind = str(kind).lower()
        if kind == "type":
            return self.resolve(body, where, stack)
        if kind in ("array", "list"):
            el = body.get("element") if isinstance(body, dict) else body
            if el is None:
                raise MergeError(f"array type needs an 'element' for {where}", 2)
            return ("array", self.resolve(el, where, stack))
        if kind == "map":
            if not isinstance(body, dict) or "value" not in body:
                raise MergeError(f"map type needs a 'value' for {where}", 2)
            if self.resolve(body.get("key", "string"), where, stack) != "string":
                raise MergeError(f"map keys must be string for {where}", 2)
            return ("map", self.resolve(body["value"], where, stack))
        if kind == "struct":
            fields = body.get("fields") if isinstance(body, dict) else body
            if not isinstance(fields, list):
                raise MergeError(f"struct type needs a 'fields' list for {where}", 2)
            out, seen = [], set()
            for f in fields:
                if not isinstance(f, dict) or "name" not in f:
                    raise MergeError(f"each struct field needs a 'name' in {where}", 2)
                n = str(f["name"])
                if n in seen:
                    raise MergeError(f"duplicate struct field {n!r} in {where}", 2)
                seen.add(n)
                out.append((n, self.resolve(f.get("type", "string"), f"{where}.{n}", stack)))
            return ("struct", tuple(out))
        if kind == "json":
            return JSON_T
        raise MergeError(f"unknown type kind {kind!r} for {where}", 2)


def load_schema(path, aliases=None):
    resolver = TypeResolver(aliases)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise MergeError(f"cannot read schema {path}: {e}")
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list) or not cols:
        raise MergeError("schema must contain a non-empty 'columns' list")
    schema = []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or "name" not in c:
            raise MergeError("each schema column needs a 'name'")
        name = str(c["name"])
        typ = resolver.resolve(c.get("type", "string"), f"column {name!r}")
        if name in seen:
            raise MergeError(f"duplicate column {name!r} in schema")
        seen.add(name)
        schema.append((name, typ))
    return schema


# ---------------------------------------------------------------- sorting

def to_text(v):
    """Canonical text form of a typed value."""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        return format_value("timestamp", v.astimezone(timezone.utc))
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def cast_typed(v, typ):
    """Cast an already typed (non-str) value to the target type."""
    if typ == "string":
        return to_text(v)
    if isinstance(v, bool):
        if typ == "bool":
            return v
        raise CastError
    if typ == "int":
        if isinstance(v, int):
            return v
        if isinstance(v, float) and v.is_integer():
            return int(v)
        raise CastError
    if typ == "float":
        if isinstance(v, (int, float)):
            f = float(v)
            if f != f or f in (float("inf"), float("-inf")):
                raise CastError
            return f
        raise CastError
    if typ == "bool":
        if isinstance(v, int) and v in (0, 1):
            return bool(v)
        raise CastError
    if typ == "timestamp":
        if isinstance(v, datetime):
            if v.tzinfo is None:
                v = v.replace(tzinfo=timezone.utc)
            return v.astimezone(timezone.utc)
        if isinstance(v, date):
            return datetime(v.year, v.month, v.day, tzinfo=timezone.utc)
        raise CastError
    if typ == "date":
        if isinstance(v, date) and not isinstance(v, datetime):
            return v
        raise CastError
    raise CastError


class KeptStr(str):
    """Original text kept in place of a value that failed to cast."""
    __slots__ = ()


def canonical_text(v):
    """Original-ish text of a raw (uncast) value for error messages / keep-string."""
    if isinstance(v, str):
        return v
    if isinstance(v, (dict, list)):
        return dumps_json(v)
    return to_text(v)


def _json_default(v):
    if isinstance(v, datetime):
        return to_text(v)
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, tuple):
        return list(v)
    return str(v)


def _clean_float(v):
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return None
    if isinstance(v, dict):
        return {k: _clean_float(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_clean_float(x) for x in v]
    return v


def dumps_json(v):
    try:
        return json.dumps(v, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False, default=_json_default)
    except ValueError:
        return json.dumps(_clean_float(v), separators=(",", ":"), ensure_ascii=False,
                          default=_json_default)


class NestedCaster:
    def __init__(self, on_error, src, lineno):
        self.on_error = on_error
        self.src = src
        self.lineno = lineno

    def fail(self, v, typ, path):
        if self.on_error == "fail":
            text = canonical_text(v)
            raise MergeError(
                f"ERR 4 cannot cast {json.dumps(text, ensure_ascii=False)} to "
                f"{type_name(typ)} in field \"{path}\" "
                f"(file={self.src.path} line={self.lineno})", 4)
        if self.on_error == "keep-string":
            return KeptStr(canonical_text(v))
        return None

    def cast(self, v, typ, path):
        if v is None:
            return None
        if isinstance(typ, str):
            if isinstance(v, (dict, list)):
                return self.fail(v, typ, path)
            try:
                if isinstance(v, str):
                    return PARSERS[typ](v)
                return cast_typed(v, typ)
            except CastError:
                return self.fail(v, typ, path)
        kind = typ[0]
        if kind == "json":
            return v
        if kind == "struct":
            if not isinstance(v, dict):
                return self.fail(v, typ, path)
            return {n: self.cast(v.get(n), t, f"{path}.{n}") for n, t in typ[1]}
        if kind == "array":
            if not isinstance(v, list):
                return self.fail(v, typ, path)
            el = typ[1]
            return [self.cast(x, el, f"{path}.{i}") for i, x in enumerate(v)]
        if kind == "map":
            if not isinstance(v, dict):
                return self.fail(v, typ, path)
            vt = typ[1]
            return {k: self.cast(v[k], vt, f'{path}["{k}"]') for k in sorted(v)}
        raise CastError


def json_loads_cell(s):
    return json.JSONDecoder(parse_constant=_bad_json_constant).decode(s)


def extract_path(v, steps):
    for kind, s in steps:
        if v is None:
            return None
        if kind == "field":
            v = v.get(s) if isinstance(v, dict) else None
        elif kind == "index":
            v = v[s] if isinstance(v, list) and s < len(v) else None
        else:
            v = v.get(s) if isinstance(v, dict) else None
    return v


def make_rows(sources, opts, schema, key_specs, part_specs=()):
    """Yield (sort_key, output_row) in input order.

    key_specs / part_specs are (column index, steps, leaf type) triples.  The
    sort key holds the partition values (if any) followed by the key values,
    so rows of one partition are contiguous once sorted.
    """
    specs = list(part_specs) + list(key_specs)
    names = [n for n, _ in schema]
    types = [t for _, t in schema]
    cols = []
    for ci, (n, typ) in enumerate(schema):
        cols.append((ci, n, typ, PARSERS[typ] if is_primitive(typ) else None))
    null_literal = opts.csv_null_literal
    on_error = opts.on_type_error
    for src in sources:
        textual = src.fmt in ("csv", "tsv")
        for lineno, rec in iter_records(src, opts):
            out = []
            keyvals = {}
            nested_vals = {}
            get = rec.get
            for ci, n, typ, parser in cols:
                cell = get(n)
                if cell is None:
                    out.append(null_literal)
                    keyvals[ci] = (0,)
                    continue
                if parser is None:
                    # nested / json column
                    if textual or (isinstance(cell, str) and typ[0] != "json"
                                   and src.fmt != "jsonl"):
                        try:
                            raw = json_loads_cell(cell)
                        except ValueError as e:
                            if on_error == "fail":
                                raise MergeError(
                                    f"{src.path}:{lineno}: invalid JSON {cell!r} for nested "
                                    f"column {n!r}: {e}", 5)
                            out.append(cell if on_error == "keep-string" else null_literal)
                            nested_vals[ci] = None
                            continue
                        raw = _fix_json_ints(raw)
                    else:
                        raw = cell
                    v = NestedCaster(on_error, src, lineno).cast(raw, typ, n)
                    nested_vals[ci] = v
                    if v is None:
                        out.append(null_literal)
                    elif isinstance(v, KeptStr):
                        out.append(str(v))
                    else:
                        out.append(dumps_json(v))
                    continue
                try:
                    if isinstance(cell, (dict, list)):
                        raise CastError
                    if isinstance(cell, str):
                        v = parser(cell)
                    else:
                        v = cast_typed(cell, typ)
                except CastError:
                    text = canonical_text(cell)
                    if on_error == "fail":
                        raise MergeError(
                            f"{src.path}:{lineno}: cannot cast {text!r} to {typ} "
                            f"for column {n!r}", 1)
                    if on_error == "keep-string":
                        out.append(text)
                        keyvals[ci] = (2, text)
                    else:
                        out.append(null_literal)
                        keyvals[ci] = (0,)
                    continue
                out.append(format_value(typ, v))
                keyvals[ci] = (1, v)
            key = []
            for ci, steps, _lt in specs:
                if not steps:
                    key.append(keyvals[ci])
                    continue
                v = extract_path(nested_vals.get(ci), steps)
                if v is None:
                    key.append((0,))
                elif isinstance(v, KeptStr):
                    key.append((2, str(v)))
                else:
                    key.append((1, v))
            yield tuple(key), out


PATH_FIRST_RE = re.compile(r'[^.\[]+')
PATH_STEP_RE = re.compile(r'\.([^.\[]+)|\[\s*"((?:[^"\\]|\\.)*)"\s*\]|\[\s*(\d+)\s*\]')


def parse_field_path(path):
    """Split a field path into (column, [raw steps]) or None if malformed.

    Raw steps are ("name", s) for dotted segments and ("key", s) for
    bracketed string keys and ("index", n) for bracketed integers.
    """
    m = PATH_FIRST_RE.match(path)
    if not m:
        return None
    col = m.group(0)
    pos = m.end()
    steps = []
    while pos < len(path):
        m = PATH_STEP_RE.match(path, pos)
        if not m:
            return None
        if m.group(1) is not None:
            steps.append(("name", m.group(1)))
        elif m.group(2) is not None:
            steps.append(("key", json.loads('"' + m.group(2) + '"')))
        else:
            steps.append(("index", int(m.group(3))))
        pos = m.end()
    return col, steps


def resolve_field_path(path, schema, what):
    """Return (column index, steps, leaf type) or raise error 3."""
    names = [n for n, _ in schema]
    if path in names:
        ci = names.index(path)
        typ = schema[ci][1]
        if not is_primitive(typ):
            raise MergeError(f"ERR 3 {what} column \"{path}\" does not resolve to a primitive", 3)
        return ci, [], typ
    parsed = parse_field_path(path)
    if parsed is None or parsed[0] not in names:
        raise MergeError(f"{what} column {path!r} not present in resolved schema", 3)
    col, raw = parsed
    ci = names.index(col)
    typ = schema[ci][1]
    steps = []
    for kind, s in raw:
        if is_primitive(typ) or typ[0] == "json":
            raise MergeError(f"{what} column {path!r} not present in resolved schema "
                             f"(cannot descend into {type_name(typ)})", 3)
        if typ[0] == "struct":
            if kind == "index":
                s = str(s)
            fields = dict(typ[1])
            if s not in fields:
                raise MergeError(f"{what} column {path!r}: unknown field {s!r}", 3)
            steps.append(("field", s))
            typ = fields[s]
        elif typ[0] == "array":
            if kind == "key" or (kind == "name" and not s.isdigit()):
                raise MergeError(f"{what} column {path!r}: array index must be a "
                                 "non-negative integer", 3)
            steps.append(("index", int(s)))
            typ = typ[1]
        else:  # map
            steps.append(("key", str(s)))
            typ = typ[1]
    if not is_primitive(typ):
        raise MergeError(f"ERR 3 {what} column \"{path}\" does not resolve to a primitive", 3)
    return ci, steps, typ


def write_run(items, temp_dir):
    fd, path = tempfile.mkstemp(prefix="run-", suffix=".bin", dir=temp_dir)
    with os.fdopen(fd, "wb") as fh:
        p = pickle.Pickler(fh, protocol=pickle.HIGHEST_PROTOCOL)
        batch = []
        for it in items:
            batch.append(it)
            if len(batch) >= 1000:
                p.dump(batch)
                p.clear_memo()
                batch = []
        if batch:
            p.dump(batch)
    return path


def read_run(path):
    with open(path, "rb") as fh:
        while True:
            try:
                batch = pickle.load(fh)
            except EOFError:
                return
            yield from batch


def first_key(item):
    return item[0]


def external_sort(rows, memory_limit_mb, temp_dir, desc):
    """Return an iterator of (key, output row) items, sorted stably by key."""
    budget = max(1, memory_limit_mb) * 1024 * 1024 // 4
    runs = []
    chunk = []
    used = 0
    for item in rows:
        chunk.append(item)
        used += 200 + sum(len(c) + 60 for c in item[1])
        if used >= budget:
            chunk.sort(key=first_key, reverse=desc)
            runs.append(write_run(chunk, temp_dir))
            chunk = []
            used = 0
    if not runs:
        chunk.sort(key=first_key, reverse=desc)
        return iter(chunk)
    if chunk:
        chunk.sort(key=first_key, reverse=desc)
        runs.append(write_run(chunk, temp_dir))
        chunk = []
    fan_in = 32
    while len(runs) > fan_in:
        new_runs = []
        for i in range(0, len(runs), fan_in):
            group = runs[i:i + fan_in]
            merged = heapq.merge(*(read_run(r) for r in group),
                                 key=first_key, reverse=desc)
            new_runs.append(write_run(merged, temp_dir))
            for r in group:
                os.remove(r)
        runs = new_runs
    return heapq.merge(*(read_run(r) for r in runs), key=first_key, reverse=desc)


# ---------------------------------------------------------------- partitioned output

SAFE_SEGMENT_BYTES = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")


def encode_segment(value):
    """Percent-encode the UTF-8 bytes of value outside [A-Za-z0-9._-]."""
    return "".join(chr(b) if b in SAFE_SEGMENT_BYTES else "%%%02X" % b
                   for b in value.encode("utf-8"))


class LineEncoder:
    """Render one CSV record to its exact on-disk UTF-8 bytes."""

    def __init__(self):
        import io
        self.buf = io.StringIO()
        self.w = csv.writer(self.buf, delimiter=",", quotechar='"', doublequote=True,
                            lineterminator="\n", quoting=csv.QUOTE_MINIMAL)

    def encode(self, row):
        buf = self.buf
        buf.seek(0)
        buf.truncate()
        self.w.writerow(row)
        return buf.getvalue().encode("utf-8")


class ShardWriter:
    """Writes part-NNNNN.csv files into one directory, honouring size limits."""

    def __init__(self, directory, header, max_rows, max_bytes, start_index=0):
        self.dir = directory
        self.header = header
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self.index = start_index
        self.fh = None
        self.rows = 0
        self.size = 0

    def _open(self):
        os.makedirs(self.dir, exist_ok=True)
        path = os.path.join(self.dir, "part-%05d.csv" % self.index)
        self.index += 1
        self.fh = open(path, "wb", buffering=1024 * 1024)
        self.fh.write(self.header)
        self.rows = 0
        self.size = len(self.header)

    def write(self, line):
        if self.fh is not None and self.rows > 0:
            if ((self.max_rows is not None and self.rows + 1 > self.max_rows) or
                    (self.max_bytes is not None and self.size + len(line) > self.max_bytes)):
                self.close()
        if self.fh is None:
            self._open()
        self.fh.write(line)
        self.rows += 1
        self.size += len(line)

    def close(self):
        if self.fh is not None:
            self.fh.close()
            self.fh = None


def write_partitioned(items, out_dir, names, part_names, part_types, max_rows, max_bytes):
    """Write sorted (key, row) items under out_dir (which already exists)."""
    enc = LineEncoder()
    header = enc.encode(names)
    n_part = len(part_names)
    if not part_names:
        w = ShardWriter(out_dir, header, max_rows, max_bytes)
        any_row = False
        for _, row in items:
            w.write(enc.encode(row))
            any_row = True
        if not any_row:
            w._open()  # header-only output for empty input
        w.close()
        return
    next_index = {}  # relative dir -> next part number (for revisited dirs)
    current_prefix = None
    current_rel = None
    w = None
    try:
        for key, row in items:
            prefix = key[:n_part]
            if prefix != current_prefix:
                segs = []
                for name, pt, kv in zip(part_names, part_types, prefix):
                    if kv[0] == 0:
                        val = "_null"
                    elif kv[0] == 2:
                        val = encode_segment(kv[1])
                    else:
                        val = encode_segment(format_value(pt, kv[1]))
                    segs.append(f"{name}={val}")
                rel = os.path.join(*segs)
                if rel != current_rel:
                    if w is not None:
                        next_index[current_rel] = w.index
                        w.close()
                    w = ShardWriter(os.path.join(out_dir, rel), header, max_rows, max_bytes,
                                    next_index.get(rel, 0))
                    current_rel = rel
                current_prefix = prefix
            w.write(enc.encode(row))
    finally:
        if w is not None:
            w.close()


def prepare_dir_output(output):
    """Return (final_dir, temp_dir) for an atomic directory write."""
    final = os.path.abspath(output.rstrip("/\\") or output)
    if os.path.exists(final) and not os.path.isdir(final):
        raise MergeError(f"--output {output} exists and is not a directory", 2)
    parent = os.path.dirname(final)
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="." + os.path.basename(final) + ".", suffix=".tmp", dir=parent)
    return final, tmp


def commit_dir_output(final, tmp):
    parent = os.path.dirname(final)
    backup = None
    if os.path.isdir(final):
        backup = tempfile.mkdtemp(prefix="." + os.path.basename(final) + ".", suffix=".old",
                                  dir=parent)
        os.rmdir(backup)
        os.rename(final, backup)
    try:
        os.rename(tmp, final)
    except OSError:
        if backup is not None:
            os.rename(backup, final)
        raise
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)


# ---------------------------------------------------------------- main

def single_char(value, flag):
    if value is None:
        return None
    if len(value) != 1:
        raise MergeError(f"{flag} must be a single character")
    return value


def build_parser():
    p = argparse.ArgumentParser(description="Merge and sort CSV/TSV/JSONL/Parquet files.")
    p.add_argument("--output", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--partition-by")
    p.add_argument("--max-rows-per-file", type=int)
    p.add_argument("--max-bytes-per-file", type=int)
    p.add_argument("--desc", action="store_true")
    p.add_argument("--schema")
    p.add_argument("--type-alias-file")
    p.add_argument("--infer", choices=("strict", "loose"), default="strict")
    p.add_argument("--schema-strategy", choices=("authoritative", "consensus", "union"),
                   default="authoritative")
    p.add_argument("--on-type-error", choices=("coerce-null", "fail", "keep-string"),
                   default="coerce-null")
    p.add_argument("--memory-limit-mb", type=int, default=256)
    p.add_argument("--temp-dir")
    p.add_argument("--csv-quotechar", default='"')
    p.add_argument("--csv-escapechar", default=None)
    p.add_argument("--csv-null-literal", default="")
    p.add_argument("--input-format", choices=("auto", "csv", "tsv", "jsonl", "parquet"),
                   default="auto")
    p.add_argument("--compression", choices=("auto", "none", "gzip"), default="auto")
    p.add_argument("--parquet-row-group-bytes", type=int, default=8 * 1024 * 1024)
    p.add_argument("inputs", nargs="+")
    return p


def run(args):
    quote = single_char(args.csv_quotechar, "--csv-quotechar")
    esc = single_char(args.csv_escapechar, "--csv-escapechar")
    dialect = {"delimiter": ",", "quotechar": quote, "doublequote": True,
               "strict": False}
    if esc is not None:
        dialect["escapechar"] = esc
    args.dialect = dialect
    if args.memory_limit_mb is not None and args.memory_limit_mb <= 0:
        raise MergeError("--memory-limit-mb must be positive")
    if args.parquet_row_group_bytes <= 0:
        raise MergeError("--parquet-row-group-bytes must be positive")
    for path in args.inputs:
        if not os.path.isfile(path):
            raise MergeError(f"input file not found: {path}")

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        raise MergeError("--key must list one or more column names")

    part_cols = []
    if args.partition_by is not None:
        part_cols = [c.strip() for c in args.partition_by.split(",")]
        if not part_cols or any(c == "" for c in part_cols):
            raise MergeError("--partition-by must list one or more column names", 2)
        if len(set(part_cols)) != len(part_cols):
            raise MergeError("--partition-by lists a column more than once", 2)
    for flag, val in (("--max-rows-per-file", args.max_rows_per_file),
                      ("--max-bytes-per-file", args.max_bytes_per_file)):
        if val is not None and val <= 0:
            raise MergeError(f"{flag} must be a positive integer", 2)
    partitioned = (args.partition_by is not None or args.max_rows_per_file is not None
                   or args.max_bytes_per_file is not None)
    if partitioned and args.output == "-":
        raise MergeError("--output must be a directory (not '-') when partitioning "
                         "flags are used", 2)

    sources = [detect_source(p, args) for p in args.inputs]

    if args.temp_dir:
        if not os.path.isdir(args.temp_dir):
            raise MergeError(f"temp dir does not exist: {args.temp_dir}")
    work = tempfile.mkdtemp(prefix="merge_files-", dir=args.temp_dir)
    args.work_dir = work
    tmp_out = None
    try:
        aliases = load_aliases(args.type_alias_file) if args.type_alias_file else None
        if args.schema:
            schema = load_schema(args.schema, aliases)
            args.allow_nested = True
        else:
            schema = infer_schema(sources, args)
            args.allow_nested = False
        names = [n for n, _ in schema]
        key_specs = [resolve_field_path(k, schema, "key") for k in keys]
        part_specs = [resolve_field_path(c, schema, "partition") for c in part_cols]

        rows = make_rows(sources, args, schema, key_specs, part_specs)
        sorted_items = external_sort(rows, args.memory_limit_mb, work, args.desc)
        if partitioned:
            final, tmp_dir = prepare_dir_output(args.output)
            try:
                write_partitioned(sorted_items, tmp_dir, names, part_cols,
                                  [lt for _, _, lt in part_specs],
                                  args.max_rows_per_file, args.max_bytes_per_file)
                commit_dir_output(final, tmp_dir)
                tmp_dir = None
            finally:
                if tmp_dir is not None:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            return
        sorted_rows = (it[1] for it in sorted_items)
        if args.output == "-":
            out_fh = sys.stdout
            sys.stdout.reconfigure(newline="")
        else:
            out_dir = os.path.dirname(os.path.abspath(args.output))
            fd, tmp_out = tempfile.mkstemp(
                prefix="." + os.path.basename(args.output) + ".", suffix=".tmp", dir=out_dir)
            out_fh = os.fdopen(fd, "w", encoding="utf-8", newline="")
        try:
            w = csv.writer(out_fh, delimiter=",", quotechar='"', doublequote=True,
                           lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
            w.writerow(names)
            w.writerows(sorted_rows)
            out_fh.flush()
        finally:
            if tmp_out is not None:
                out_fh.close()
        if tmp_out is not None:
            os.replace(tmp_out, args.output)
            tmp_out = None
    finally:
        if tmp_out is not None:
            try:
                os.remove(tmp_out)
            except OSError:
                pass
        shutil.rmtree(work, ignore_errors=True)


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except MergeError as e:
        msg = str(e)
        print(msg if msg.startswith("ERR ") else f"error: {msg}", file=sys.stderr)
        return e.code
    except (gzip.BadGzipFile, EOFError, zlib.error) as e:
        print(f"error: corrupt gzip input: {e}", file=sys.stderr)
        return 5
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
