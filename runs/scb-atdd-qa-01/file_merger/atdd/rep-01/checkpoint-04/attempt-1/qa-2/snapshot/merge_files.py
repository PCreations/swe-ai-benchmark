#!/usr/bin/env python3
"""CSV merger and sorter: merges multiple CSVs, aligns schemas, external-sorts output."""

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
import sys
import tempfile
import zlib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

VALID_TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Inference priority (highest first); string is the fallback.
INFER_ORDER = ("timestamp", "date", "bool", "int", "float")

TRUE_VALUES = {"true", "1"}
FALSE_VALUES = {"false", "0"}

INT_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TS_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,9}))?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?$"
)

MAX_MERGE_FANIN = 64


class CastError(Exception):
    pass


class FatalError(Exception):
    pass


# ---------------------------------------------------------------- casting

def parse_int(s):
    s = s.strip()
    if not INT_RE.match(s):
        raise CastError
    return int(s)


def parse_float(s):
    s = s.strip()
    if not FLOAT_RE.match(s):
        raise CastError
    return float(s)


def parse_bool(s):
    v = s.strip().lower()
    if v in TRUE_VALUES:
        return True
    if v in FALSE_VALUES:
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


def parse_timestamp(s, allow_date=True):
    s = s.strip()
    m = TS_RE.match(s)
    if not m:
        if allow_date and DATE_RE.match(s):
            d = parse_date(s)
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        raise CastError
    dpart, hh, mm, ss, frac, tz = m.groups()
    try:
        d = date.fromisoformat(dpart)
        micro = int((frac or "0")[:6].ljust(6, "0"))
        dt = datetime(d.year, d.month, d.day, int(hh), int(mm), int(ss or 0), micro)
    except ValueError:
        raise CastError
    if tz is None or tz in ("Z", "z"):
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        oh = int(digits[:2])
        om = int(digits[2:4] or 0)
        if oh > 23 or om > 59:
            raise CastError
        dt = dt.replace(tzinfo=timezone(sign * timedelta(hours=oh, minutes=om)))
    return dt.astimezone(timezone.utc)


PARSERS = {
    "int": parse_int,
    "float": parse_float,
    "bool": parse_bool,
    "date": parse_date,
    "timestamp": parse_timestamp,
}


def format_value(typ, v):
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
            out += ("." + "%06d" % v.microsecond).rstrip("0")
        return out + "Z"
    return v


def sortable(typ, v):
    if typ == "timestamp":
        return _ts_key(v)
    if typ == "date":
        return v.toordinal()
    if typ == "bool":
        return 1 if v else 0
    return v


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _ts_key(v):
    delta = v - EPOCH
    return delta.days * 86400_000_000 + delta.seconds * 1_000_000 + delta.microseconds


# ---------------------------------------------------------------- errors / codes

EXIT_GENERIC = 1
EXIT_FORMAT = 2
EXIT_SCHEMA = 3
EXIT_INPUT = 5
EXIT_NESTED = 6

INT64_MIN = -(2 ** 63)
INT64_MAX = 2 ** 63 - 1


def fail(msg, code=EXIT_GENERIC):
    raise FatalError(msg, code)


# ---------------------------------------------------------------- CLI

def build_parser():
    p = argparse.ArgumentParser(prog="merge_files.py", description=__doc__)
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
    p.add_argument("--parquet-row-group-bytes", type=int, default=8 * 1024 * 1024)
    p.add_argument("--partition-by")
    p.add_argument("--max-rows-per-file", type=int)
    p.add_argument("--max-bytes-per-file", type=int)
    p.add_argument("inputs", nargs="+")
    return p


def reader_kwargs(args):
    kw = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True,
          "strict": False}
    if args.csv_escapechar:
        kw["escapechar"] = args.csv_escapechar
    return kw


def is_null(s, null_literal):
    return s == "" or (null_literal != "" and s == null_literal)


# ---------------------------------------------------------------- sources

GZIP_MAGIC = b"\x1f\x8b"
PARQUET_MAGIC = b"PAR1"
EXT_FORMATS = {".csv": "csv", ".tsv": "tsv", ".jsonl": "jsonl", ".ndjson": "jsonl",
               ".parquet": "parquet"}
# Precedence for --schema-strategy=authoritative (lower wins).
TYPED_RANK = {"parquet": 0, "jsonl": 1, "csv": 2, "tsv": 2}
UNTYPED_RANK = 2


class Source:
    def __init__(self, path, fmt, gz):
        self.path = path
        self.fmt = fmt
        self.gz = gz

    @property
    def typed(self):
        return self.fmt in ("parquet", "jsonl")


def read_magic(path, n=4):
    try:
        with open(path, "rb") as f:
            return f.read(n)
    except OSError as e:
        fail(f"cannot read {path}: {e}", EXIT_INPUT)


def resolve_source(path, args):
    name = os.path.basename(path).lower()
    has_gz = name.endswith(".gz")
    base = name[:-3] if has_gz else name
    magic = read_magic(path)
    if args.compression == "gzip":
        gz = True
    elif args.compression == "none":
        gz = False
    else:
        gz = has_gz
        if not gz and magic[:2] == GZIP_MAGIC:
            fail(f"{path}: gzip content but compression detected as none", EXIT_INPUT)
    if gz and magic[:2] != GZIP_MAGIC:
        fail(f"{path}: expected gzip-compressed content", EXIT_INPUT)

    if args.input_format != "auto":
        fmt = args.input_format
    else:
        fmt = EXT_FORMATS.get(os.path.splitext(base)[1])
        if fmt is None:
            if not gz and magic == PARQUET_MAGIC:
                fmt = "parquet"
            else:
                fail(f"{path}: cannot determine input format", EXIT_FORMAT)
    return Source(path, fmt, gz)


def open_text(src):
    if src.gz:
        return gzip.open(src.path, "rt", encoding="utf-8-sig", newline="")
    return open(src.path, "r", encoding="utf-8-sig", newline="")


def open_binary(src):
    if src.gz:
        return gzip.open(src.path, "rb")
    return open(src.path, "rb")


def guard_io(src, gen):
    """Wrap a row generator translating low-level decode errors into exit codes."""
    try:
        yield from gen
    except FatalError:
        raise
    except (gzip.BadGzipFile, EOFError, zlib.error) as e:
        fail(f"{src.path}: corrupt gzip stream: {e}", EXIT_INPUT)
    except UnicodeDecodeError as e:
        fail(f"{src.path}: invalid UTF-8: {e}", EXIT_INPUT)
    except csv.Error as e:
        fail(f"{src.path}: CSV parse error: {e}", EXIT_INPUT)
    finally:
        gen.close()


def read_csv_rows(src, args):
    """Yield (line, fields); first yield is the header."""
    kw = reader_kwargs(args)
    fallback = not args.csv_escapechar and kw["quotechar"] == '"'
    with open_text(src) as f:
        buf = []

        def feed():
            for ln in f:
                buf.append(ln)
                yield ln

        reader = csv.reader(feed(), **kw)
        try:
            header = next(reader)
        except StopIteration:
            return
        buf.clear()
        yield 1, header
        line = 1
        for row in reader:
            line += 1
            # Only the lines belonging to this record are buffered.
            raw = "".join(buf)
            buf.clear()
            if not row:
                continue
            if fallback and '\\"' in raw:
                row = reparse_backslash_escaped(raw, row, kw)
            yield line, row


def reparse_backslash_escaped(raw, row, kw):
    """A record written with backslash-escaped quotes (\\" inside a quoted
    field) is malformed for the doubled-quote dialect. If the strict parse of
    the record fails, re-read it treating backslash as the escape character."""
    try:
        list(csv.reader(raw.splitlines(True), **dict(kw, strict=True)))
        return row
    except csv.Error:
        pass
    try:
        rows = list(csv.reader(raw.splitlines(True), **dict(kw, escapechar="\\", strict=True)))
    except csv.Error:
        return row
    if len(rows) != 1:
        return row
    return rows[0]


def read_tsv_rows(src, args):
    """Yield (line, fields); first yield is the header. No quoting."""
    with open_text(src) as f:
        header = None
        line = 0
        for raw in f:
            line += 1
            if raw.endswith("\n"):
                raw = raw[:-1]
                if raw.endswith("\r"):
                    raw = raw[:-1]
            if header is None:
                header = raw.split("\t")
                yield 1, header
                continue
            if raw == "":
                continue
            fields = raw.split("\t")
            if len(fields) > len(header):
                fail(f"{src.path}:{line}: literal tab inside field "
                     f"({len(fields)} fields, header has {len(header)})", EXIT_INPUT)
            yield line, fields


def delimited_dicts(src, args):
    """Yield (line, dict) for csv/tsv sources; first occurrence of a header wins."""
    reader = read_csv_rows if src.fmt == "csv" else read_tsv_rows
    pos = None
    for line, row in reader(src, args):
        if pos is None:
            pos = []
            seen = set()
            for i, h in enumerate(row):
                if h not in seen:
                    seen.add(h)
                    pos.append((h, i))
            continue
        n = len(row)
        yield line, {h: row[i] for h, i in pos if i < n}


def delimited_header(src, args):
    reader = read_csv_rows if src.fmt == "csv" else read_tsv_rows
    for _, row in guard_io(src, reader(src, args)):
        return row
    return []


def jsonl_dicts(src, args):
    allow_nested = bool(args.schema)
    with open_text(src) as f:
        line = 0
        for raw in f:
            line += 1
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except ValueError as e:
                fail(f"{src.path}:{line}: invalid JSON: {e}", EXIT_INPUT)
            if not isinstance(obj, dict):
                fail(f"{src.path}:{line}: expected a JSON object", EXIT_INPUT)
            for k, v in obj.items():
                if isinstance(v, (list, dict)):
                    if allow_nested:
                        continue
                    fail(f"nested structure requires provided --schema "
                         f"(field '{k}' in {src.path}:{line})", EXIT_NESTED)
                if isinstance(v, int) and not isinstance(v, bool) and not (
                        INT64_MIN <= v <= INT64_MAX):
                    obj[k] = float(v)
            yield line, obj


def _pa():
    try:
        import pyarrow
        import pyarrow.parquet  # noqa: F401
        return pyarrow
    except ImportError:
        fail("pyarrow is required to read Parquet files", EXIT_GENERIC)


def parquet_type_of(pa, t, path, name):
    types = pa.types
    if types.is_dictionary(t):
        t = t.value_type
    if types.is_nested(t):
        fail(f"nested structure requires provided --schema "
             f"(Parquet field '{name}' in {path})", EXIT_NESTED)
    if types.is_boolean(t):
        return "bool"
    if types.is_integer(t):
        return "int"
    if types.is_floating(t) or types.is_decimal(t):
        return "float"
    if types.is_timestamp(t):
        return "timestamp"
    if types.is_date(t):
        return "date"
    if types.is_null(t):
        return None
    return "string"


def open_parquet(src, strict=True):
    pa = _pa()
    import pyarrow.parquet as pq
    fh = open_binary(src)
    try:
        pf = pq.ParquetFile(fh)
    except Exception as e:
        fh.close()
        fail(f"{src.path}: cannot read Parquet: {e}", EXIT_INPUT)
    schema = pf.schema_arrow
    try:
        types = {f.name: parquet_type_of(pa, f.type, src.path, f.name)
                 for f in schema} if strict else {}
    except BaseException:
        fh.close()
        raise
    return pa, pf, fh, schema, types


def parquet_dicts(src, args):
    pa, pf, fh, schema, _ = open_parquet(src, strict=not args.schema)
    try:
        md = pf.metadata
        rows = md.num_rows
        total = sum(md.row_group(i).total_byte_size for i in range(md.num_row_groups))
        per_row = max(1, total // rows) if rows else 64
        budget = max(1, args.parquet_row_group_bytes)
        mem_cap = max(1, args.memory_limit_mb * 1024 * 1024 // 8)
        batch = max(1, min(65536, min(budget, mem_cap) // per_row))
        line = 0
        for rg in range(pf.num_row_groups):
            for rb in pf.iter_batches(batch_size=batch, row_groups=[rg]):
                cols = []
                for i, field in enumerate(rb.schema):
                    col = rb.column(i)
                    t = field.type
                    if pa.types.is_dictionary(t):
                        col = col.cast(t.value_type)
                        t = t.value_type
                    if pa.types.is_timestamp(t) and t.unit == "ns":
                        col = col.cast(pa.timestamp("us", t.tz), safe=False)
                    cols.append((field.name, col.to_pylist()))
                for r in range(rb.num_rows):
                    line += 1
                    yield line, {name: vals[r] for name, vals in cols}
    finally:
        fh.close()


def iter_dicts(src, args):
    if src.fmt in ("csv", "tsv"):
        gen = delimited_dicts(src, args)
    elif src.fmt == "jsonl":
        gen = jsonl_dicts(src, args)
    else:
        gen = parquet_dicts(src, args)
    return guard_io(src, gen)


# ---------------------------------------------------------------- schema

def load_schema(path, resolver):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise FatalError(f"cannot read schema {path}: {e}")
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list) or not cols:
        raise FatalError("schema must contain a non-empty 'columns' list")
    out = []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or "name" not in c:
            raise FatalError("each schema column needs a 'name'")
        name = str(c["name"])
        typ = resolver.resolve(c.get("type", "string"), f"column '{name}'")
        if name in seen:
            raise FatalError(f"duplicate column '{name}' in schema")
        seen.add(name)
        out.append((name, typ))
    return out


def detect_type(value, candidates):
    """Return the set of candidate types (subset) that value parses as."""
    ok = set()
    for t in candidates:
        try:
            if t == "timestamp":
                parse_timestamp(value, allow_date=False)
            else:
                PARSERS[t](value)
            ok.add(t)
        except CastError:
            pass
    return ok


def best_type(s):
    for t in INFER_ORDER:
        if t in s:
            return t
    return "string"


def widen(types):
    """Simplest common type able to hold all given types."""
    types = set(t for t in types if t is not None)
    if not types:
        return "string"
    if len(types) == 1:
        return next(iter(types))
    if types <= {"int", "float"}:
        return "float"
    if types <= {"date", "timestamp"}:
        return "timestamp"
    return "string"


def typed_value_kind(v):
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
    if isinstance(v, str):
        try:
            parse_timestamp(v, allow_date=False)
            return "timestamp"
        except CastError:
            pass
        try:
            parse_date(v)
            return "date"
        except CastError:
            pass
    return "string"


def scan_delimited(src, args, loose):
    """Return (columns, feasible) where feasible maps col -> set of candidate types."""
    columns = list(delimited_header(src, args))
    feasible = {}
    nonempty = {}  # feasibility ignoring empty cells (treated as missing)
    empties = set()
    for _, row in iter_dicts(src, args):
        for name, v in row.items():
            if is_null(v, args.csv_null_literal):
                if loose or v != "":
                    continue
                # strict: empty string is an observed non-parseable value
                empties.add(name)
                continue
            cur = nonempty.get(name)
            if cur is None:
                cur = set(INFER_ORDER)
            if cur:
                cur = cur & detect_type(v, cur)
            nonempty[name] = cur
    for name, cur in nonempty.items():
        feasible[name] = set() if name in empties else cur
    for name in empties:
        feasible.setdefault(name, set())
    return columns, feasible, nonempty


def scan_jsonl(src, args):
    columns = set()
    kinds = {}
    for _, row in iter_dicts(src, args):
        for name, v in row.items():
            columns.add(name)
            if v is None:
                continue
            kinds.setdefault(name, set()).add(typed_value_kind(v))
    return columns, {n: widen(k) for n, k in kinds.items()}


def scan_parquet(src):
    _, _, fh, schema, types = open_parquet(src)
    fh.close()
    return list(schema.names), {n: t for n, t in types.items() if t is not None}


def infer_schema(args, sources):
    loose = args.infer == "loose"
    strategy = args.schema_strategy
    columns = set()
    obs = {}  # column -> list of (rank, type, feasible_set_or_None), one per file
    for src in sources:
        if src.fmt in ("csv", "tsv"):
            cols, feasible, nonempty = scan_delimited(src, args, loose)
            columns.update(cols)
            for name, s in feasible.items():
                obs.setdefault(name, []).append(
                    (UNTYPED_RANK, best_type(s), s, nonempty.get(name)))
        else:
            if src.fmt == "jsonl":
                cols, ftypes = scan_jsonl(src, args)
            else:
                cols, ftypes = scan_parquet(src)
            columns.update(cols)
            for name, t in ftypes.items():
                obs.setdefault(name, []).append((TYPED_RANK[src.fmt], t, None, None))

    result = []
    for name in sorted(columns):
        entries = obs.get(name)
        if not entries:
            result.append((name, "string"))
            continue
        if any(e[0] != UNTYPED_RANK for e in entries):
            # Mixed with typed sources: empty CSV/TSV cells are missing
            # values and must not force the column to string.
            eff = []
            for r, t, fs, ne in entries:
                if r == UNTYPED_RANK:
                    if ne is None:
                        continue
                    eff.append((r, best_type(ne), ne))
                else:
                    eff.append((r, t, fs))
            entries = eff
        else:
            entries = [(r, t, fs) for r, t, fs, _ in entries]
        if strategy == "union":
            typ = widen(t for _, t, _ in entries)
        elif strategy == "consensus":
            counts = {}
            for _, t, _ in entries:
                counts[t] = counts.get(t, 0) + 1
            top = max(counts.values())
            typ = widen(t for t, c in counts.items() if c == top)
        else:
            best_rank = min(r for r, _, _ in entries)
            chosen = [e for e in entries if e[0] == best_rank]
            if best_rank == UNTYPED_RANK:
                if loose:
                    g = None
                    for _, _, s in chosen:
                        g = set(s) if g is None else (g & s)
                    typ = best_type(g)
                else:
                    types = {t for _, t, _ in chosen}
                    typ = types.pop() if len(types) == 1 else "string"
            else:
                typ = widen(t for _, t, _ in chosen)
                # Typed sources win, but if every observed type (from all
                # files) shares a compatible family (int/float or
                # date/timestamp), widen so no value is lost.
                overall = widen(t for _, t, _ in entries)
                if typ != "string" and overall != "string":
                    typ = overall
        result.append((name, typ))
    return result


# ---------------------------------------------------------------- typed casting

def to_utc(v):
    if v.tzinfo is None:
        return v.replace(tzinfo=timezone.utc)
    return v.astimezone(timezone.utc)


def value_to_text(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, datetime):
        return format_value("timestamp", to_utc(v))
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    return str(v)


def cast_typed(typ, v):
    """Cast a typed (JSONL/Parquet) value to target type; raise CastError on failure."""
    if isinstance(v, (dict, list, tuple)):
        raise CastError
    if isinstance(v, (str, bytes)):
        s = v.decode("utf-8", errors="replace") if isinstance(v, bytes) else v
        if typ == "string":
            return s
        return PARSERS[typ](s)
    if typ == "string":
        return value_to_text(v)
    if isinstance(v, Decimal):
        v = float(v)
    if typ == "int":
        if isinstance(v, bool):
            raise CastError
        if isinstance(v, int):
            return v
        if isinstance(v, float) and v.is_integer():
            return int(v)
        raise CastError
    if typ == "float":
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise CastError
        return float(v)
    if typ == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, int) and v in (0, 1):
            return bool(v)
        raise CastError
    if typ == "date":
        if isinstance(v, date) and not isinstance(v, datetime):
            return v
        raise CastError
    if typ == "timestamp":
        if isinstance(v, datetime):
            return to_utc(v)
        if isinstance(v, date):
            return datetime(v.year, v.month, v.day, tzinfo=timezone.utc)
        raise CastError
    raise CastError


# ---------------------------------------------------------------- nested types

EXIT_CAST = 4

BUILTIN_ALIASES = {
    "integer": "int", "long": "int", "double": "float", "number": "float",
    "boolean": "bool", "datetime": "timestamp", "timestamptz": "timestamp",
    "text": "string", "varchar": "string",
}


def is_primitive(t):
    return isinstance(t, str) and t in VALID_TYPES


def type_str(t):
    if isinstance(t, str):
        return t
    kind = t[0]
    if kind == "struct":
        return "struct<" + ",".join(f"{n}:{type_str(ft)}" for n, ft in t[1]) + ">"
    if kind == "array":
        return f"array<{type_str(t[1])}>"
    return f"map<string,{type_str(t[1])}>"


def _split_top(s):
    """Split on top-level commas."""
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
    return [p.strip() for p in parts]


class TypeResolver:
    def __init__(self, user_aliases=None):
        self.aliases = dict(BUILTIN_ALIASES)
        for k, v in (user_aliases or {}).items():
            self.aliases[str(k).strip().lower()] = v if isinstance(v, (dict, list)) \
                else str(v).strip().lower()
        # Detect cycles eagerly.
        for name in list(self.aliases):
            self._chase(name)

    def _chase(self, name):
        seen = []
        cur = name
        while isinstance(cur, str) and cur in self.aliases \
                and cur not in VALID_TYPES and cur != "json":
            if cur in seen:
                raise FatalError(f"type alias cycle: {' -> '.join(seen + [cur])}", EXIT_FORMAT)
            seen.append(cur)
            cur = self.aliases[cur]
        return cur

    def resolve(self, spec, where):
        if isinstance(spec, dict):
            if len(spec) != 1:
                raise FatalError(f"invalid type for {where}: {json.dumps(spec)}")
            (kind, body), = spec.items()
            kind = str(kind).lower()
            kind = self._chase(kind) if kind not in ("struct", "array", "map", "list") \
                else kind
            if kind == "struct":
                fields = body.get("fields") if isinstance(body, dict) else None
                if not isinstance(fields, list):
                    raise FatalError(f"struct for {where} needs 'fields' list")
                out, seen = [], set()
                for f in fields:
                    if not isinstance(f, dict) or "name" not in f:
                        raise FatalError(f"struct field in {where} needs a 'name'")
                    n = str(f["name"])
                    if n in seen:
                        raise FatalError(f"duplicate field '{n}' in struct {where}")
                    seen.add(n)
                    out.append((n, self.resolve(f.get("type", "string"), f"{where}.{n}")))
                return ("struct", out)
            if kind in ("array", "list"):
                el = body.get("element") if isinstance(body, dict) else body
                if el is None:
                    raise FatalError(f"array for {where} needs 'element'")
                return ("array", self.resolve(el, f"{where}[]"))
            if kind == "map":
                if not isinstance(body, dict) or "value" not in body:
                    raise FatalError(f"map for {where} needs 'value'")
                kt = self.resolve(body.get("key", "string"), f"{where} key")
                if kt != "string":
                    raise FatalError(f"map keys for {where} must be string")
                return ("map", self.resolve(body["value"], f"{where}{{}}"))
            if kind == "json":
                return "json"
            raise FatalError(f"unknown type '{kind}' for {where}", EXIT_FORMAT)
        if not isinstance(spec, str):
            raise FatalError(f"invalid type for {where}: {spec!r}")
        s = spec.strip().lower()
        m = re.match(r"^([a-z_][a-z0-9_]*)\s*<(.*)>$", s, re.S)
        if m:
            kind, inner = m.group(1), m.group(2)
            kind = self._chase(kind) if kind not in ("array", "list", "map", "struct") \
                else kind
            if isinstance(kind, str):
                if kind in ("array", "list"):
                    return ("array", self.resolve(inner, f"{where}[]"))
                if kind == "map":
                    parts = _split_top(inner)
                    if len(parts) != 2:
                        raise FatalError(f"invalid map type '{spec}' for {where}")
                    if self.resolve(parts[0], where) != "string":
                        raise FatalError(f"map keys for {where} must be string")
                    return ("map", self.resolve(parts[1], f"{where}{{}}"))
            raise FatalError(f"unknown type '{spec}' for {where}", EXIT_FORMAT)
        target = self._chase(s)
        if isinstance(target, (dict, list)):
            return self.resolve(target, where)
        if target in VALID_TYPES or target == "json":
            return target
        if target != s:
            return self.resolve(target, where)
        if target == "struct":
            return "json"
        raise FatalError(f"unknown type '{spec}' for {where}", EXIT_FORMAT)


def load_aliases(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise FatalError(f"cannot read alias file {path}: {e}", EXIT_FORMAT)
    al = data.get("aliases") if isinstance(data, dict) else None
    if not isinstance(al, dict):
        raise FatalError("alias file must contain an 'aliases' object", EXIT_FORMAT)
    return al


# -- field paths

def parse_path(text):
    """Return (head, [(kind, value)]) where kind in name|quoted|index."""
    i, n = 0, len(text)
    while i < n and text[i] not in ".[":
        i += 1
    head = text[:i]
    steps = []
    while i < n:
        c = text[i]
        if c == ".":
            j = i + 1
            while j < n and text[j] not in ".[":
                j += 1
            tok = text[i + 1:j]
            if tok == "":
                return None
            steps.append(("name", tok))
            i = j
        else:  # '['
            if i + 1 < n and text[i + 1] in "\"'":
                q = text[i + 1]
                j = text.find(q, i + 2)
                if j < 0 or j + 1 >= n or text[j + 1] != "]":
                    return None
                steps.append(("quoted", text[i + 2:j]))
                i = j + 2
            else:
                j = text.find("]", i)
                if j < 0:
                    return None
                tok = text[i + 1:j].strip()
                if not tok.isdigit():
                    return None
                steps.append(("index", int(tok)))
                i = j + 1
    if head == "":
        return None
    return head, steps


def resolve_path(text, names, types, what):
    """Return (col_index, accessors, leaf_type). accessors: list of str|int."""
    if text in names:
        ci = names.index(text)
        steps = []
        head = text
    else:
        parsed = parse_path(text)
        if parsed is None or parsed[0] not in names:
            fail(f"{what} column \"{text}\" not present in resolved schema", EXIT_SCHEMA)
        head, steps = parsed
        ci = names.index(head)
    t = types[ci]
    acc = []
    for kind, val in steps:
        if isinstance(t, tuple) and t[0] == "struct" and kind in ("name", "quoted"):
            ft = dict(t[1]).get(val)
            if ft is None:
                fail(f"{what} column \"{text}\" not present in resolved schema", EXIT_SCHEMA)
            acc.append(val)
            t = ft
        elif isinstance(t, tuple) and t[0] == "array" and (
                kind == "index" or (kind == "name" and val.isdigit())):
            acc.append(int(val))
            t = t[1]
        elif isinstance(t, tuple) and t[0] == "map" and kind in ("name", "quoted"):
            acc.append(val)
            t = t[1]
        elif is_primitive(t) or t == "json":
            fail(f"{what} column \"{text}\" does not resolve to a primitive", EXIT_SCHEMA)
        else:
            fail(f"{what} column \"{text}\" not present in resolved schema", EXIT_SCHEMA)
    if not is_primitive(t):
        fail(f"{what} column \"{text}\" does not resolve to a primitive", EXIT_SCHEMA)
    return ci, acc, t


def walk(v, acc):
    for a in acc:
        if isinstance(a, int):
            if not isinstance(v, list) or a >= len(v):
                return None
            v = v[a]
        else:
            if not isinstance(v, dict):
                return None
            v = v.get(a)
        if v is None:
            return None
    return v


def leaf_key(typ, v):
    """Sort key for a JSON-able leaf extracted from a nested value."""
    if v is None:
        return (0,)
    if typ == "string" and isinstance(v, str):
        return (1, 0, v)
    if typ == "int" and isinstance(v, int) and not isinstance(v, bool):
        return (1, 0, v)
    if typ == "float" and isinstance(v, (int, float)) and not isinstance(v, bool):
        return (1, 0, float(v))
    if typ == "bool" and isinstance(v, bool):
        return (1, 0, 1 if v else 0)
    if typ in ("date", "timestamp") and isinstance(v, str):
        try:
            return (1, 0, sortable(typ, PARSERS[typ](v)))
        except CastError:
            pass
    return (1, 1, json_leaf_text(v))


def json_leaf_text(v):
    if isinstance(v, str):
        return v
    return dumps_canonical(v)


def dumps_canonical(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


# -- nested casting

class NodeError(Exception):
    pass


def to_jsonable_leaf(typ, v):
    if typ in ("date", "timestamp"):
        return format_value(typ, v)
    if typ == "float" and (v != v or v in (float("inf"), float("-inf"))):
        return None
    return v


def norm_json(v):
    """Canonicalize an arbitrary value for the json type."""
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        return v
    if isinstance(v, Decimal):
        return norm_json(float(v))
    if isinstance(v, dict):
        return {str(k): norm_json(v[k]) for k in sorted(v, key=str)}
    if isinstance(v, (list, tuple)):
        if v and all(isinstance(e, tuple) and len(e) == 2 and isinstance(e[0], str)
                     for e in v):
            return {k: norm_json(x) for k, x in sorted(v, key=lambda e: e[0])}
        return [norm_json(e) for e in v]
    if isinstance(v, datetime):
        return format_value("timestamp", to_utc(v))
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    return str(v)


def raw_text(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    try:
        return dumps_canonical(norm_json(v))
    except ValueError:
        return str(v)


class NestedCaster:
    def __init__(self, on_err):
        self.on_err = on_err
        self.file = None
        self.line = None

    def fail_msg(self, v, typ, path):
        return (f"cannot cast \"{raw_text(v)}\" to {type_str(typ)} in field \"{path}\" "
                f"(file={self.file} line={self.line})")

    def conv(self, typ, v, path):
        if v is None:
            return None
        if typ == "json":
            return norm_json(v)
        if isinstance(typ, tuple):
            kind = typ[0]
            if kind == "struct":
                if not isinstance(v, dict):
                    raise NodeError
                return {n: self.child(ft, v.get(n), f"{path}.{n}") for n, ft in typ[1]}
            if kind == "array":
                if not isinstance(v, (list, tuple)):
                    raise NodeError
                return [self.child(typ[1], e, f"{path}.{i}") for i, e in enumerate(v)]
            # map
            if isinstance(v, list) and all(
                    isinstance(e, tuple) and len(e) == 2 for e in v):
                v = {e[0]: e[1] for e in v}
            if not isinstance(v, dict) or not all(isinstance(k, str) for k in v):
                raise NodeError
            return {k: self.child(typ[1], v[k], f"{path}[\"{k}\"]") for k in sorted(v)}
        if isinstance(v, (dict, list, tuple)):
            raise NodeError
        try:
            return to_jsonable_leaf(typ, cast_typed(typ, v))
        except CastError:
            raise NodeError

    def child(self, typ, v, path):
        try:
            return self.conv(typ, v, path)
        except NodeError:
            if self.on_err == "fail":
                fail(self.fail_msg(v, typ, path), EXIT_CAST)
            if self.on_err == "keep-string":
                return raw_text(v)
            return None


# ---------------------------------------------------------------- processing

def parse_json_cell(raw, fmt):
    """Parse a delimited cell as JSON. TSV has no quoting of its own, but cells
    produced by CSV-style writers may wrap JSON in quotes with doubled inner
    quotes; accept that form when the raw text is not valid JSON."""
    try:
        return json.loads(raw)
    except ValueError:
        t = raw.strip()
        if '\\"' in t:
            try:
                return json.loads(re.sub(r'\\(["\\])', r"\1", t))
            except ValueError:
                pass
        if fmt == "tsv" and len(t) >= 2 and t[0] == '"' and t[-1] == '"':
            inner = t[1:-1]
            if '""' in inner or '"' not in inner:
                return json.loads(inner.replace('""', '"'))
        raise


def process_rows(args, sources, schema, key_specs, part_specs=()):
    """Yield (sort_key, output_row) in input order.

    key_specs/part_specs: list of (col_index, accessors, leaf_type, label).
    """
    null_lit = args.csv_null_literal
    on_err = args.on_type_error
    names = [n for n, _ in schema]
    types = [t for _, t in schema]
    nested = [not is_primitive(t) for t in types]
    ncols = len(names)
    caster = NestedCaster(on_err)
    for src in sources:
        typed = src.typed
        caster.file = src.path
        for line, row in iter_dicts(src, args):
            caster.line = line
            out = []
            keyvals = [None] * ncols
            nvals = {}
            for ci in range(ncols):
                typ = types[ci]
                raw = row.get(names[ci])
                if raw is None or (not typed and is_null(raw, null_lit)):
                    out.append(null_lit)
                    keyvals[ci] = (0,)
                    continue
                if nested[ci]:
                    val = raw
                    if typed and typ != "json" and isinstance(raw, str):
                        try:
                            parsed = json.loads(raw)
                        except ValueError:
                            parsed = None
                        if isinstance(parsed, (dict, list)):
                            val = parsed
                    if not typed:
                        try:
                            val = parse_json_cell(raw, src.fmt)
                        except ValueError:
                            if on_err == "fail":
                                fail(f"invalid JSON {raw!r} for {type_str(typ)} column "
                                     f"\"{names[ci]}\" (file={src.path} line={line})",
                                     EXIT_INPUT)
                            if on_err == "keep-string":
                                out.append(raw)
                            else:
                                out.append(null_lit)
                            keyvals[ci] = (0,)
                            continue
                    try:
                        v = caster.conv(typ, val, names[ci])
                    except NodeError:
                        if on_err == "fail":
                            fail(caster.fail_msg(val, typ, names[ci]), EXIT_CAST)
                        if on_err == "keep-string":
                            out.append(raw if isinstance(raw, str) else raw_text(raw))
                        else:
                            out.append(null_lit)
                        keyvals[ci] = (0,)
                        continue
                    if v is None:
                        out.append(null_lit)
                    else:
                        out.append(dumps_canonical(v))
                    nvals[ci] = v
                    keyvals[ci] = (0,)
                    continue
                if not typed and typ == "string":
                    out.append(raw)
                    keyvals[ci] = (1, 0, raw)
                    continue
                try:
                    v = cast_typed(typ, raw) if typed else PARSERS[typ](raw)
                except CastError:
                    text = raw if isinstance(raw, str) else raw_text(raw)
                    if on_err == "fail":
                        fail(f"cannot cast \"{text}\" to {typ} in field \"{names[ci]}\" "
                             f"(file={src.path} line={line})", EXIT_CAST)
                    if on_err == "keep-string":
                        out.append(text)
                        keyvals[ci] = (1, 1, text)
                    else:
                        out.append(null_lit)
                        keyvals[ci] = (0,)
                    continue
                if typ == "string":
                    out.append(v)
                    keyvals[ci] = (1, 0, v)
                else:
                    out.append(format_value(typ, v))
                    keyvals[ci] = (1, 0, sortable(typ, v))

            def spec_val(spec):
                ci, acc, ltyp, _ = spec
                if not acc:
                    return keyvals[ci], (None if keyvals[ci] == (0,) else out[ci])
                leaf = walk(nvals.get(ci), acc)
                if leaf is None:
                    return (0,), None
                return leaf_key(ltyp, leaf), (
                    format_value("bool", leaf) if isinstance(leaf, bool)
                    else json_leaf_text(leaf))

            key = tuple(spec_val(sp)[0] for sp in key_specs)
            if part_specs:
                segs = []
                for sp in part_specs:
                    _, text = spec_val(sp)
                    val = "_null" if text is None else encode_segment(text)
                    segs.append(f"{sp[3]}={val}")
                key = ("/".join(segs),) + key
            yield key, out


SAFE_SEG = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")


def encode_segment(text):
    return "".join(chr(b) if b in SAFE_SEG else "%%%02X" % b
                   for b in text.encode("utf-8", errors="surrogatepass"))
def row_size(key, out):
    return 120 + sum(len(x) + 60 for x in out) + 80 * len(key)


def write_run(chunk, desc, temp_dir):
    chunk.sort(key=lambda r: r[0], reverse=desc)
    fd, path = tempfile.mkstemp(prefix="run-", suffix=".bin", dir=temp_dir)
    with os.fdopen(fd, "wb") as f:
        p = pickle.Pickler(f, protocol=pickle.HIGHEST_PROTOCOL)
        for rec in chunk:
            p.dump(rec)
            p.clear_memo()
    return path


def read_run(path):
    with open(path, "rb") as f:
        u = pickle.Unpickler(f)
        while True:
            try:
                yield u.load()
            except EOFError:
                return


def merge_runs(paths, desc):
    return heapq.merge(*(read_run(p) for p in paths), key=lambda r: r[0], reverse=desc)


def reduce_runs(paths, desc, temp_dir):
    while len(paths) > MAX_MERGE_FANIN:
        new_paths = []
        for i in range(0, len(paths), MAX_MERGE_FANIN):
            group = paths[i:i + MAX_MERGE_FANIN]
            if len(group) == 1:
                new_paths.append(group[0])
                continue
            fd, path = tempfile.mkstemp(prefix="run-", suffix=".bin", dir=temp_dir)
            with os.fdopen(fd, "wb") as f:
                p = pickle.Pickler(f, protocol=pickle.HIGHEST_PROTOCOL)
                for rec in merge_runs(group, desc):
                    p.dump(rec)
                    p.clear_memo()
            for g in group:
                os.remove(g)
            new_paths.append(path)
        paths = new_paths
    return paths


def run(args):
    if args.memory_limit_mb is not None and args.memory_limit_mb <= 0:
        fail("--memory-limit-mb must be positive")
    if args.parquet_row_group_bytes <= 0:
        fail("--parquet-row-group-bytes must be positive")
    if len(args.csv_quotechar) != 1:
        fail("--csv-quotechar must be a single character")
    if args.csv_escapechar is not None and len(args.csv_escapechar) != 1:
        fail("--csv-escapechar must be a single character")
    for p in args.inputs:
        if not os.path.isfile(p):
            fail(f"input file not found: {p}")

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        fail("--key must list one or more column names")

    part_cols = []
    if args.partition_by is not None:
        part_cols = [c.strip() for c in args.partition_by.split(",")]
        if not part_cols or any(c == "" for c in part_cols):
            fail("--partition-by must list one or more column names")
    if args.max_rows_per_file is not None and args.max_rows_per_file <= 0:
        fail("--max-rows-per-file must be positive")
    if args.max_bytes_per_file is not None and args.max_bytes_per_file <= 0:
        fail("--max-bytes-per-file must be positive")
    partitioned = bool(part_cols) or args.max_rows_per_file is not None \
        or args.max_bytes_per_file is not None
    if partitioned and args.output == "-":
        fail("--output must be a directory path when partitioning flags are used")
    if partitioned and os.path.exists(args.output) and not os.path.isdir(args.output):
        fail(f"--output exists and is not a directory: {args.output}")

    sources = [resolve_source(p, args) for p in args.inputs]

    aliases = load_aliases(args.type_alias_file) if args.type_alias_file else None
    resolver = TypeResolver(aliases)
    schema = load_schema(args.schema, resolver) if args.schema \
        else infer_schema(args, sources)
    names = [n for n, _ in schema]
    types = [t for _, t in schema]
    key_idx = []
    for k in keys:
        ci, acc, lt = resolve_path(k, names, types, "key")
        key_idx.append((ci, acc, lt, k))
    part_idx = []
    for c in part_cols:
        ci, acc, lt = resolve_path(c, names, types, "partition")
        label = c.replace("%", "%25").replace("/", "%2F").replace("\0", "%00")
        part_idx.append((ci, acc, lt, label))

    budget = max(64 * 1024, args.memory_limit_mb * 1024 * 1024 // 4)
    if args.temp_dir:
        os.makedirs(args.temp_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="merge_files-", dir=args.temp_dir)
    try:
        runs = []
        chunk = []
        used = 0
        rows = process_rows(args, sources, schema, key_idx, part_idx)
        for rec in rows:
            chunk.append(rec)
            used += row_size(rec[0], rec[1])
            if used >= budget:
                runs.append(write_run(chunk, args.desc, work))
                chunk = []
                used = 0

        if runs:
            if chunk:
                runs.append(write_run(chunk, args.desc, work))
                chunk = []
            runs = reduce_runs(runs, args.desc, work)
            records = merge_runs(runs, args.desc)
        else:
            chunk.sort(key=lambda r: r[0], reverse=args.desc)
            records = iter(chunk)

        if partitioned:
            write_partitioned(args, names, records, bool(part_idx))
        else:
            write_output(args, names, records, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def write_output(args, names, records, work):
    if args.output == "-":
        out = sys.stdout
        try:
            out.reconfigure(newline="")  # type: ignore[attr-defined]
        except Exception:
            pass
        w = csv.writer(out, delimiter=",", quotechar='"', doublequote=True,
                       lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
        w.writerow(names)
        for _, row in records:
            w.writerow(row)
        out.flush()
        return
    target = os.path.abspath(args.output)
    d = os.path.dirname(target) or "."
    fd, tmp = tempfile.mkstemp(prefix=".merge_out-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter=",", quotechar='"', doublequote=True,
                           lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
            w.writerow(names)
            for _, row in records:
                w.writerow(row)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise



def write_partitioned(args, names, records, by_field):
    target = os.path.abspath(args.output)
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="." + os.path.basename(target) + ".tmp-", dir=parent)
    max_rows = args.max_rows_per_file
    max_bytes = args.max_bytes_per_file
    buf = io.StringIO()
    enc = csv.writer(buf, delimiter=",", quotechar='"', doublequote=True,
                     lineterminator="\n", quoting=csv.QUOTE_MINIMAL)

    def line_of(row):
        buf.seek(0)
        buf.truncate()
        enc.writerow(row)
        return buf.getvalue().encode("utf-8")

    header = line_of(names)
    state = {"f": None, "dir": None, "idx": 0, "rows": 0, "bytes": 0}

    def close():
        if state["f"] is not None:
            state["f"].close()
            state["f"] = None

    def open_next(d):
        close()
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "part-%05d.csv" % state["idx"])
        state["idx"] += 1
        state["f"] = open(path, "wb")
        state["f"].write(header)
        state["rows"] = 0
        state["bytes"] = len(header)

    try:
        for key, row in records:
            d = os.path.join(tmp, *key[0].split("/")) if by_field else tmp
            data = line_of(row)
            if state["f"] is None or d != state["dir"]:
                if d != state["dir"]:
                    state["idx"] = 0
                    state["dir"] = d
                open_next(d)
            elif state["rows"] > 0 and (
                    (max_rows is not None and state["rows"] + 1 > max_rows)
                    or (max_bytes is not None and state["bytes"] + len(data) > max_bytes)):
                open_next(d)
            state["f"].write(data)
            state["rows"] += 1
            state["bytes"] += len(data)
        close()
        if os.path.isdir(target):
            shutil.rmtree(target)
        os.rename(tmp, target)
    except BaseException:
        close()
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except FatalError as e:
        msg = e.args[0] if e.args else "fatal error"
        code = e.args[1] if len(e.args) > 1 else EXIT_GENERIC
        sys.stderr.write(f"ERR {code} {msg}\n")
        return code
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
