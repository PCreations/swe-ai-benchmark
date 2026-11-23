#!/usr/bin/env python3
"""CSV merger and sorter: merges multiple CSVs, aligns schemas, sorts externally."""
import argparse
import csv
import datetime as _dt
import heapq
import json
import os
import pickle
import re
import shutil
import signal
import sys
import tempfile

VALID_TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Highest priority first
PRIORITY = ("timestamp", "date", "bool", "int", "float", "string")
ALL_TYPES = frozenset(VALID_TYPES)

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))


class MergeError(Exception):
    pass


# ---------------------------------------------------------------- parsing

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?"
    r"\s*(Z|z|UTC|[+-]\d{2}(?::?\d{2})?)?$"
)
_BOOL_TRUE = {"true", "t", "yes", "y", "1"}
_BOOL_FALSE = {"false", "f", "no", "n", "0"}
_BOOL_INFER = {"true", "false", "1", "0"}
UTC = _dt.timezone.utc


def parse_int(s):
    s = s.strip()
    if not _INT_RE.match(s):
        raise ValueError
    return int(s)


def parse_float(s):
    s = s.strip()
    if not _FLOAT_RE.match(s):
        raise ValueError
    return float(s)


def parse_bool(s):
    v = s.strip().lower()
    if v in _BOOL_TRUE:
        return True
    if v in _BOOL_FALSE:
        return False
    raise ValueError


def parse_date(s):
    m = _DATE_RE.match(s.strip())
    if not m:
        raise ValueError
    return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _parse_ts_strict(s):
    m = _TS_RE.match(s.strip())
    if not m:
        raise ValueError
    y, mo, d, h, mi, sec, frac, tz = m.groups()
    micro = 0
    if frac:
        micro = int((frac + "000000")[:6])
    dt = _dt.datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec or 0), micro)
    if tz is None or tz in ("Z", "z", "UTC"):
        tzinfo = UTC
    else:
        sign = 1 if tz[0] == "+" else -1
        body = tz[1:].replace(":", "")
        hh = int(body[:2])
        mm = int(body[2:4]) if len(body) > 2 else 0
        if hh > 23 or mm > 59:
            raise ValueError
        tzinfo = _dt.timezone(sign * _dt.timedelta(hours=hh, minutes=mm))
    return dt.replace(tzinfo=tzinfo).astimezone(UTC)


def parse_timestamp(s):
    try:
        return _parse_ts_strict(s)
    except ValueError:
        d = parse_date(s)  # date-only treated as midnight UTC
        return _dt.datetime(d.year, d.month, d.day, tzinfo=UTC)


def fmt_timestamp(dt):
    base = dt.strftime("%Y-%m-%dT%H:%M:%S")
    if dt.microsecond:
        base += ".%06d" % dt.microsecond
    return base + "Z"


PARSERS = {
    "string": lambda s: s,
    "int": parse_int,
    "float": parse_float,
    "bool": parse_bool,
    "date": parse_date,
    "timestamp": parse_timestamp,
}

FORMATTERS = {
    "string": lambda v: v,
    "int": str,
    "float": repr,
    "bool": lambda v: "true" if v else "false",
    "date": lambda v: v.isoformat(),
    "timestamp": fmt_timestamp,
}


def candidate_types(s):
    """Set of types a single non-null value is compatible with (for inference)."""
    t = s.strip()
    cands = {"string"}
    if t.lower() in _BOOL_INFER:
        cands.add("bool")
    if _INT_RE.match(t):
        cands.add("int")
        cands.add("float")
        return cands
    if _FLOAT_RE.match(t):
        try:
            float(t)
            cands.add("float")
        except ValueError:
            pass
        return cands
    if _DATE_RE.match(t):
        try:
            parse_date(t)
            cands.add("date")
        except ValueError:
            pass
        return cands
    if _TS_RE.match(t):
        try:
            _parse_ts_strict(t)
            cands.add("timestamp")
        except ValueError:
            pass
    return cands


def pick_type(cands):
    if cands is None:
        return None
    for t in PRIORITY:
        if t in cands:
            return t
    return "string"


# ---------------------------------------------------------------- CSV io

def make_reader(fh, args):
    kw = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True,
          "strict": False}
    if args.csv_escapechar:
        kw["escapechar"] = args.csv_escapechar
    return csv.reader(fh, **kw)


def open_input(path):
    return open(path, "r", encoding="utf-8-sig", newline="")


def read_header(reader):
    try:
        header = next(reader)
    except StopIteration:
        return None
    return header


def header_index(header):
    idx = {}
    for i, name in enumerate(header):
        if name not in idx:
            idx[name] = i
    return idx


def is_null(cell, null_literal):
    return cell == "" or cell == null_literal


# ---------------------------------------------------------------- schema

def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise MergeError("cannot read schema %s: %s" % (path, e))
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list) or not cols:
        raise MergeError("schema must contain a non-empty 'columns' list")
    names, types = [], []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or not isinstance(c.get("name"), str):
            raise MergeError("invalid schema column entry: %r" % (c,))
        t = c.get("type", "string")
        if t not in VALID_TYPES:
            raise MergeError("invalid type %r for column %r" % (t, c["name"]))
        if c["name"] in seen:
            raise MergeError("duplicate column %r in schema" % c["name"])
        seen.add(c["name"])
        names.append(c["name"])
        types.append(t)
    return names, types


def infer_schema(inputs, args):
    null_lit = args.csv_null_literal
    all_names = set()
    global_cands = {}   # loose: intersection across all files
    file_types = {}     # strict: name -> set of per-file inferred types
    for path in inputs:
        with open_input(path) as fh:
            reader = make_reader(fh, args)
            header = read_header(reader)
            if header is None:
                continue
            idx = header_index(header)
            names = list(idx.keys())
            positions = [idx[n] for n in names]
            all_names.update(names)
            local = [None] * len(names)
            for row in reader:
                if not row:
                    continue
                n = len(row)
                for j, p in enumerate(positions):
                    if p >= n:
                        continue
                    cell = row[p]
                    if is_null(cell, null_lit):
                        continue
                    cur = local[j]
                    if cur is not None and len(cur) == 1:
                        continue  # already string only
                    c = candidate_types(cell)
                    local[j] = c if cur is None else (cur & c)
            for j, name in enumerate(names):
                c = local[j]
                if c is None:
                    continue
                g = global_cands.get(name)
                global_cands[name] = c if g is None else (g & c)
                file_types.setdefault(name, set()).add(pick_type(c))
    names = sorted(all_names)
    types = []
    for name in names:
        if args.infer == "loose":
            t = pick_type(global_cands.get(name)) or "string"
        else:
            ft = file_types.get(name)
            if not ft:
                t = "string"
            elif len(ft) == 1:
                t = next(iter(ft))
            else:
                t = "string"
        types.append(t)
    return names, types


# ---------------------------------------------------------------- sort keys

class Desc(object):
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


def make_key_builder(desc):
    # Each raw key component is None (null) or (rank, value).
    if not desc:
        def build(raw):
            return tuple((0,) if c is None else (1, c) for c in raw)
    else:
        def build(raw):
            return tuple((1,) if c is None else (0, Desc(c)) for c in raw)
    return build


# ---------------------------------------------------------------- main work

def estimate_row_size(row_out):
    size = 120 + 8 * len(row_out)
    for v in row_out:
        size += 50 + len(v)
    return size


class Sorter(object):
    MAX_FANIN = 64

    def __init__(self, tmpdir, budget, desc):
        self.tmpdir = tmpdir
        self.budget = budget
        self.build = make_key_builder(desc)
        self.buf = []
        self.buf_bytes = 0
        self.chunks = []
        self.counter = 0

    def _sort_key(self, rec):
        return (self.build(rec[0]), rec[1])

    def add(self, raw_key, seq, row_out):
        rec = (raw_key, seq, row_out)
        self.buf.append(rec)
        self.buf_bytes += estimate_row_size(row_out) + 60 * len(raw_key)
        if self.buf_bytes >= self.budget:
            self._spill()

    def _new_chunk_path(self):
        self.counter += 1
        return os.path.join(self.tmpdir, "chunk_%06d.bin" % self.counter)

    def _write_chunk(self, records):
        path = self._new_chunk_path()
        with open(path, "wb") as fh:
            dump = pickle.dump
            proto = pickle.HIGHEST_PROTOCOL
            for rec in records:
                dump(rec, fh, proto)
        return path

    def _spill(self):
        if not self.buf:
            return
        self.buf.sort(key=self._sort_key)
        self.chunks.append(self._write_chunk(self.buf))
        self.buf = []
        self.buf_bytes = 0

    @staticmethod
    def _read_chunk(path):
        with open(path, "rb") as fh:
            load = pickle.load
            while True:
                try:
                    yield load(fh)
                except EOFError:
                    return

    def _merge_iters(self, paths):
        iters = [self._read_chunk(p) for p in paths]
        return heapq.merge(*iters, key=self._sort_key)

    def results(self):
        if not self.chunks:
            self.buf.sort(key=self._sort_key)
            buf, self.buf = self.buf, []
            return iter(buf)
        self._spill()
        chunks = self.chunks
        while len(chunks) > self.MAX_FANIN:
            new_chunks = []
            for i in range(0, len(chunks), self.MAX_FANIN):
                group = chunks[i:i + self.MAX_FANIN]
                if len(group) == 1:
                    new_chunks.append(group[0])
                    continue
                path = self._write_chunk(self._merge_iters(group))
                for g in group:
                    os.remove(g)
                new_chunks.append(path)
            chunks = new_chunks
        self.chunks = chunks
        return self._merge_iters(chunks)


def run(args):
    inputs = args.inputs
    for p in inputs:
        if not os.path.isfile(p):
            raise MergeError("input file not found: %s" % p)

    if args.schema:
        names, types = load_schema(args.schema)
    else:
        names, types = infer_schema(inputs, args)

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        raise MergeError("invalid --key specification")
    col_pos = {n: i for i, n in enumerate(names)}
    for k in keys:
        if k not in col_pos:
            raise MergeError("key column %r not present in resolved schema" % k)
    key_pos = [col_pos[k] for k in keys]

    if args.memory_limit_mb is not None and args.memory_limit_mb <= 0:
        raise MergeError("--memory-limit-mb must be positive")
    mem_mb = args.memory_limit_mb if args.memory_limit_mb else 256
    budget = max(256 * 1024, int(mem_mb * 1024 * 1024 * 0.25))

    temp_parent = args.temp_dir
    if temp_parent:
        os.makedirs(temp_parent, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="merge_files_", dir=temp_parent)
    try:
        _run_with_tmp(args, inputs, names, types, key_pos, tmpdir, budget)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _run_with_tmp(args, inputs, names, types, key_pos, tmpdir, budget):
    null_lit = args.csv_null_literal
    on_err = args.on_type_error
    parsers = [PARSERS[t] for t in types]
    formatters = [FORMATTERS[t] for t in types]
    ncols = len(names)
    key_set = set(key_pos)
    sorter = Sorter(tmpdir, budget, args.desc)
    seq = 0

    for path in inputs:
        with open_input(path) as fh:
            reader = make_reader(fh, args)
            header = read_header(reader)
            if header is None:
                continue
            idx = header_index(header)
            src = [idx.get(n, -1) for n in names]
            line_no = 1
            for row in reader:
                line_no += 1
                if not row:
                    continue
                n = len(row)
                out = [None] * ncols
                raw_key_map = {}
                for j in range(ncols):
                    p = src[j]
                    cell = row[p] if 0 <= p < n else None
                    if cell is None or is_null(cell, null_lit):
                        out[j] = null_lit
                        if j in key_set:
                            raw_key_map[j] = None
                        continue
                    try:
                        val = parsers[j](cell)
                    except (ValueError, OverflowError):
                        if on_err == "fail":
                            raise MergeError(
                                "%s:%d: cannot cast value %r in column %r to %s"
                                % (path, line_no, cell, names[j], types[j]))
                        if on_err == "keep-string":
                            out[j] = cell
                            if j in key_set:
                                raw_key_map[j] = (1, cell)
                        else:
                            out[j] = null_lit
                            if j in key_set:
                                raw_key_map[j] = None
                        continue
                    out[j] = formatters[j](val)
                    if j in key_set:
                        raw_key_map[j] = (0, val)
                raw_key = tuple(raw_key_map[j] for j in key_pos)
                sorter.add(raw_key, seq, out)
                seq += 1

    results = sorter.results()
    if args.output == "-":
        _write_output(sys.stdout, names, results)
        sys.stdout.flush()
    else:
        out_dir = os.path.dirname(os.path.abspath(args.output))
        fd, tmp_out = tempfile.mkstemp(prefix=".merge_out_", dir=out_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                _write_output(fh, names, results)
            os.replace(tmp_out, args.output)
        except BaseException:
            try:
                os.remove(tmp_out)
            except OSError:
                pass
            raise


def _write_output(fh, names, results):
    w = csv.writer(fh, delimiter=",", quotechar='"', doublequote=True,
                   quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    w.writerow(names)
    for rec in results:
        w.writerow(rec[2])


def single_char(name):
    def conv(v):
        if len(v) != 1:
            raise argparse.ArgumentTypeError("%s must be a single character" % name)
        return v
    return conv


def build_parser():
    p = argparse.ArgumentParser(description="Merge and sort CSV files.")
    p.add_argument("--output", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--desc", action="store_true")
    p.add_argument("--schema")
    p.add_argument("--infer", choices=["strict", "loose"], default="strict")
    p.add_argument("--on-type-error", choices=["coerce-null", "fail", "keep-string"],
                   default="coerce-null")
    p.add_argument("--memory-limit-mb", type=int)
    p.add_argument("--temp-dir")
    p.add_argument("--csv-quotechar", type=single_char("--csv-quotechar"), default='"')
    p.add_argument("--csv-escapechar", type=single_char("--csv-escapechar"), default=None)
    p.add_argument("--csv-null-literal", default="")
    p.add_argument("inputs", nargs="+")
    return p


def _on_signal(signum, frame):
    raise SystemExit(128 + signum)


def main(argv=None):
    args = build_parser().parse_args(argv)
    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass
    try:
        run(args)
    except MergeError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    except (OSError, csv.Error, UnicodeDecodeError) as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
