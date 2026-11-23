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
    with open_text(src) as f:
        reader = csv.reader(f, **reader_kwargs(args))
        try:
            header = next(reader)
        except StopIteration:
            return
        yield 1, header
        line = 1
        for row in reader:
            line += 1
            if not row:
                continue
            yield line, row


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
                    fail(f"{src.path}:{line}: nested value in field '{k}' not supported",
                         EXIT_NESTED)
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
        fail(f"{path}: nested Parquet field '{name}' ({t}) not supported", EXIT_NESTED)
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


def open_parquet(src):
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
        types = {f.name: parquet_type_of(pa, f.type, src.path, f.name) for f in schema}
    except BaseException:
        fh.close()
        raise
    return pa, pf, fh, schema, types


def parquet_dicts(src, args):
    pa, pf, fh, schema, _ = open_parquet(src)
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

def load_schema(path):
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
        typ = str(c.get("type", "string")).lower()
        if typ not in VALID_TYPES:
            raise FatalError(f"invalid type '{typ}' for column '{name}'")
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


# ---------------------------------------------------------------- processing

def process_rows(args, sources, schema, key_idx, part_idx=()):
    """Yield (sort_key, output_row) in input order."""
    null_lit = args.csv_null_literal
    on_err = args.on_type_error
    names = [n for n, _ in schema]
    types = [t for _, t in schema]
    ncols = len(names)
    for src in sources:
        typed = src.typed
        for line, row in iter_dicts(src, args):
            out = []
            keyvals = [None] * ncols
            for ci in range(ncols):
                typ = types[ci]
                raw = row.get(names[ci])
                if raw is None or (not typed and is_null(raw, null_lit)):
                    out.append(null_lit)
                    keyvals[ci] = (0,)
                    continue
                if not typed and typ == "string":
                    out.append(raw)
                    keyvals[ci] = (1, 0, raw)
                    continue
                try:
                    v = cast_typed(typ, raw) if typed else PARSERS[typ](raw)
                except CastError:
                    text = raw if isinstance(raw, str) else value_to_text(raw)
                    if on_err == "fail":
                        fail(f"{src.path}:{line}: cannot cast value {text!r} in column "
                             f"'{names[ci]}' to {typ}")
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
            key = tuple(keyvals[k] for k in key_idx)
            if part_idx:
                segs = []
                for ci in part_idx:
                    val = "_null" if keyvals[ci] == (0,) else encode_segment(out[ci])
                    segs.append(f"{names[ci]}={val}")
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

    schema = load_schema(args.schema) if args.schema else infer_schema(args, sources)
    names = [n for n, _ in schema]
    key_idx = []
    for k in keys:
        if k not in names:
            fail(f"key column '{k}' not present in resolved schema", EXIT_SCHEMA)
        key_idx.append(names.index(k))
    part_idx = []
    for c in part_cols:
        if c not in names:
            fail(f"partition column '{c}' not present in resolved schema", EXIT_SCHEMA)
        part_idx.append(names.index(c))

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
        sys.stderr.write(f"error: {msg}\n")
        return code
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
