#!/usr/bin/env python3
"""CSV merger and sorter: merges multiple CSVs, aligns schemas, external sort."""
import argparse
import csv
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
from datetime import date, datetime, timedelta, timezone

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


def die(msg, code=1):
    sys.stderr.write("error: %s\n" % msg)
    sys.exit(code)


def parse_args(argv):
    p = argparse.ArgumentParser(description="Merge and sort CSV files.")
    p.add_argument("--output", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--desc", action="store_true")
    p.add_argument("--schema")
    p.add_argument("--infer", choices=["strict", "loose"], default="strict")
    p.add_argument("--on-type-error", choices=["coerce-null", "fail", "keep-string"],
                   default="coerce-null")
    p.add_argument("--memory-limit-mb", type=int, default=256)
    p.add_argument("--temp-dir")
    p.add_argument("--csv-quotechar", default='"')
    p.add_argument("--csv-escapechar", default=None)
    p.add_argument("--csv-null-literal", default="")
    p.add_argument("inputs", nargs="+")
    return p.parse_args(argv)


class Reader:
    def __init__(self, args):
        self.quotechar = args.csv_quotechar
        self.escapechar = args.csv_escapechar
        if len(self.quotechar) != 1:
            die("--csv-quotechar must be a single character")
        if self.escapechar is not None and len(self.escapechar) != 1:
            die("--csv-escapechar must be a single character")

    def open(self, path):
        f = open(path, "r", encoding="utf-8-sig", newline="")
        kwargs = dict(delimiter=",", quotechar=self.quotechar, doublequote=True,
                      strict=False)
        if self.escapechar is not None and self.escapechar != self.quotechar:
            kwargs["escapechar"] = self.escapechar
        return f, csv.reader(f, **kwargs)


def is_null(s, null_literal):
    return s == "" or s == null_literal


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


def infer_schema(args, reader):
    null_lit = args.csv_null_literal
    all_cols = set()
    global_cands = {}  # loose: col -> set of candidate types
    file_votes = {}  # strict: col -> set of types voted by files
    for path in args.inputs:
        f, r = reader.open(path)
        with f:
            header = next(r, None)
            if header is None:
                continue
            all_cols.update(header)
            if args.infer == "loose":
                cands = [global_cands.setdefault(h, set(PRIORITY) | {"tsmix"})
                         for h in header]
            else:
                cands = [set(PRIORITY) for _ in header]
            observed = [False] * len(header)
            for row in r:
                if not row:
                    continue
                for i in range(min(len(row), len(header))):
                    s = row[i]
                    if is_null(s, null_lit):
                        continue
                    observed[i] = True
                    c = cands[i]
                    if not c:
                        continue
                    for t in list(c):
                        try:
                            if t == "tsmix":
                                parse_timestamp(s, allow_date=True)
                            else:
                                PARSERS[t](s)
                        except CastError:
                            c.discard(t)
            if args.infer == "strict":
                for i, h in enumerate(header):
                    if not observed[i]:
                        continue
                    t = next((t for t in PRIORITY if t in cands[i]), "string")
                    file_votes.setdefault(h, set()).add(t)
            else:
                for i, h in enumerate(header):
                    if observed[i]:
                        file_votes.setdefault(h, set()).add("obs")
    schema = []
    for col in sorted(all_cols):
        if col not in file_votes:
            typ = "string"
        elif args.infer == "strict":
            votes = file_votes[col]
            typ = next(iter(votes)) if len(votes) == 1 else "string"
        else:
            c = global_cands.get(col, set())
            typ = next((t for t in PRIORITY if t in c), None)
            if typ is None:
                typ = "timestamp" if "tsmix" in c else "string"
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


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    SortKey.desc = args.desc
    reader = Reader(args)
    null_lit = args.csv_null_literal

    for path in args.inputs:
        if not os.path.isfile(path):
            die("input file not found: %s" % path)

    keys = [k.strip() for k in args.key.split(",") if k.strip()]
    if not keys:
        die("--key requires at least one column")

    if args.schema:
        schema = load_schema(args.schema)
    else:
        schema = infer_schema(args, reader)

    col_names = [c[0] for c in schema]
    col_types = [c[1] for c in schema]
    col_index = {n: i for i, n in enumerate(col_names)}
    for k in keys:
        if k not in col_index:
            die("key column %r not present in resolved schema" % k)
    key_idx = [col_index[k] for k in keys]
    ncols = len(schema)

    mem_bytes = max(1, args.memory_limit_mb) * 1024 * 1024
    # Python objects are much larger than raw text; keep a conservative budget.
    chunk_budget = max(256 * 1024, mem_bytes // 12)

    if args.temp_dir:
        try:
            os.makedirs(args.temp_dir, exist_ok=True)
        except OSError as e:
            die("cannot create temp dir: %s" % e)
    tmpdir = tempfile.mkdtemp(prefix="merge_files_", dir=args.temp_dir)

    on_err = args.on_type_error
    out_f = None
    out_path_tmp = None
    try:
        chunk_paths = []
        buf = []
        buf_bytes = 0
        seq = 0
        for path in args.inputs:
            f, r = reader.open(path)
            with f:
                header = next(r, None)
                if header is None:
                    continue
                # map schema column -> input position (first occurrence)
                pos = {}
                for i, h in enumerate(header):
                    pos.setdefault(h, i)
                mapping = [pos.get(n) for n in col_names]
                for lineno, row in enumerate(r, start=2):
                    if not row:
                        continue
                    rlen = len(row)
                    out_row = [None] * ncols
                    typed = [None] * ncols
                    for j in range(ncols):
                        p = mapping[j]
                        if p is None or p >= rlen:
                            continue
                        s = row[p]
                        if is_null(s, null_lit):
                            continue
                        t = col_types[j]
                        if t == "string":
                            out_row[j] = s
                            typed[j] = (1, s)
                            continue
                        try:
                            v = cast_value(s, t)
                        except CastError:
                            if on_err == "fail":
                                die("%s:%d: cannot cast value %r in column %r to %s"
                                    % (path, lineno, s, col_names[j], t))
                            elif on_err == "keep-string":
                                out_row[j] = s
                                typed[j] = (2, s)
                            continue
                        out_row[j] = format_value(v, t)
                        typed[j] = (1, v)
                    k = tuple(typed[i] if typed[i] is not None else (0,)
                              for i in key_idx)
                    buf.append((k, seq, out_row))
                    seq += 1
                    buf_bytes += 200 + 3 * sum(len(x) for x in row) + 64 * ncols
                    if buf_bytes >= chunk_budget:
                        buf.sort(key=entry_key)
                        chunk_paths.append(write_chunk(tmpdir, len(chunk_paths), buf))
                        buf = []
                        buf_bytes = 0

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

        if args.output == "-":
            out_f = sys.stdout
            close_out = False
        else:
            out_dir = os.path.dirname(os.path.abspath(args.output))
            fd, out_path_tmp = tempfile.mkstemp(prefix=".merge_out_", dir=out_dir)
            out_f = os.fdopen(fd, "w", encoding="utf-8", newline="")
            close_out = True
        w = csv.writer(out_f, delimiter=",", quotechar='"', doublequote=True,
                       lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
        w.writerow(col_names)
        for _, _, out_row in stream:
            w.writerow([null_lit if v is None else v for v in out_row])
        out_f.flush()
        if close_out:
            out_f.close()
            os.replace(out_path_tmp, args.output)
            out_path_tmp = None
    except BrokenPipeError:
        try:
            sys.stdout = None
        except Exception:
            pass
        return 1
    finally:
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
