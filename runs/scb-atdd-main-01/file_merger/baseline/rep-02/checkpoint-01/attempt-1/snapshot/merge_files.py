#!/usr/bin/env python3
"""CSV merger and sorter: merge many CSVs, align schemas, external sort."""

import argparse
import csv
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
from datetime import date, datetime, timedelta, timezone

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
# CSV input
# ---------------------------------------------------------------------------

def make_reader(f, args):
    kwargs = dict(delimiter=",", quotechar=args.csv_quotechar, strict=False)
    if args.csv_escapechar:
        kwargs["escapechar"] = args.csv_escapechar
        kwargs["doublequote"] = False
    else:
        kwargs["doublequote"] = True
    return csv.reader(f, **kwargs)


def open_input(path):
    return open(path, "r", encoding="utf-8-sig", newline="")


def iter_file(path, args):
    """Yield (header, row_iter)."""
    f = open_input(path)
    try:
        reader = make_reader(f, args)
        try:
            header = next(reader)
        except StopIteration:
            return None, iter(()), f
        return header, reader, f
    except Exception:
        f.close()
        raise


def header_index(header):
    idx = {}
    for i, name in enumerate(header):
        if name not in idx:
            idx[name] = i
    return idx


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


def infer_schema(paths, args):
    null_lit = args.csv_null_literal
    loose = args.infer == "loose"
    all_cols = set()
    # global candidate sets (loose) / per-file resolved types (strict)
    global_cands = {}
    file_types = {}  # col -> set of per-file inferred types
    forced_string = set()
    for path in paths:
        header, reader, f = iter_file(path, args)
        try:
            if header is None:
                continue
            idx = header_index(header)
            all_cols.update(idx.keys())
            cands = {}
            cache = {}
            for row in reader:
                n = len(row)
                for name, i in idx.items():
                    if i >= n:
                        continue
                    v = row[i]
                    if v == null_lit:
                        continue
                    if v == "":
                        if loose:
                            continue
                        # strict: a non-null empty string is a string value
                        cands[name] = set()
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
        finally:
            f.close()
        for name, c in cands.items():
            if loose:
                g = global_cands.get(name)
                if g is None:
                    global_cands[name] = set(c)
                else:
                    g &= c
            else:
                file_types.setdefault(name, set()).add(best_type(c))
    names = sorted(all_cols)
    types = []
    for name in names:
        if loose:
            c = global_cands.get(name)
            types.append(best_type(c) if c is not None else "string")
        else:
            ft = file_types.get(name)
            if not ft or len(ft) != 1 or name in forced_string:
                types.append("string")
            else:
                types.append(next(iter(ft)))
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


# ---------------------------------------------------------------------------
# Main processing
# ---------------------------------------------------------------------------

def row_stream(paths, names, types, args):
    """Yield (typed_values_for_key, output_cells) per row, in input order."""
    null_lit = args.csv_null_literal
    on_err = args.on_type_error
    ncol = len(names)
    for path in paths:
        header, reader, f = iter_file(path, args)
        try:
            if header is None:
                continue
            idx = header_index(header)
            mapping = [idx.get(n) for n in names]
            lineno = 1
            for row in reader:
                lineno += 1
                n = len(row)
                if n == 0:
                    continue
                typed = [None] * ncol
                out = [None] * ncol
                for j in range(ncol):
                    i = mapping[j]
                    if i is None or i >= n:
                        continue
                    v = row[i]
                    if v == null_lit:
                        continue
                    t = types[j]
                    if t == "string":
                        typed[j] = v
                        out[j] = v
                        continue
                    if v.strip() == "":
                        continue
                    try:
                        tv = PARSERS[t](v)
                    except CastError:
                        if on_err == "fail":
                            raise CastError(
                                "%s:%d: cannot cast %r to %s for column %r"
                                % (path, lineno, v, t, names[j]))
                        if on_err == "keep-string":
                            typed[j] = v
                            out[j] = v
                        continue
                    typed[j] = tv
                    out[j] = FORMATTERS[t](tv)
                yield typed, out
        finally:
            f.close()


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


def run(args):
    paths = args.inputs
    for p in paths:
        if not os.path.isfile(p):
            raise UsageError("input file not found: %s" % p)

    if args.schema:
        names, types = load_schema(args.schema)
    else:
        names, types = infer_schema(paths, args)

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        raise UsageError("invalid --key value")
    key_idx = []
    for k in keys:
        if k not in names:
            raise UsageError("key column %r not present in resolved schema" % k)
        key_idx.append(names.index(k))

    desc = args.desc
    budget = max(1, args.memory_limit_mb) * 1024 * 1024 // 4
    budget = max(budget, 256 * 1024)

    tmp_parent = args.temp_dir
    if tmp_parent:
        os.makedirs(tmp_parent, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="merge_files_", dir=tmp_parent)
    try:
        chunk_paths = []
        counter = [0]
        buf = []
        used = 0
        seq = 0
        for typed, out in row_stream(paths, names, types, args):
            key = build_key([typed[i] for i in key_idx], desc)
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
        if args.output == "-":
            out_f = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                                     newline="", write_through=False)
            close_out = False
        else:
            out_f = open(args.output, "w", encoding="utf-8", newline="")
            close_out = True
        try:
            w = csv.writer(out_f, delimiter=",", quotechar='"',
                           doublequote=True, lineterminator="\n",
                           quoting=csv.QUOTE_MINIMAL)
            w.writerow(names)
            for _, out in source:
                w.writerow([null_lit if c is None else c for c in out])
            out_f.flush()
        finally:
            if close_out:
                out_f.close()
            else:
                try:
                    out_f.detach()
                except Exception:
                    pass
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def parse_args(argv):
    p = argparse.ArgumentParser(description="Merge and sort CSV files.")
    p.add_argument("--output", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--desc", action="store_true")
    p.add_argument("--schema")
    p.add_argument("--infer", choices=["strict", "loose"], default="strict")
    p.add_argument("--on-type-error",
                   choices=["coerce-null", "fail", "keep-string"],
                   default="coerce-null")
    p.add_argument("--memory-limit-mb", type=int, default=256)
    p.add_argument("--temp-dir")
    p.add_argument("--csv-quotechar", default='"')
    p.add_argument("--csv-escapechar", default=None)
    p.add_argument("--csv-null-literal", default="")
    p.add_argument("inputs", nargs="+")
    args = p.parse_args(argv)
    if len(args.csv_quotechar) != 1:
        p.error("--csv-quotechar must be a single character")
    if args.csv_escapechar is not None and len(args.csv_escapechar) != 1:
        p.error("--csv-escapechar must be a single character")
    if args.memory_limit_mb <= 0:
        p.error("--memory-limit-mb must be positive")
    return args


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        run(args)
    except UsageError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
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
