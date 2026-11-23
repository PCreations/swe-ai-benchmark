#!/usr/bin/env python3
"""Multi-format merger: CSV/TSV/JSONL/Parquet inputs, schema reconciliation, external sort."""
import argparse
import csv
import gzip
import heapq
import json
import math
import os
import pickle
import re
import shutil
import signal
import struct
import sys
import tempfile
import zlib
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

csv.field_size_limit(sys.maxsize if sys.maxsize < 2**63 else 2**31 - 1)

VALID_TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Inference priority (highest first)
PRIORITY = ("timestamp", "date", "bool", "int", "float")

# Standard bool literals plus 1/0 only; anything else (yes/no/t/f/...) is a cast failure.
TRUE_VALUES = {"true", "1"}
FALSE_VALUES = {"false", "0"}

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,9}))?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?$"
)


_LEN = struct.Struct("<I")


class CastError(Exception):
    pass


def parse_int(s):
    s = s.strip()
    if not _INT_RE.match(s):
        raise CastError
    return int(s)


def parse_float(s):
    s = s.strip()
    if not _FLOAT_RE.match(s):
        raise CastError
    v = float(s)
    if math.isinf(v) or math.isnan(v):
        raise CastError
    return v


def parse_bool(s):
    l = s.strip().lower()
    if l in TRUE_VALUES:
        return True
    if l in FALSE_VALUES:
        return False
    raise CastError


def parse_date(s):
    m = _DATE_RE.match(s.strip())
    if not m:
        raise CastError
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise CastError


def parse_timestamp(s, allow_date=False):
    st = s.strip()
    m = _TS_RE.match(st)
    if not m:
        if allow_date:
            d = parse_date(st)
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        raise CastError
    y, mo, d, h, mi, sec, frac, tz = m.groups()
    try:
        micro = int((frac or "0")[:6].ljust(6, "0"))
        dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec or 0), micro)
    except ValueError:
        raise CastError
    if tz and tz not in ("Z", "z"):
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        hh = int(digits[:2])
        mm = int(digits[2:4]) if len(digits) > 2 else 0
        if hh > 23 or mm > 59:
            raise CastError
        offset = timedelta(hours=hh, minutes=mm) * sign
        dt = dt - offset
    return dt.replace(tzinfo=timezone.utc)


PARSERS = {
    "int": parse_int,
    "float": parse_float,
    "bool": parse_bool,
    "date": parse_date,
    "timestamp": parse_timestamp,
}


def cast_value(s, typ):
    """Return typed value; raises CastError."""
    if typ == "string":
        return s
    if typ == "timestamp":
        return parse_timestamp(s, allow_date=True)
    return PARSERS[typ](s)


def format_value(v, typ):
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
        if v.microsecond:
            return v.strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0") + "Z"
        return v.strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(v)


class FatalError(Exception):
    def __init__(self, msg, code=1):
        Exception.__init__(self, msg)
        self.msg = msg
        self.code = code


def die(msg, code=1):
    raise FatalError(msg, code)


def parse_args(argv):
    p = argparse.ArgumentParser(description="Merge and sort CSV/TSV/JSONL/Parquet files.")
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
    p.add_argument("--parquet-row-group-bytes", type=int, default=64 * 1024 * 1024)
    p.add_argument("--partition-by")
    p.add_argument("--max-rows-per-file", type=int)
    p.add_argument("--max-bytes-per-file", type=int)
    p.add_argument("inputs", nargs="+")
    return p.parse_args(argv)


# ---------------------------------------------------------------------------
# Input format / compression detection
# ---------------------------------------------------------------------------

GZIP_MAGIC = b"\x1f\x8b"
PARQUET_MAGIC = b"PAR1"
EXT_FORMATS = {".csv": "csv", ".tsv": "tsv", ".jsonl": "jsonl", ".ndjson": "jsonl",
               ".parquet": "parquet"}

# Tier used by the authoritative strategy (lower = more authoritative).
FORMAT_TIER = {"parquet": 0, "jsonl": 1, "csv": 2, "tsv": 2}


def _read_magic(path, n=4):
    try:
        with open(path, "rb") as f:
            return f.read(n)
    except OSError as e:
        die("cannot read input %s: %s" % (path, e), 5)


def _gzip_inner_magic(path, n=4):
    try:
        with gzip.open(path, "rb") as f:
            return f.read(n)
    except (OSError, EOFError, zlib.error) as e:
        die("cannot decompress %s: %s" % (path, e), 5)


def detect_source(path, args):
    """Return (format, compressed: bool)."""
    lower = path.lower()
    magic = _read_magic(path)
    is_gz_ext = lower.endswith(".gz")
    if args.compression == "gzip":
        compressed = True
    elif args.compression == "none":
        compressed = False
    else:
        compressed = is_gz_ext
    if compressed and not magic.startswith(GZIP_MAGIC):
        die("compression mismatch: %s is not gzip-compressed" % path, 5)
    if not compressed and magic.startswith(GZIP_MAGIC):
        die("compression mismatch: %s appears gzip-compressed" % path, 5)

    base = lower[:-3] if is_gz_ext else lower
    if args.input_format != "auto":
        fmt = args.input_format
    else:
        fmt = None
        for ext, f in EXT_FORMATS.items():
            if base.endswith(ext):
                fmt = f
                break
        if fmt is None:
            inner = _gzip_inner_magic(path) if compressed else magic
            if inner.startswith(PARQUET_MAGIC):
                fmt = "parquet"
            else:
                die("cannot determine input format for %s" % path, 2)
    if fmt == "parquet":
        inner = _gzip_inner_magic(path) if compressed else magic
        if not inner.startswith(PARQUET_MAGIC):
            die("format mismatch: %s is not a Parquet file" % path, 5)
    return fmt, compressed


# ---------------------------------------------------------------------------
# Sources: each yields a header (list or None) and rows (list aligned with
# header, or dict for JSONL).
# ---------------------------------------------------------------------------

_INT64_MIN = -(2 ** 63)
_INT64_MAX = 2 ** 63 - 1


def _json_int(s):
    v = int(s)
    if _INT64_MIN <= v <= _INT64_MAX:
        return v
    return float(s)


def _json_const(s):
    raise ValueError("invalid JSON constant %s" % s)


_json_decoder = json.JSONDecoder(parse_int=_json_int, parse_constant=_json_const)


class Source:
    def __init__(self, path, fmt, compressed, args):
        self.path = path
        self.fmt = fmt
        self.compressed = compressed
        self.args = args
        self._pq_tmp = None

    # -- text helpers -------------------------------------------------------
    def _open_text(self):
        if self.compressed:
            return gzip.open(self.path, "rt", encoding="utf-8-sig", newline="")
        return open(self.path, "r", encoding="utf-8-sig", newline="")

    def open(self):
        """Return (header_or_None, iterator of (lineno, row)). Must be closed via close()."""
        if self.fmt == "csv":
            return self._open_csv()
        if self.fmt == "tsv":
            return self._open_tsv()
        if self.fmt == "jsonl":
            return self._open_jsonl()
        return self._open_parquet()

    def close(self):
        f = getattr(self, "_f", None)
        if f is not None:
            try:
                f.close()
            except Exception:
                pass
            self._f = None

    def cleanup(self):
        self.close()
        if self._pq_tmp is not None:
            try:
                os.remove(self._pq_tmp)
            except OSError:
                pass
            self._pq_tmp = None

    def _open_csv(self):
        args = self.args
        f = self._f = self._open_text()
        kwargs = dict(delimiter=",", quotechar=args.csv_quotechar, doublequote=True,
                      strict=False)
        if args.csv_escapechar is not None and args.csv_escapechar != args.csv_quotechar:
            kwargs["escapechar"] = args.csv_escapechar
        r = csv.reader(f, **kwargs)
        header = next(r, None)
        if header is None:
            return [], iter(())

        def gen():
            for row in r:
                if not row:
                    continue
                yield r.line_num, row
        return header, gen()

    def _open_tsv(self):
        f = self._f = self._open_text()
        path = self.path
        header = None
        lineno = 0
        for line in f:
            lineno += 1
            line = line.rstrip("\n").rstrip("\r")
            if line == "":
                continue
            header = line.split("\t")
            break
        if header is None:
            return [], iter(())
        n = len(header)

        def gen():
            ln = lineno
            for line in f:
                ln += 1
                line = line.rstrip("\n").rstrip("\r")
                if line == "":
                    continue
                row = line.split("\t")
                if len(row) > n:
                    die("%s:%d: unexpected tab inside field (got %d fields, expected %d)"
                        % (path, ln, len(row), n), 5)
                yield ln, row
        return header, gen()

    def _open_jsonl(self):
        f = self._f = self._open_text()
        path = self.path
        decode = _json_decoder.decode

        def gen():
            ln = 0
            for line in f:
                ln += 1
                if not line.strip():
                    continue
                try:
                    obj = decode(line.strip())
                except ValueError as e:
                    die("%s:%d: invalid JSON: %s" % (path, ln, e), 5)
                if not isinstance(obj, dict):
                    die("%s:%d: JSON line is not an object" % (path, ln), 5)
                for k, v in obj.items():
                    if isinstance(v, (dict, list)):
                        die("%s:%d: nested value in field %r is not supported"
                            % (path, ln, k), 6)
                yield ln, obj
        return None, gen()

    # -- parquet ------------------------------------------------------------
    def _parquet_path(self):
        if not self.compressed:
            return self.path
        if self._pq_tmp is None:
            fd, tmp = tempfile.mkstemp(prefix="pq_", suffix=".parquet",
                                       dir=self.args._tmpdir)
            self._pq_tmp = tmp
            try:
                with os.fdopen(fd, "wb") as out, gzip.open(self.path, "rb") as src:
                    shutil.copyfileobj(src, out, 1 << 20)
            except (OSError, EOFError, zlib.error) as e:
                die("cannot decompress %s: %s" % (self.path, e), 5)
        return self._pq_tmp

    def parquet_file(self):
        pq = _pq()
        try:
            return pq.ParquetFile(self._parquet_path())
        except Exception as e:
            die("cannot read Parquet file %s: %s" % (self.path, e), 5)

    def parquet_schema(self):
        """Return list of (name, type_or_None) and validate flatness."""
        pa = _pa()
        pf = self.parquet_file()
        schema = pf.schema_arrow
        out = []
        for field in schema:
            t = field.type
            if pa.types.is_dictionary(t):
                t = t.value_type
            if pa.types.is_nested(t):
                die("%s: nested Parquet field %r is not supported" % (self.path, field.name), 6)
            out.append((field.name, arrow_to_type(t)))
        return pf, out

    def _open_parquet(self):
        pa = _pa()
        pf, cols = self.parquet_schema()
        self._f = pf
        header = [c[0] for c in cols]
        md = pf.metadata
        est_row = 0
        try:
            if md.num_rows > 0:
                total = sum(md.row_group(i).total_byte_size for i in range(md.num_row_groups))
                est_row = total / float(md.num_rows)
        except Exception:
            est_row = 0
        est_row = max(est_row, 16.0)
        mem_bytes = max(1, self.args.memory_limit_mb) * 1024 * 1024
        batch_bytes = max(1, min(self.args.parquet_row_group_bytes, mem_bytes // 16))
        batch_rows = int(max(1, min(65536, batch_bytes // est_row)))

        def convert(arr):
            t = arr.type
            if pa.types.is_dictionary(t):
                arr = arr.dictionary_decode()
                t = arr.type
            if pa.types.is_timestamp(t) and t.unit == "ns":
                arr = arr.cast(pa.timestamp("us", tz=t.tz), safe=False)
            elif pa.types.is_time(t) or pa.types.is_duration(t):
                arr = arr.cast(pa.string()) if pa.types.is_time(t) else arr
            elif pa.types.is_date64(t):
                arr = arr.cast(pa.date32())
            try:
                return arr.to_pylist()
            except Exception:
                return [None if x is None else str(x) for x in arr.cast(pa.string()).to_pylist()]

        def gen():
            ln = 0
            try:
                it = pf.iter_batches(batch_size=batch_rows)
                for batch in it:
                    cols_data = [convert(batch.column(i)) for i in range(batch.num_columns)]
                    for row in zip(*cols_data):
                        ln += 1
                        yield ln, list(row)
            except FatalError:
                raise
            except Exception as e:
                die("error reading Parquet file %s: %s" % (self.path, e), 5)
        return header, gen()


_PA = None


def _pa():
    global _PA
    if _PA is None:
        try:
            import pyarrow
            import pyarrow.parquet  # noqa: F401
        except ImportError:
            die("pyarrow is required to read Parquet files", 1)
        _PA = pyarrow
    return _PA


def _pq():
    _pa()
    import pyarrow.parquet as pq
    return pq


def arrow_to_type(t):
    pa = _pa()
    if pa.types.is_boolean(t):
        return "bool"
    if pa.types.is_integer(t):
        return "int"
    if pa.types.is_floating(t):
        return "float"
    if pa.types.is_decimal(t):
        return "int" if t.scale == 0 else "float"
    if pa.types.is_date(t):
        return "date"
    if pa.types.is_timestamp(t):
        return "timestamp"
    return "string"


# ---------------------------------------------------------------------------
# Typed value handling
# ---------------------------------------------------------------------------

def normalize_value(v):
    """Normalize exotic typed values (Decimal, bytes, ...) to base Python types."""
    if v is None or isinstance(v, (str, bool, int, float)):
        return v
    if isinstance(v, datetime):
        if v.tzinfo is None:
            return v.replace(tzinfo=timezone.utc)
        return v.astimezone(timezone.utc)
    if isinstance(v, date):
        return v
    if isinstance(v, Decimal):
        if v == v.to_integral_value() and v.as_tuple().exponent >= 0:
            return int(v)
        f = float(v)
        if f.is_integer() and v == v.to_integral_value():
            return int(v)
        return f
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", errors="replace")
    return str(v)


def to_string(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return format_value(v, "float")
    if isinstance(v, datetime):
        return format_value(v, "timestamp")
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def cast_any(v, typ):
    """Cast a (raw string or typed) value to typ; raises CastError."""
    if isinstance(v, str):
        return cast_value(v, typ)
    if typ == "string":
        return to_string(v)
    if isinstance(v, bool):
        if typ == "bool":
            return v
        raise CastError
    if isinstance(v, int):
        if typ == "int":
            return v
        if typ == "float":
            f = float(v)
            if math.isinf(f):
                raise CastError
            return f
        if typ == "bool" and v in (0, 1):
            return bool(v)
        raise CastError
    if isinstance(v, float):
        if math.isinf(v) or math.isnan(v):
            raise CastError
        if typ == "float":
            return v
        if typ == "int" and v.is_integer():
            return int(v)
        raise CastError
    if isinstance(v, datetime):
        if typ == "timestamp":
            return v
        if typ == "date" and v.hour == v.minute == v.second == v.microsecond == 0:
            return v.date()
        raise CastError
    if isinstance(v, date):
        if typ == "date":
            return v
        if typ == "timestamp":
            return datetime(v.year, v.month, v.day, tzinfo=timezone.utc)
        raise CastError
    raise CastError


def value_supports(v, t):
    """Whether value v can be represented as candidate type t (inference)."""
    if isinstance(v, str):
        try:
            if t == "tsmix":
                parse_timestamp(v, allow_date=True)
            else:
                PARSERS[t](v)
            return True
        except CastError:
            return False
    if isinstance(v, bool):
        return t == "bool"
    if isinstance(v, int):
        return t in ("int", "float")
    if isinstance(v, float):
        return t == "float"
    if isinstance(v, datetime):
        return t in ("timestamp", "tsmix")
    if isinstance(v, date):
        return t in ("date", "tsmix")
    return False


DECLARED_CANDS = {
    "int": {"int", "float"},
    "float": {"float"},
    "bool": {"bool"},
    "date": {"date", "tsmix"},
    "timestamp": {"timestamp", "tsmix"},
    "string": set(),
}

ALL_CANDS = ("timestamp", "date", "bool", "int", "float", "tsmix")


def is_null(v, null_literal):
    return v is None or (isinstance(v, str) and (v == "" or v == null_literal))


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        die("cannot read schema %s: %s" % (path, e))
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list) or not cols:
        die("schema must contain a non-empty 'columns' list")
    out = []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or "name" not in c:
            die("invalid schema column entry: %r" % (c,))
        name = str(c["name"])
        typ = str(c.get("type", "string")).lower()
        if typ not in VALID_TYPES:
            die("invalid type %r for column %r" % (typ, name))
        if name in seen:
            die("duplicate column %r in schema" % name)
        seen.add(name)
        out.append((name, typ))
    return out


def _pick(cands, allow_tsmix):
    t = next((t for t in PRIORITY if t in cands), None)
    if t is not None:
        return t
    if allow_tsmix and "tsmix" in cands:
        return "timestamp"
    return "string"


def scan_file(src, null_lit):
    """Return (columns in order, {col: candidate set}, {col: observed}) for one file."""
    if src.fmt == "parquet":
        _, cols = src.parquet_schema()
        src.close()
        names, cands, observed = [], {}, {}
        for name, t in cols:
            if name in cands:
                continue
            names.append(name)
            cands[name] = set(DECLARED_CANDS[t])
            observed[name] = True
        return names, cands, observed

    header, rows = src.open()
    try:
        names, cands, observed = [], {}, {}
        if header is not None:
            seen = set()
            idx = []
            for i, h in enumerate(header):
                if h in seen:
                    continue
                seen.add(h)
                names.append(h)
                cands[h] = set(ALL_CANDS)
                observed[h] = False
                idx.append((i, h))
            for _, row in rows:
                rlen = len(row)
                for i, h in idx:
                    if i >= rlen:
                        continue
                    s = row[i]
                    if is_null(s, null_lit):
                        continue
                    observed[h] = True
                    c = cands[h]
                    if c:
                        for t in list(c):
                            if not value_supports(s, t):
                                c.discard(t)
        else:
            for _, obj in rows:
                for k, v in obj.items():
                    c = cands.get(k)
                    if c is None:
                        names.append(k)
                        c = cands[k] = set(ALL_CANDS)
                        observed[k] = False
                    v = normalize_value(v)
                    if is_null(v, null_lit):
                        continue
                    observed[k] = True
                    if c:
                        for t in list(c):
                            if not value_supports(v, t):
                                c.discard(t)
        return names, cands, observed
    finally:
        src.close()


def infer_schema(args, sources):
    null_lit = args.csv_null_literal
    strategy = args.schema_strategy
    loose = args.infer == "loose"
    all_cols = set()
    # col -> list of (tier, candidate set) for files where the column was observed
    per_col = {}
    for src in sources:
        names, cands, observed = scan_file(src, null_lit)
        all_cols.update(names)
        tier = FORMAT_TIER[src.fmt]
        for n in names:
            if observed[n]:
                per_col.setdefault(n, []).append((tier, cands[n]))

    schema = []
    for col in sorted(all_cols):
        files = per_col.get(col)
        if not files:
            schema.append((col, "string"))
            continue
        if strategy == "union":
            inter = set(ALL_CANDS)
            for _, c in files:
                inter &= c
            typ = _pick(inter, True)
        elif strategy == "consensus":
            n = len(files)
            typ = "string"
            for t in PRIORITY + ("tsmix",):
                cnt = sum(1 for _, c in files if t in c)
                if cnt * 2 > n:
                    typ = "timestamp" if t == "tsmix" else t
                    break
        else:  # authoritative
            best = min(f[0] for f in files)
            tier_files = [c for tier, c in files if tier == best]
            all_inter = set(ALL_CANDS)
            for _, c in files:
                all_inter &= c
            mixed = len({tier for tier, _ in files}) > 1
            if mixed and _pick(all_inter, True) != "string":
                # A common type holds every observed value (e.g. int widened
                # to float): use it rather than nulling the other sources.
                typ = _pick(all_inter, True)
            elif best < 2 or loose:
                inter = set(ALL_CANDS)
                for c in tier_files:
                    inter &= c
                typ = _pick(inter, True)
            else:
                votes = {_pick(c, False) for c in tier_files}
                typ = next(iter(votes)) if len(votes) == 1 else "string"
        schema.append((col, typ))
    return schema


class SortKey:
    __slots__ = ("k", "seq")
    desc = False

    def __init__(self, k, seq):
        self.k = k
        self.seq = seq

    def __lt__(self, other):
        if self.k != other.k:
            if SortKey.desc:
                return self.k > other.k
            return self.k < other.k
        return self.seq < other.seq


def entry_key(e):
    return SortKey(e[0], e[1])


def write_chunk(tmpdir, idx, entries):
    path = os.path.join(tmpdir, "chunk_%06d.bin" % idx)
    dumps = pickle.dumps
    proto = pickle.HIGHEST_PROTOCOL
    pack = _LEN.pack
    with open(path, "wb", buffering=1 << 20) as f:
        for e in entries:
            data = dumps(e, proto)
            f.write(pack(len(data)))
            f.write(data)
    return path


def read_chunk(path):
    loads = pickle.loads
    unpack = _LEN.unpack
    with open(path, "rb", buffering=1 << 16) as f:
        while True:
            hdr = f.read(4)
            if len(hdr) < 4:
                return
            (n,) = unpack(hdr)
            yield loads(f.read(n))


def merge_chunks(paths, tmpdir, start_idx, fan_in=64):
    """Reduce number of chunk files to <= fan_in by intermediate merges."""
    idx = start_idx
    while len(paths) > fan_in:
        new_paths = []
        for i in range(0, len(paths), fan_in):
            group = paths[i:i + fan_in]
            if len(group) == 1:
                new_paths.append(group[0])
                continue
            merged = heapq.merge(*[read_chunk(p) for p in group], key=entry_key)
            new_paths.append(write_chunk(tmpdir, idx, merged))
            idx += 1
            for p in group:
                os.remove(p)
        paths = new_paths
    return paths


def csv_writer_kwargs(args):
    return dict(delimiter=",", quotechar=args.csv_quotechar, lineterminator="\n",
                quoting=csv.QUOTE_MINIMAL, doublequote=True)


_SAFE_BYTES = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")


def hive_segment(v):
    """Encode a formatted partition value (None for null) as a path segment value."""
    if v is None:
        return "_null"
    return "".join(chr(b) if b in _SAFE_BYTES else "%%%02X" % b for b in v.encode("utf-8"))


class _LineBuf:
    __slots__ = ("data",)

    def __init__(self):
        self.data = ""

    def write(self, s):
        self.data += s


def write_partitioned(args, out_target, col_names, part_cols, stream):
    """Write the sorted stream into a directory tree; atomic via sibling temp dir."""
    null_lit = args.csv_null_literal
    max_rows = args.max_rows_per_file
    max_bytes = args.max_bytes_per_file
    parent = os.path.dirname(out_target)
    base = os.path.basename(out_target)
    try:
        os.makedirs(parent, exist_ok=True)
        tmp_root = tempfile.mkdtemp(prefix=".%s.tmp-" % base, dir=parent)
    except OSError as e:
        die("cannot create output directory %s: %s" % (args.output, e))
    backup = None
    f = None
    try:
        lb = _LineBuf()
        w = csv.writer(lb, **csv_writer_kwargs(args))
        w.writerow(col_names)
        header_bytes = lb.data.encode("utf-8")
        hlen = len(header_bytes)
        cur_dir = None
        file_idx = 0
        rows = 0
        nbytes = 0

        def open_new():
            nonlocal f, file_idx, rows, nbytes
            if f is not None:
                f.close()
                f = None
            path = os.path.join(cur_dir, "part-%05d.csv" % file_idx)
            file_idx += 1
            f = open(path, "wb", buffering=1 << 20)
            f.write(header_bytes)
            rows = 0
            nbytes = hlen

        cur_part = None
        for k, _, out_row in stream:
            part = k[0] if part_cols else ()
            lb.data = ""
            w.writerow([null_lit if v is None else v for v in out_row])
            line = lb.data.encode("utf-8")
            if f is None or part != cur_part:
                cur_part = part
                cur_dir = tmp_root
                for c, seg in zip(part_cols, part):
                    cur_dir = os.path.join(cur_dir, "%s=%s" % (c, seg))
                os.makedirs(cur_dir, exist_ok=True)
                file_idx = 0
                open_new()
            elif rows > 0 and (
                    (max_rows is not None and rows >= max_rows) or
                    (max_bytes is not None and nbytes + len(line) > max_bytes)):
                open_new()
            f.write(line)
            rows += 1
            nbytes += len(line)
        if f is None and not part_cols:
            cur_dir = tmp_root
            open_new()
        if f is not None:
            f.close()
            f = None

        if os.path.isdir(out_target):
            backup = tempfile.mkdtemp(prefix=".%s.old-" % base, dir=parent)
            os.rmdir(backup)
            os.rename(out_target, backup)
        os.rename(tmp_root, out_target)
        tmp_root = None
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
            backup = None
    except OSError as e:
        die("cannot write output %s: %s" % (args.output, e))
    finally:
        if f is not None:
            try:
                f.close()
            except Exception:
                pass
        if tmp_root is not None:
            shutil.rmtree(tmp_root, ignore_errors=True)
        if backup is not None and not os.path.exists(out_target):
            try:
                os.rename(backup, out_target)
            except OSError:
                pass


def run(args):
    SortKey.desc = args.desc
    null_lit = args.csv_null_literal
    if len(args.csv_quotechar) != 1:
        die("--csv-quotechar must be a single character")
    if args.csv_escapechar is not None and len(args.csv_escapechar) != 1:
        die("--csv-escapechar must be a single character")

    for path in args.inputs:
        if not os.path.isfile(path):
            die("input file not found: %s" % path)

    keys = [k.strip() for k in args.key.split(",") if k.strip()]
    if not keys:
        die("--key requires at least one column")

    part_cols = []
    if args.partition_by is not None:
        part_cols = [c.strip() for c in args.partition_by.split(",") if c.strip()]
        if not part_cols:
            die("--partition-by requires at least one column", 2)
        if len(set(part_cols)) != len(part_cols):
            die("--partition-by contains duplicate columns", 2)
    if args.max_rows_per_file is not None and args.max_rows_per_file <= 0:
        die("--max-rows-per-file must be a positive integer", 2)
    if args.max_bytes_per_file is not None and args.max_bytes_per_file <= 0:
        die("--max-bytes-per-file must be a positive integer", 2)
    partitioned = bool(part_cols) or args.max_rows_per_file is not None \
        or args.max_bytes_per_file is not None
    out_target = None
    if partitioned:
        if args.output == "-":
            die("--output must be a directory path when partitioning is enabled", 2)
        out_target = os.path.abspath(args.output.rstrip("/") or args.output)
        if os.path.exists(out_target) and not os.path.isdir(out_target):
            die("output path %s exists and is not a directory" % args.output, 2)

    if args.temp_dir:
        try:
            os.makedirs(args.temp_dir, exist_ok=True)
        except OSError as e:
            die("cannot create temp dir: %s" % e)
    tmpdir = tempfile.mkdtemp(prefix="merge_files_", dir=args.temp_dir)
    args._tmpdir = tmpdir

    sources = []
    out_f = None
    out_path_tmp = None
    try:
        for path in args.inputs:
            fmt, comp = detect_source(path, args)
            sources.append(Source(path, fmt, comp, args))

        if args.schema:
            schema = load_schema(args.schema)
            # Validate flatness of Parquet inputs up front.
            for src in sources:
                if src.fmt == "parquet":
                    src.parquet_schema()
                    src.close()
        else:
            schema = infer_schema(args, sources)

        col_names = [c[0] for c in schema]
        col_types = [c[1] for c in schema]
        col_index = {n: i for i, n in enumerate(col_names)}
        for k in keys:
            if k not in col_index:
                die("key column %r not present in resolved schema" % k, 3)
        key_idx = [col_index[k] for k in keys]
        for c in part_cols:
            if c not in col_index:
                die("partition column %r not present in resolved schema" % c, 3)
        part_idx = [col_index[c] for c in part_cols]
        ncols = len(schema)

        mem_bytes = max(1, args.memory_limit_mb) * 1024 * 1024
        # Python objects are much larger than raw text; keep a conservative budget.
        chunk_budget = max(256 * 1024, mem_bytes // 12)

        on_err = args.on_type_error
        chunk_paths = []
        buf = []
        buf_bytes = 0
        seq = 0
        for src in sources:
            path = src.path
            header, rows = src.open()
            try:
                if header is not None:
                    pos = {}
                    for i, h in enumerate(header):
                        pos.setdefault(h, i)
                    mapping = [pos.get(n) for n in col_names]
                else:
                    mapping = None
                for lineno, row in rows:
                    if mapping is not None:
                        rlen = len(row)
                        vals = [row[p] if p is not None and p < rlen else None
                                for p in mapping]
                    else:
                        get = row.get
                        vals = [normalize_value(get(n)) for n in col_names]
                    out_row = [None] * ncols
                    typed = [None] * ncols
                    size = 200 + 64 * ncols
                    for j in range(ncols):
                        v = vals[j]
                        if v is None:
                            continue
                        if not isinstance(v, str):
                            v = normalize_value(v)
                        if is_null(v, null_lit):
                            continue
                        t = col_types[j]
                        if t == "string" and isinstance(v, str):
                            out_row[j] = v
                            typed[j] = (1, v)
                            size += 3 * len(v)
                            continue
                        try:
                            cv = cast_any(v, t)
                        except CastError:
                            if on_err == "fail":
                                die("%s:%d: cannot cast value %r in column %r to %s"
                                    % (path, lineno, v, col_names[j], t))
                            elif on_err == "keep-string":
                                s = to_string(v)
                                out_row[j] = s
                                typed[j] = (2, s)
                                size += 3 * len(s)
                            continue
                        s = format_value(cv, t)
                        out_row[j] = s
                        typed[j] = (1, cv)
                        size += 3 * len(s)
                    k = tuple(typed[i] if typed[i] is not None else (0,)
                              for i in key_idx)
                    if part_idx:
                        k = (tuple(hive_segment(out_row[i]) for i in part_idx), k)
                    buf.append((k, seq, out_row))
                    seq += 1
                    buf_bytes += size
                    if buf_bytes >= chunk_budget:
                        buf.sort(key=entry_key)
                        chunk_paths.append(write_chunk(tmpdir, len(chunk_paths), buf))
                        buf = []
                        buf_bytes = 0
            finally:
                src.cleanup()

        if chunk_paths:
            if buf:
                buf.sort(key=entry_key)
                chunk_paths.append(write_chunk(tmpdir, len(chunk_paths), buf))
                buf = []
            chunk_paths = merge_chunks(chunk_paths, tmpdir, len(chunk_paths))
            stream = heapq.merge(*[read_chunk(p) for p in chunk_paths], key=entry_key)
        else:
            buf.sort(key=entry_key)
            stream = iter(buf)

        if partitioned:
            write_partitioned(args, out_target, col_names, part_cols, stream)
        elif args.output == "-":
            out_f = sys.stdout
            close_out = False
        else:
            out_dir = os.path.dirname(os.path.abspath(args.output))
            try:
                fd, out_path_tmp = tempfile.mkstemp(prefix=".merge_out_", dir=out_dir)
            except OSError as e:
                die("cannot write output %s: %s" % (args.output, e))
            out_f = os.fdopen(fd, "w", encoding="utf-8", newline="")
            close_out = True
        if not partitioned:
            w = csv.writer(out_f, **csv_writer_kwargs(args))
            w.writerow(col_names)
            for _, _, out_row in stream:
                w.writerow([null_lit if v is None else v for v in out_row])
            out_f.flush()
        if not partitioned and close_out:
            out_f.close()
            os.replace(out_path_tmp, args.output)
            out_path_tmp = None
    finally:
        for src in sources:
            src.cleanup()
        if out_path_tmp is not None:
            try:
                out_f.close()
            except Exception:
                pass
            try:
                os.remove(out_path_tmp)
            except OSError:
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)
    return 0


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return run(args)
    except FatalError as e:
        sys.stderr.write("error: %s\n" % e.msg)
        return e.code
    except BrokenPipeError:
        try:
            sys.stdout = None
        except Exception:
            pass
        return 1
    except UnicodeDecodeError as e:
        sys.stderr.write("error: invalid UTF-8 in input: %s\n" % e)
        return 5
    except (EOFError, zlib.error, gzip.BadGzipFile) as e:
        sys.stderr.write("error: corrupt compressed input: %s\n" % e)
        return 5
    except csv.Error as e:
        sys.stderr.write("error: malformed CSV input: %s\n" % e)
        return 5


def _sig_handler(signum, frame):
    sys.exit(128 + signum)


if __name__ == "__main__":
    for _s in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if _s is not None:
            signal.signal(_s, _sig_handler)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
