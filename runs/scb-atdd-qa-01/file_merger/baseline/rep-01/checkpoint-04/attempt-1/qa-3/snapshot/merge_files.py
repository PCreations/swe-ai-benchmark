#!/usr/bin/env python3
"""Multi-format merger: CSV/TSV/JSONL/Parquet inputs, schema reconciliation, external sort."""
import argparse
import ast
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


def die_raw(code, msg):
    """Fatal error reported verbatim as 'ERR <code> <msg>'."""
    e = FatalError(msg, code)
    e.raw = True
    raise e


def parse_args(argv):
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


def decode_json_cell(s):
    """Decode a CSV/TSV cell holding a single JSON literal; raises ValueError.

    Cells produced by CSV-style writers (e.g. a TSV written with quoting) may
    arrive still wrapped in quotes with doubled inner quotes; unwrap those."""
    st = s.strip()
    try:
        return _json_decoder.decode(st)
    except ValueError:
        if len(st) >= 2 and st[0] == '"' and st[-1] == '"':
            inner = st[1:-1]
            for cand in _unwrap_variants(inner):
                try:
                    return _json_decoder.decode(cand)
                except ValueError:
                    pass
            for cand in _unwrap_variants(inner):
                v = _py_literal(cand)
                if v is not _NO_LITERAL:
                    return v
        elif '\\"' in st and st[:1] in "{[":
            try:
                return _json_decoder.decode(st.replace('\\"', '"'))
            except ValueError:
                pass
        v = _py_literal(st)
        if v is not _NO_LITERAL:
            return v
        raise


def _unwrap_variants(inner):
    out = []
    for c in (inner.replace('""', '"'), inner, inner.replace('\\"', '"')):
        c = c.strip()
        if c not in out:
            out.append(c)
    return out


def _json_field_text(text, quote):
    """Return a JSON-decodable rendering of a raw delimited field, or None."""
    st = text.strip()
    cands = [st]
    if len(st) >= 2 and st[0] == quote and st[-1] == quote:
        cands = _unwrap_variants(st[1:-1]) + cands
    elif '\\"' in st:
        cands.append(st.replace('\\"', '"'))
    for c in cands:
        if c[:1] not in ("{", "["):
            continue
        try:
            _json_decoder.decode(c)
            return c
        except ValueError:
            pass
    return None


def json_aware_split(line, delim, quote):
    """Split one raw delimited record, keeping JSON object/array cells intact
    even when they are not properly quoted/escaped."""
    fields = []
    p = 0
    L = len(line)
    while True:
        c = line[p:p + 1]
        c2 = line[p + 1:p + 2]
        done = False
        if c in ("{", "[") or (c == quote and c2 in ("{", "[")):
            e = p
            while True:
                e = line.find(delim, e + 1)
                end = L if e < 0 else e
                txt = _json_field_text(line[p:end], quote)
                if txt is not None:
                    fields.append(txt)
                    p = end
                    done = True
                    break
                if e < 0:
                    break
        if not done:
            if c == quote and quote:
                buf = []
                i = p + 1
                while i < L:
                    ch = line[i]
                    if ch == quote:
                        if line[i + 1:i + 2] == quote:
                            buf.append(quote)
                            i += 2
                            continue
                        i += 1
                        break
                    buf.append(ch)
                    i += 1
                e = line.find(delim, i)
                end = L if e < 0 else e
                buf.append(line[i:end])
                fields.append("".join(buf))
                p = end
            else:
                e = line.find(delim, p)
                end = L if e < 0 else e
                fields.append(line[p:end])
                p = end
        if p >= L:
            return fields
        p += 1  # skip delimiter
        if p >= L:
            fields.append("")
            return fields


_NO_LITERAL = object()


def _py_literal(st):
    """Fallback: accept Python-literal renderings of JSON-like containers (as
    produced by str() of dicts/lists, e.g. {'a': True, 'b': None}).  Only
    containers are accepted so plain words are never reinterpreted."""
    if not st or st[0] not in "{[(":
        return _NO_LITERAL
    try:
        v = ast.literal_eval(st)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return _NO_LITERAL

    def conv(x):
        if x is None or isinstance(x, (str, bool)):
            return x
        if isinstance(x, int):
            return x if _INT64_MIN <= x <= _INT64_MAX else float(x)
        if isinstance(x, float):
            if math.isinf(x) or math.isnan(x):
                raise ValueError
            return x
        if isinstance(x, (list, tuple)):
            return [conv(e) for e in x]
        if isinstance(x, dict):
            out = {}
            for k, e in x.items():
                if not isinstance(k, str):
                    raise ValueError
                out[k] = conv(e)
            return out
        raise ValueError
    try:
        return conv(v)
    except ValueError:
        return _NO_LITERAL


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
        raw = []

        def lines():
            for ln in f:
                raw.append(ln)
                yield ln
        r = csv.reader(lines(), **kwargs)
        header = next(r, None)
        if header is None:
            return [], iter(())
        del raw[:]
        n = len(header)
        nested_names = getattr(args, "_nested_names", None) or ()
        nested_idx = [i for i, h in enumerate(header) if h in nested_names]
        null_lit = args.csv_null_literal
        quote = args.csv_quotechar

        def bad_cell(row, i):
            if i >= len(row):
                return False
            v = row[i]
            if is_null(v, null_lit):
                return False
            try:
                decode_json_cell(v)
                return False
            except ValueError:
                return True

        def gen():
            for row in r:
                text = "".join(raw)
                del raw[:]
                if not row:
                    continue
                if nested_idx and (len(row) != n or any(bad_cell(row, i) for i in nested_idx)):
                    alt = json_aware_split(text.rstrip("\r\n"), ",", quote)
                    if len(alt) == n and sum(bad_cell(alt, i) for i in nested_idx) < \
                            sum(bad_cell(row, i) for i in nested_idx) + (len(row) != n):
                        row = alt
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
        check_nested = not self.args.schema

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
                if check_nested:
                    for v in obj.values():
                        if isinstance(v, (dict, list)):
                            die_raw(6, "nested structure requires provided --schema")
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
            if pa.types.is_nested(t) and not self.args.schema:
                die_raw(6, "nested structure requires provided --schema")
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
            elif pa.types.is_nested(t):
                ft = _fix_arrow_type(t)
                if ft != t:
                    try:
                        arr = arr.cast(ft, safe=False)
                    except Exception:
                        pass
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


def _fix_arrow_type(t):
    """Replace ns timestamps / date64 / dictionaries inside nested arrow types."""
    pa = _pa()
    if pa.types.is_dictionary(t):
        return _fix_arrow_type(t.value_type)
    if pa.types.is_timestamp(t) and t.unit == "ns":
        return pa.timestamp("us", tz=t.tz)
    if pa.types.is_date64(t):
        return pa.date32()
    if pa.types.is_time(t):
        return pa.string()
    if pa.types.is_struct(t):
        return pa.struct([pa.field(t.field(i).name, _fix_arrow_type(t.field(i).type),
                                   t.field(i).nullable) for i in range(t.num_fields)])
    if pa.types.is_map(t):
        return pa.map_(_fix_arrow_type(t.key_type), _fix_arrow_type(t.item_type))
    if pa.types.is_large_list(t):
        return pa.large_list(_fix_arrow_type(t.value_type))
    if pa.types.is_fixed_size_list(t):
        return pa.list_(_fix_arrow_type(t.value_type))
    if pa.types.is_list(t):
        return pa.list_(_fix_arrow_type(t.value_type))
    return t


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
    if v is None or isinstance(v, (str, bool, int, float, dict, list, tuple)):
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
    if isinstance(v, (dict, list, tuple)):
        return canonical_json(json_normalize(v))
    return str(v)


def cast_any(v, typ):
    """Cast a (raw string or typed) value to typ; raises CastError."""
    if isinstance(v, str):
        return cast_value(v, typ)
    if isinstance(v, (dict, list, tuple)):
        raise CastError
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


# ---------------------------------------------------------------------------
# Type system: primitives are strings, "json" accepts anything, nested types
# are tuples ("struct", ((name, t), ...)), ("array", t), ("map", t).
# ---------------------------------------------------------------------------

BUILTIN_ALIASES = {
    "integer": "int", "long": "int", "double": "float", "number": "float",
    "boolean": "bool", "datetime": "timestamp", "timestamptz": "timestamp",
    "text": "string", "varchar": "string", "json": "json",
}

# Bare nested kind names without parameters accept any JSON of that shape.
BARE_NESTED = {"struct": "json", "array": ("array", "json"), "list": ("array", "json"),
               "map": ("map", "json")}


class TypeResolver:
    def __init__(self, user_aliases=None):
        self.user = user_aliases or {}
        self.cache = {}

    def resolve_name(self, name, stack=()):
        n = re.sub(r"\s+", " ", name.strip().lower())
        if n in VALID_TYPES:
            return n
        if n in stack:
            if n in BUILTIN_ALIASES or n in BARE_NESTED:
                # e.g. {"json": "json"} or {"long": "LONG"}: refers to the built-in.
                return self._builtin(n, stack)
            die("type alias cycle detected: %s" % " -> ".join(list(stack) + [n]), 2)
        if n in self.cache:
            return self.cache[n]
        if n in self.user:
            t = self.spec(self.user[n], stack + (n,))
            self.cache[n] = t
            return t
        if n in BUILTIN_ALIASES or n in BARE_NESTED:
            return self._builtin(n, stack)
        m = re.match(r"^(.*?)\s*(?:\(.*\)|\[.*\])$", n)
        if m and m.group(1):
            # Parameterized SQL-style names such as varchar(255) / decimal(10,2).
            return self.resolve_name(m.group(1), stack)
        die("unknown type %r" % name, 1)

    def _builtin(self, n, stack):
        if n in BARE_NESTED:
            return BARE_NESTED[n]
        target = BUILTIN_ALIASES[n]
        return "json" if target == "json" else self.resolve_name(target, stack + (n,))

    def spec(self, s, stack=()):
        """Resolve a type spec (string or dict)."""
        if isinstance(s, str):
            p = _TypeStrParser(s, self, stack)
            return p.parse_all()
        if isinstance(s, dict):
            return self._dict_spec(s, stack)
        die("invalid type specification %r" % (s,), 1)

    def _dict_spec(self, d, stack):
        items = {str(k).strip().lower(): v for k, v in d.items()}
        if "type" in items and len(items) >= 1 and not any(
                k in items for k in ("struct", "array", "list", "map")):
            kind = items["type"]
            if isinstance(kind, str) and kind.strip().lower() in ("struct", "array", "list",
                                                                  "map"):
                return self._dict_spec({kind.strip().lower(): items}, stack)
            return self.spec(kind, stack)
        if len(items) != 1:
            die("invalid type specification %r" % (d,), 1)
        kind, body = next(iter(items.items()))
        if kind == "struct":
            fields = body.get("fields") if isinstance(body, dict) else body
            if not isinstance(fields, list):
                die("struct type requires a 'fields' list", 1)
            out = []
            seen = set()
            for fdef in fields:
                if not isinstance(fdef, dict) or "name" not in fdef:
                    die("invalid struct field entry: %r" % (fdef,), 1)
                fname = str(fdef["name"])
                if fname in seen:
                    die("duplicate field %r in struct" % fname, 1)
                seen.add(fname)
                out.append((fname, self.spec(fdef.get("type", "string"), stack)))
            return ("struct", tuple(out))
        if kind in ("array", "list"):
            if isinstance(body, dict) and any(k in body for k in ("element", "items", "type")):
                el = body.get("element", body.get("items", body.get("type")))
            else:
                el = body
            return ("array", self.spec(el, stack))
        if kind == "map":
            if not isinstance(body, dict) or "value" not in body:
                die("map type requires a 'value' type", 1)
            kt = self.spec(body.get("key", "string"), stack)
            if kt != "string":
                die("map keys must be of type string", 1)
            return ("map", self.spec(body["value"], stack))
        if kind == "json":
            return "json"
        die("invalid type specification %r" % (d,), 1)


class _TypeStrParser:
    _IDENT = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_ .\-]*?(?:\s*\([^()]*\)|\s*\[[^\[\]]*\])?)\s*(?=[<>,:]|$)")
    _NAME = re.compile(r"\s*([^:<>,]+?)\s*:")

    def __init__(self, s, resolver, stack):
        self.s = s
        self.pos = 0
        self.r = resolver
        self.stack = stack

    def fail(self):
        die("unknown type %r" % self.s, 1)

    def peek(self):
        while self.pos < len(self.s) and self.s[self.pos].isspace():
            self.pos += 1
        return self.s[self.pos] if self.pos < len(self.s) else ""

    def expect(self, ch):
        if self.peek() != ch:
            self.fail()
        self.pos += 1

    def parse_all(self):
        t = self.parse()
        if self.peek() != "":
            self.fail()
        return t

    def parse(self):
        m = self._IDENT.match(self.s, self.pos)
        if not m or not m.group(1):
            self.fail()
        ident = m.group(1).strip().lower()
        self.pos = m.end()
        if self.peek() != "<":
            return self.r.resolve_name(ident, self.stack)
        self.pos += 1
        if ident in ("array", "list"):
            el = self.parse()
            self.expect(">")
            return ("array", el)
        if ident == "map":
            kt = self.parse()
            if kt != "string":
                die("map keys must be of type string", 1)
            self.expect(",")
            vt = self.parse()
            self.expect(">")
            return ("map", vt)
        if ident == "struct":
            fields = []
            seen = set()
            if self.peek() == ">":
                self.pos += 1
                return ("struct", ())
            while True:
                m = self._NAME.match(self.s, self.pos)
                if not m:
                    self.fail()
                fname = m.group(1)
                self.pos = m.end()
                if fname in seen:
                    die("duplicate field %r in struct" % fname, 1)
                seen.add(fname)
                fields.append((fname, self.parse()))
                c = self.peek()
                self.pos += 1
                if c == ">":
                    break
                if c != ",":
                    self.fail()
            return ("struct", tuple(fields))
        self.fail()


def load_aliases(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        die("cannot read type alias file %s: %s" % (path, e), 2)
    al = None
    if isinstance(data, dict):
        al = data.get("aliases", data)
    elif isinstance(data, list):
        al = data
    if isinstance(al, list):
        # [{"name": "smallint", "type": "int"}, ...]
        conv = {}
        for e in al:
            if not isinstance(e, dict):
                die("type alias file must contain an 'aliases' object", 2)
            name = e.get("name", e.get("alias"))
            target = e.get("type", e.get("target"))
            if not isinstance(name, str) or target is None:
                die("invalid alias entry %r" % (e,), 2)
            conv[name] = target
        al = conv
    if not isinstance(al, dict):
        die("type alias file must contain an 'aliases' object", 2)
    user = {}
    for k, v in al.items():
        if not isinstance(v, (str, dict)):
            die("invalid alias target for %r" % k, 2)
        user[re.sub(r"\s+", " ", str(k).strip().lower())] = v
    resolver = TypeResolver(user)
    for k in sorted(user):
        if k in VALID_TYPES:
            continue
        try:
            resolver.resolve_name(k)
        except FatalError as e:
            if e.code == 2:
                raise
            die("invalid alias %r: %s" % (k, e.msg), 2)
    return resolver


def is_nested_type(t):
    return not isinstance(t, str) or t == "json"


def type_str(t):
    if isinstance(t, str):
        return t
    if t[0] == "array":
        return "array<%s>" % type_str(t[1])
    if t[0] == "map":
        return "map<string,%s>" % type_str(t[1])
    return "struct<%s>" % ",".join("%s:%s" % (n, type_str(ft)) for n, ft in t[1])


def load_schema(path, resolver=None):
    resolver = resolver or TypeResolver()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        die("cannot read schema %s: %s" % (path, e))
    if isinstance(data, dict) and isinstance(data.get("aliases"), dict):
        for k, v in data["aliases"].items():
            k = re.sub(r"\s+", " ", str(k).strip().lower())
            if k not in resolver.user and isinstance(v, (str, dict)):
                resolver.user[k] = v
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list) or not cols:
        die("schema must contain a non-empty 'columns' list")
    out = []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or "name" not in c:
            die("invalid schema column entry: %r" % (c,))
        name = str(c["name"])
        try:
            typ = resolver.spec(c.get("type", "string"))
        except FatalError as e:
            if e.code == 2:
                raise
            die("invalid type %r for column %r: %s" % (c.get("type"), name, e.msg))
        if name in seen:
            die("duplicate column %r in schema" % name)
        seen.add(name)
        out.append((name, typ))
    return out


# ---------------------------------------------------------------------------
# Nested value casting / canonical JSON
# ---------------------------------------------------------------------------

def canonical_json(v):
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _is_pairs(v):
    return isinstance(v, list) and v and all(isinstance(e, tuple) and len(e) == 2 for e in v)


def json_normalize(v):
    """Normalize an arbitrary value into a JSON-ready structure (json type)."""
    if v is None or isinstance(v, (str, bool, int)):
        return v
    if isinstance(v, float):
        return None if (math.isinf(v) or math.isnan(v)) else v
    if isinstance(v, dict):
        return {str(k): json_normalize(v[k]) for k in sorted(v, key=str)}
    if isinstance(v, (list, tuple)):
        if _is_pairs(v):
            return json_normalize({to_string(normalize_value(k)): x for k, x in v})
        return [json_normalize(x) for x in v]
    v = normalize_value(v)
    if isinstance(v, datetime):
        return format_value(v, "timestamp")
    if isinstance(v, date):
        return v.isoformat()
    return v


def _stringify(v):
    if isinstance(v, str):
        return v
    if isinstance(v, (dict, list, tuple)):
        return canonical_json(json_normalize(v))
    return to_string(normalize_value(v))


def _path_join(path, seg, kind):
    if kind == "map":
        return "%s[%s]" % (path, json.dumps(seg, ensure_ascii=False))
    return "%s.%s" % (path, seg)


class NestedCaster:
    def __init__(self, on_err):
        self.on_err = on_err
        self.ctx = ("", 0)

    def fail(self, v, t, path):
        if self.on_err == "fail":
            die_raw(4, 'cannot cast "%s" to %s in field "%s" (file=%s line=%d)'
                    % (_stringify(v), type_str(t), path, self.ctx[0], self.ctx[1]))
        if self.on_err == "keep-string":
            return _stringify(v)
        return None

    def cast(self, v, t, path):
        if v is None:
            return None
        if t == "json":
            return json_normalize(v)
        if isinstance(t, str):
            if isinstance(v, (dict, list, tuple)):
                return self.fail(v, t, path)
            nv = normalize_value(v)
            if nv is None:
                return None
            if isinstance(nv, str) and nv == "" and t != "string":
                return None
            try:
                cv = cast_any(nv, t)
            except CastError:
                return self.fail(v, t, path)
            if t in ("int", "bool", "string"):
                return cv
            if t == "float":
                return cv
            return format_value(cv, t)
        kind = t[0]
        if isinstance(v, str) and v.strip()[:1] in ("{", "["):
            try:
                dv = decode_json_cell(v)
            except ValueError:
                dv = None
            if isinstance(dv, (dict, list)):
                v = dv
        if kind == "struct":
            if _is_pairs(v):
                v = {to_string(normalize_value(k)): x for k, x in v}
            if not isinstance(v, dict):
                return self.fail(v, t, path)
            return {n: self.cast(v.get(n), ft, _path_join(path, n, "struct"))
                    for n, ft in t[1]}
        if kind == "array":
            if not isinstance(v, (list, tuple)) or _is_pairs(v):
                return self.fail(v, t, path)
            et = t[1]
            return [self.cast(x, et, _path_join(path, i, "array")) for i, x in enumerate(v)]
        # map
        if _is_pairs(v):
            v = {to_string(normalize_value(k)): x for k, x in v}
        elif isinstance(v, list) and not v:
            v = {}
        if not isinstance(v, dict):
            return self.fail(v, t, path)
        vt = t[1]
        out = {}
        for k in sorted(v, key=str):
            ks = k if isinstance(k, str) else to_string(k)
            out[ks] = self.cast(v[k], vt, _path_join(path, ks, "map"))
        return out


# ---------------------------------------------------------------------------
# Field paths for keys / partitions
# ---------------------------------------------------------------------------

def parse_field_path(s):
    """Split 'a.b[0]["k"]' into [(seg, bracketed_quoted)]; returns None on syntax error."""
    segs = []
    i = 0
    n = len(s)
    cur = ""
    expect_seg = True
    while i < n:
        c = s[i]
        if c == ".":
            if expect_seg and not cur:
                return None
            if cur:
                segs.append((cur, False))
            cur = ""
            expect_seg = True
            i += 1
        elif c == "[":
            if cur:
                segs.append((cur, False))
                cur = ""
            elif not segs:
                return None
            j = i + 1
            if j < n and s[j] in "\"'":
                q = s[j]
                k = j + 1
                buf = ""
                while k < n and s[k] != q:
                    if s[k] == "\\" and k + 1 < n:
                        k += 1
                    buf += s[k]
                    k += 1
                if k + 1 >= n or s[k + 1] != "]":
                    return None
                segs.append((buf, True))
                i = k + 2
            else:
                k = s.find("]", j)
                if k < 0:
                    return None
                segs.append((s[j:k], False))
                i = k + 1
            expect_seg = False
        else:
            cur += c
            expect_seg = False
            i += 1
    if cur:
        segs.append((cur, False))
    elif expect_seg:
        return None
    return segs


def resolve_field_path(path, col_index, col_types, what):
    """Return (col_idx, steps, leaf_type); steps empty for top-level columns."""
    if path in col_index:
        j = col_index[path]
        t = col_types[j]
        if is_nested_type(t):
            die_raw(3, 'key column "%s" does not resolve to a primitive' % path)
        return j, (), t
    segs = parse_field_path(path)
    if not segs or segs[0][1] or segs[0][0] not in col_index:
        die("%s column %r not present in resolved schema" % (what, path), 3)
    j = col_index[segs[0][0]]
    t = col_types[j]
    steps = []
    for seg, quoted in segs[1:]:
        if not isinstance(t, tuple):
            die_raw(3, 'key column "%s" does not resolve to a primitive' % path)
        kind = t[0]
        if kind == "struct":
            ft = dict(t[1])
            if seg not in ft:
                die("%s column %r not present in resolved schema" % (what, path), 3)
            steps.append(seg)
            t = ft[seg]
        elif kind == "array":
            if quoted or not re.match(r"^\d+$", seg):
                die("%s column %r: array index must be a non-negative integer"
                    % (what, path), 3)
            steps.append(int(seg))
            t = t[1]
        else:
            if not quoted:
                die('%s column "%s": map lookups require a quoted key, e.g. ["key"]'
                    % (what, path), 3)
            steps.append(seg)
            t = t[1]
    if is_nested_type(t):
        die_raw(3, 'key column "%s" does not resolve to a primitive' % path)
    return j, tuple(steps), t


def extract_path(v, steps):
    for s in steps:
        if v is None:
            return None
        if isinstance(s, int):
            if not isinstance(v, list) or s >= len(v):
                return None
            v = v[s]
        else:
            if not isinstance(v, dict):
                return None
            v = v.get(s)
    return v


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

        resolver = load_aliases(args.type_alias_file) if args.type_alias_file \
            else TypeResolver()
        if args.schema:
            schema = load_schema(args.schema, resolver)
            for src in sources:
                if src.fmt == "parquet":
                    src.parquet_schema()
                    src.close()
        else:
            schema = infer_schema(args, sources)

        col_names = [c[0] for c in schema]
        col_types = [c[1] for c in schema]
        col_index = {n: i for i, n in enumerate(col_names)}
        key_specs = [resolve_field_path(k, col_index, col_types, "key") for k in keys]
        part_specs = [resolve_field_path(c, col_index, col_types, "partition")
                      for c in part_cols]
        nested_cols = [j for j, t in enumerate(col_types) if is_nested_type(t)]
        nested_set = set(nested_cols)
        args._nested_names = set(col_names[j] for j in nested_cols)
        caster = NestedCaster(args.on_type_error)
        ncols = len(schema)

        def typed_leaf(v, t):
            if v is None:
                return (0,)
            try:
                return (1, cast_any(v, t))
            except CastError:
                return (2, to_string(v))

        def fmt_typed(tv, t):
            if tv[0] == 0:
                return None
            if tv[0] == 2:
                return tv[1]
            return format_value(tv[1], t)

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
                    nvals = {}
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
                        if j in nested_set:
                            if mapping is not None and src.fmt != "parquet" \
                                    and isinstance(v, str):
                                try:
                                    v = decode_json_cell(v)
                                except ValueError:
                                    if on_err == "fail":
                                        die_raw(5, 'invalid JSON "%s" in field "%s" '
                                                '(file=%s line=%d)'
                                                % (v, col_names[j], path, lineno))
                                    if on_err == "keep-string":
                                        out_row[j] = v
                                        size += 3 * len(v)
                                    continue
                                if v is None:
                                    continue
                            caster.ctx = (path, lineno)
                            obj = caster.cast(v, t, col_names[j])
                            if obj is None:
                                continue
                            if isinstance(obj, str) and t != "json":
                                s = obj  # kept original string at the root
                            else:
                                s = canonical_json(obj)
                                nvals[j] = obj
                            out_row[j] = s
                            size += 3 * len(s)
                            continue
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
                    k = tuple((typed[i] if typed[i] is not None else (0,)) if not st
                              else typed_leaf(extract_path(nvals.get(i), st), lt)
                              for i, st, lt in key_specs)
                    if part_specs:
                        k = (tuple(hive_segment(out_row[i]) if not st else
                                   hive_segment(fmt_typed(
                                       typed_leaf(extract_path(nvals.get(i), st), lt), lt))
                                   for i, st, lt in part_specs), k)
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
        if getattr(e, "raw", False):
            sys.stderr.write("ERR %d %s\n" % (e.code, e.msg))
        else:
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
