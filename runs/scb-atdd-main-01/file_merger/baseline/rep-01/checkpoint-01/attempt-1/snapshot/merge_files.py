#!/usr/bin/env python3
"""CSV merger and sorter: merges multiple CSVs, aligns schemas, external-sorts output."""

import argparse
import csv
import datetime as _dt
import heapq
import io
import json
import os
import pickle
import re
import shutil
import signal
import sys
import tempfile

TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Priority for inference (highest first)
PRIORITY = ("timestamp", "date", "bool", "int", "float")

UTC = _dt.timezone.utc

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,9}))?)?"
    r"\s*(Z|z|UTC|[+-]\d{2}(?::?\d{2})?)?$"
)
_BOOL_TRUE = {"true", "t", "yes", "y", "1"}
_BOOL_FALSE = {"false", "f", "no", "n", "0"}


class CastError(Exception):
    pass


class FatalError(Exception):
    pass


# ---------------------------------------------------------------- parsing

def parse_int(s):
    t = s.strip()
    if not _INT_RE.match(t):
        raise CastError
    return int(t)


def parse_float(s):
    t = s.strip()
    if not _FLOAT_RE.match(t):
        raise CastError
    v = float(t)
    if v != v or v in (float("inf"), float("-inf")):
        raise CastError
    return v


def parse_bool(s):
    t = s.strip().lower()
    if t in _BOOL_TRUE:
        return True
    if t in _BOOL_FALSE:
        return False
    raise CastError


def parse_date(s):
    m = _DATE_RE.match(s.strip())
    if not m:
        raise CastError
    try:
        return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise CastError


def parse_timestamp(s):
    m = _TS_RE.match(s.strip())
    if not m:
        raise CastError
    y, mo, d, hh, mi, ss, frac, tz = m.groups()
    us = 0
    if frac:
        us = int((frac + "000000")[:6])
    tzinfo = UTC
    if tz and tz.upper() not in ("Z", "UTC"):
        sign = -1 if tz[0] == "-" else 1
        digits = tz[1:].replace(":", "")
        oh = int(digits[:2])
        om = int(digits[2:4]) if len(digits) > 2 else 0
        if oh > 23 or om > 59:
            raise CastError
        tzinfo = _dt.timezone(sign * _dt.timedelta(hours=oh, minutes=om))
    try:
        v = _dt.datetime(int(y), int(mo), int(d), int(hh), int(mi),
                         int(ss) if ss else 0, us, tzinfo=tzinfo)
    except ValueError:
        raise CastError
    return v.astimezone(UTC)


PARSERS = {
    "int": parse_int,
    "float": parse_float,
    "bool": parse_bool,
    "date": parse_date,
    "timestamp": parse_timestamp,
}


def fmt_value(typ, v):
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
        out = v.strftime("%Y-%m-%dT%H:%M:%S")
        if v.microsecond:
            out += ".%06d" % v.microsecond
        return out + "Z"
    return str(v)


def candidate_types(s):
    """Set of non-string types the value parses as."""
    out = set()
    for t in PRIORITY:
        try:
            PARSERS[t](s)
            out.add(t)
        except CastError:
            pass
    return out


def best_type(cands):
    for t in PRIORITY:
        if t in cands:
            return t
    return "string"


# ---------------------------------------------------------------- CSV IO

def make_reader(f, args):
    kw = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True,
          "strict": False}
    if args.csv_escapechar:
        kw["escapechar"] = args.csv_escapechar
    return csv.reader(f, **kw)


def open_input(path):
    return open(path, "r", encoding="utf-8-sig", newline="")


def read_header(path, args):
    with open_input(path) as f:
        r = make_reader(f, args)
        try:
            return next(r)
        except StopIteration:
            return []


# ---------------------------------------------------------------- schema

def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise FatalError("cannot read schema %s: %s" % (path, e))
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list):
        raise FatalError("schema must contain a 'columns' list")
    out = []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or "name" not in c:
            raise FatalError("invalid schema column entry: %r" % (c,))
        name = str(c["name"])
        typ = str(c.get("type", "string")).lower()
        if typ not in TYPES:
            raise FatalError("invalid type %r for column %r" % (typ, name))
        if name in seen:
            raise FatalError("duplicate column %r in schema" % name)
        seen.add(name)
        out.append((name, typ))
    return out


def infer_schema(inputs, args):
    names = set()
    per_file = []  # list of dict col -> set of candidate types (None = no obs)
    loose = args.infer == "loose"
    null_lit = args.csv_null_literal
    for path in inputs:
        with open_input(path) as f:
            r = make_reader(f, args)
            try:
                header = next(r)
            except StopIteration:
                per_file.append({})
                continue
            names.update(header)
            idx = {}
            for i, h in enumerate(header):
                idx.setdefault(h, i)
            cands = {h: None for h in idx}
            is_str = {h: False for h in idx}
            items = list(idx.items())
            n = len(header)
            for row in r:
                if not row:
                    continue
                for h, i in items:
                    if is_str[h]:
                        continue
                    v = row[i] if i < len(row) else None
                    if v is None or v == null_lit:
                        continue
                    if loose and v.strip() == "":
                        continue
                    c = candidate_types(v)
                    cur = cands[h]
                    cur = c if cur is None else (cur & c)
                    cands[h] = cur
                    if not cur:
                        is_str[h] = True
            del n
            per_file.append(cands)

    schema = []
    for name in sorted(names):
        if loose:
            total = None
            for fc in per_file:
                c = fc.get(name)
                if c is None:
                    continue
                total = c if total is None else (total & c)
            typ = "string" if total is None else best_type(total)
        else:
            types = set()
            for fc in per_file:
                c = fc.get(name)
                if c is None:
                    continue
                types.add(best_type(c))
            typ = types.pop() if len(types) == 1 else "string"
        schema.append((name, typ))
    return schema


# ---------------------------------------------------------------- sorting

class Desc(object):
    __slots__ = ("k",)

    def __init__(self, k):
        self.k = k

    def __lt__(self, other):
        return other.k < self.k

    def __gt__(self, other):
        return other.k > self.k

    def __eq__(self, other):
        return self.k == other.k

    def __le__(self, other):
        return other.k <= self.k

    def __ge__(self, other):
        return other.k >= self.k


def iter_run(path):
    with open(path, "rb") as f:
        while True:
            try:
                batch = pickle.load(f)
            except EOFError:
                return
            for rec in batch:
                yield rec


def write_run(records, tmpdir, counter):
    path = os.path.join(tmpdir, "run_%06d.bin" % counter)
    with open(path, "wb") as f:
        for i in range(0, len(records), 256):
            pickle.dump(records[i:i + 256], f, protocol=pickle.HIGHEST_PROTOCOL)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Merge and sort CSV files.")
    ap.add_argument("--output", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--desc", action="store_true")
    ap.add_argument("--schema")
    ap.add_argument("--infer", choices=["strict", "loose"], default="strict")
    ap.add_argument("--on-type-error", choices=["coerce-null", "fail", "keep-string"],
                    default="coerce-null")
    ap.add_argument("--memory-limit-mb", type=int, default=256)
    ap.add_argument("--temp-dir")
    ap.add_argument("--csv-quotechar", default='"')
    ap.add_argument("--csv-escapechar", default=None)
    ap.add_argument("--csv-null-literal", default="")
    ap.add_argument("inputs", nargs="+")
    args = ap.parse_args(argv)

    if len(args.csv_quotechar) != 1:
        raise FatalError("--csv-quotechar must be a single character")
    if args.csv_escapechar is not None:
        if args.csv_escapechar == "":
            args.csv_escapechar = None
        elif len(args.csv_escapechar) != 1:
            raise FatalError("--csv-escapechar must be a single character")
    if args.memory_limit_mb is not None and args.memory_limit_mb <= 0:
        raise FatalError("--memory-limit-mb must be positive")

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        raise FatalError("invalid --key value")

    for p in args.inputs:
        if not os.path.isfile(p):
            raise FatalError("input file not found: %s" % p)

    if args.schema:
        schema = load_schema(args.schema)
    else:
        schema = infer_schema(args.inputs, args)

    col_names = [n for n, _ in schema]
    col_types = [t for _, t in schema]
    name_to_pos = {n: i for i, n in enumerate(col_names)}
    for k in keys:
        if k not in name_to_pos:
            raise FatalError("key column %r not present in schema" % k)
    key_pos = [name_to_pos[k] for k in keys]

    tmp_parent = args.temp_dir
    if tmp_parent:
        os.makedirs(tmp_parent, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="merge_files_", dir=tmp_parent)
    out_f = None
    out_tmp = None
    try:
        budget = max(1 << 20, int(args.memory_limit_mb * (1 << 20) * 0.25))
        null_lit = args.csv_null_literal
        on_err = args.on_type_error
        ncols = len(col_names)
        runs = []
        records = []
        used = 0
        seq = 0
        is_key = [False] * ncols
        for kp in key_pos:
            is_key[kp] = True

        for path in args.inputs:
            with open_input(path) as f:
                r = make_reader(f, args)
                try:
                    header = next(r)
                except StopIteration:
                    continue
                hidx = {}
                for i, h in enumerate(header):
                    hidx.setdefault(h, i)
                src = [hidx.get(n) for n in col_names]
                lineno = 1
                for row in r:
                    lineno += 1
                    if not row:
                        continue
                    out_row = [None] * ncols
                    typed = [None] * ncols
                    rl = len(row)
                    size = 120 + 8 * ncols
                    for j in range(ncols):
                        si = src[j]
                        if si is None or si >= rl:
                            continue
                        v = row[si]
                        if v == null_lit:
                            continue
                        t = col_types[j]
                        if t == "string":
                            out_row[j] = v
                            typed[j] = (1, v)
                        else:
                            if args.infer == "loose" and not args.schema and v.strip() == "":
                                continue
                            try:
                                pv = PARSERS[t](v)
                                out_row[j] = fmt_value(t, pv)
                                typed[j] = (1, pv)
                            except CastError:
                                if on_err == "fail":
                                    raise FatalError(
                                        "%s:%d: cannot cast value %r in column %r to %s"
                                        % (path, lineno, v, col_names[j], t))
                                if on_err == "keep-string":
                                    out_row[j] = v
                                    typed[j] = (2, v)
                        if out_row[j] is not None:
                            size += 60 + len(out_row[j])
                    key = tuple(typed[kp] if typed[kp] is not None else (0,)
                                for kp in key_pos)
                    size += 80 * len(key_pos)
                    records.append((key, seq, out_row))
                    seq += 1
                    used += size
                    if used >= budget:
                        records.sort(key=_sort_key(args.desc))
                        runs.append(write_run(records, tmpdir, len(runs)))
                        records = []
                        used = 0

        sk = _sort_key(args.desc)
        records.sort(key=sk)
        if runs:
            if records:
                runs.append(write_run(records, tmpdir, len(runs)))
            records = []
            # multi-level merge to bound open files
            fan_in = 32
            counter = len(runs)
            while len(runs) > fan_in:
                new_runs = []
                for i in range(0, len(runs), fan_in):
                    group = runs[i:i + fan_in]
                    if len(group) == 1:
                        new_runs.append(group[0])
                        continue
                    merged = heapq.merge(*[iter_run(p) for p in group], key=sk)
                    path = os.path.join(tmpdir, "run_%06d.bin" % counter)
                    counter += 1
                    with open(path, "wb") as f:
                        batch = []
                        for rec in merged:
                            batch.append(rec)
                            if len(batch) >= 256:
                                pickle.dump(batch, f, protocol=pickle.HIGHEST_PROTOCOL)
                                batch = []
                        if batch:
                            pickle.dump(batch, f, protocol=pickle.HIGHEST_PROTOCOL)
                    for gp in group:
                        os.remove(gp)
                    new_runs.append(path)
                runs = new_runs
            stream = heapq.merge(*[iter_run(p) for p in runs], key=sk)
        else:
            stream = iter(records)

        if args.output == "-":
            out_f = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="")
        else:
            out_dir = os.path.dirname(os.path.abspath(args.output))
            fd, out_tmp = tempfile.mkstemp(prefix=".merge_out_", dir=out_dir)
            out_f = os.fdopen(fd, "w", encoding="utf-8", newline="")
        w = csv.writer(out_f, delimiter=",", quotechar='"', doublequote=True,
                       quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
        w.writerow(col_names)
        for _, _, out_row in stream:
            w.writerow([null_lit if v is None else v for v in out_row])
        out_f.flush()
        if out_tmp:
            out_f.close()
            out_f = None
            os.replace(out_tmp, args.output)
            out_tmp = None
        else:
            out_f.detach()
            out_f = None
    finally:
        if out_f is not None and out_tmp is not None:
            try:
                out_f.close()
            except Exception:
                pass
        if out_tmp is not None:
            try:
                os.remove(out_tmp)
            except OSError:
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)
    return 0


def _sort_key(desc):
    if desc:
        return lambda rec: (Desc(rec[0]), rec[1])
    return lambda rec: (rec[0], rec[1])


def _on_signal(signum, frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    for _s in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if _s is not None:
            try:
                signal.signal(_s, _on_signal)
            except (ValueError, OSError):
                pass
    try:
        sys.exit(main())
    except FatalError as e:
        sys.stderr.write("error: %s\n" % e)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        try:
            sys.stdout = None
        except Exception:
            pass
        sys.exit(1)
