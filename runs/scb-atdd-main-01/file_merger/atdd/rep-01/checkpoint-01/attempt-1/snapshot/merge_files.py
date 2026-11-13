#!/usr/bin/env python3
"""CSV merger and sorter: merges multiple CSVs, aligns schemas, sorts globally.

Uses an external merge sort (sorted runs spilled to a temp directory) so that
inputs larger than --memory-limit-mb can be processed.
"""
import argparse
import csv
import heapq
import json
import os
import pickle
import re
import shutil
import sys
import tempfile
from datetime import date, datetime, timezone

VALID_TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Inference priority: highest first.
PRIORITY = ("timestamp", "date", "bool", "int", "float")

INT_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")

BOOL_TRUE = {"true", "1", "t", "yes", "y"}
BOOL_FALSE = {"false", "0", "f", "no", "n"}
INFER_BOOL = {"true", "false"}


class CastError(Exception):
    pass


class FatalError(Exception):
    pass


# ---------------------------------------------------------------------------
# Casting
# ---------------------------------------------------------------------------

def parse_int(s):
    if not INT_RE.match(s):
        raise CastError
    return int(s)


def parse_float(s):
    if not FLOAT_RE.match(s):
        raise CastError
    return float(s)


def parse_bool(s):
    low = s.strip().lower()
    if low in BOOL_TRUE:
        return True
    if low in BOOL_FALSE:
        return False
    raise CastError


def parse_date(s):
    if not DATE_RE.match(s):
        raise CastError
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise CastError


def parse_timestamp(s, require_time=False):
    if require_time and not TS_RE.match(s):
        raise CastError
    if not DATE_RE.match(s[:10]):
        raise CastError
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise CastError
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.replace(tzinfo=None)


def fmt_timestamp(dt):
    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def cast(value, typ):
    """Return (sort_value, output_text). Raises CastError."""
    if typ == "string":
        return value, value
    if typ == "int":
        v = parse_int(value)
        return v, str(v)
    if typ == "float":
        v = parse_float(value)
        return v, repr(v)
    if typ == "bool":
        v = parse_bool(value)
        return int(v), "true" if v else "false"
    if typ == "date":
        v = parse_date(value)
        return v.isoformat(), v.isoformat()
    if typ == "timestamp":
        v = parse_timestamp(value)
        return v, fmt_timestamp(v)
    raise CastError


def matches_for_inference(value, typ):
    try:
        if typ == "timestamp":
            parse_timestamp(value, require_time=True)
        elif typ == "date":
            parse_date(value)
        elif typ == "bool":
            if value.strip().lower() not in INFER_BOOL:
                return False
        elif typ == "int":
            parse_int(value)
        elif typ == "float":
            parse_float(value)
        return True
    except CastError:
        return False


# ---------------------------------------------------------------------------
# Input reading
# ---------------------------------------------------------------------------

def open_reader(path, args):
    fh = open(path, "r", encoding="utf-8", newline="")
    kwargs = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True}
    if args.csv_escapechar:
        kwargs["escapechar"] = args.csv_escapechar
    return fh, csv.reader(fh, **kwargs)


def read_header(path, args):
    fh, reader = open_reader(path, args)
    try:
        return next(reader, [])
    finally:
        fh.close()


def is_null(value, null_literal):
    return value == "" or (null_literal != "" and value == null_literal)


class Candidates:
    """Tracks which types remain possible for a column's observed values."""

    __slots__ = ("cands", "seen")

    def __init__(self):
        self.cands = list(PRIORITY)
        self.seen = False

    def observe(self, value):
        self.seen = True
        if self.cands:
            self.cands = [t for t in self.cands if matches_for_inference(value, t)]

    def result(self):
        if not self.seen:
            return None
        return self.cands[0] if self.cands else "string"


def infer_schema(paths, args):
    names = set()
    per_file = []
    global_c = {}
    for path in paths:
        fh, reader = open_reader(path, args)
        try:
            header = next(reader, [])
            names.update(header)
            file_c = {h: Candidates() for h in header}
            idx = list(enumerate(header))
            for row in reader:
                if not row:
                    continue
                for i, h in idx:
                    if i >= len(row):
                        continue
                    v = row[i]
                    if is_null(v, args.csv_null_literal):
                        continue
                    file_c[h].observe(v)
                    if args.infer == "loose":
                        global_c.setdefault(h, Candidates()).observe(v)
        finally:
            fh.close()
        per_file.append({h: c.result() for h, c in file_c.items()})

    columns = []
    for name in sorted(names):
        if args.infer == "loose":
            c = global_c.get(name)
            typ = c.result() if c else None
        else:
            types = {pf[name] for pf in per_file if pf.get(name) is not None}
            typ = types.pop() if len(types) == 1 else ("string" if types else None)
        columns.append((name, typ or "string"))
    return columns


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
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
        typ = c.get("type", "string")
        if typ not in VALID_TYPES:
            raise FatalError(f"invalid type {typ!r} for column {name!r}")
        if name in seen:
            raise FatalError(f"duplicate column {name!r} in schema")
        seen.add(name)
        out.append((name, typ))
    return out


# ---------------------------------------------------------------------------
# External sort
# ---------------------------------------------------------------------------

def generate_rows(paths, columns, key_idx, args):
    """Yield (sort_key, output_row) for every input row, in input order."""
    null_lit = args.csv_null_literal
    policy = args.on_type_error
    ncols = len(columns)
    for path in paths:
        fh, reader = open_reader(path, args)
        try:
            header = next(reader, [])
            pos = {}
            for i, h in enumerate(header):
                pos.setdefault(h, i)
            mapping = [(pos.get(name), typ) for name, typ in columns]
            line = 1
            for row in reader:
                line += 1
                if not row:
                    continue
                out = [null_lit] * ncols
                sortvals = [None] * ncols
                rlen = len(row)
                for j, (i, typ) in enumerate(mapping):
                    if i is None or i >= rlen:
                        continue
                    v = row[i]
                    if is_null(v, null_lit):
                        continue
                    try:
                        sv, text = cast(v, typ)
                        sortvals[j] = (1, sv)
                        out[j] = text
                    except CastError:
                        if policy == "fail":
                            raise FatalError(
                                f"{path}:{line}: cannot cast {v!r} to {typ} "
                                f"(column {columns[j][0]!r})")
                        if policy == "keep-string":
                            sortvals[j] = (2, v)
                            out[j] = v
                key = tuple(sortvals[k] if sortvals[k] is not None else (0,)
                            for k in key_idx)
                yield key, out
        finally:
            fh.close()


def row_cost(key, out):
    return 120 + sum(len(s) + 60 for s in out) + 80 * len(key)


def write_run(tmpdir, n, chunk):
    path = os.path.join(tmpdir, f"run{n:06d}.bin")
    with open(path, "wb") as fh:
        p = pickle.Pickler(fh, protocol=pickle.HIGHEST_PROTOCOL)
        for item in chunk:
            p.dump(item)
            p.clear_memo()
    return path


def read_run(path):
    with open(path, "rb", buffering=1 << 16) as fh:
        u = pickle.Unpickler(fh)
        while True:
            try:
                yield u.load()
            except EOFError:
                return


def sort_key(item):
    return item[0]


def merge_sort(rows, budget, tmpdir, desc):
    chunk = []
    used = 0
    runs = []
    for item in rows:
        chunk.append(item)
        used += row_cost(*item)
        if used >= budget:
            chunk.sort(key=sort_key, reverse=desc)
            runs.append(write_run(tmpdir, len(runs), chunk))
            chunk = []
            used = 0
    chunk.sort(key=sort_key, reverse=desc)
    if not runs:
        return iter(chunk)
    if chunk:
        runs.append(write_run(tmpdir, len(runs), chunk))
        chunk = None
    # heapq.merge breaks ties by run index, preserving stability.
    return heapq.merge(*(read_run(p) for p in runs), key=sort_key, reverse=desc)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def single_char(value, name):
    if value is None:
        return None
    if len(value) != 1:
        raise argparse.ArgumentTypeError(f"{name} must be a single character")
    return value


def build_parser():
    p = argparse.ArgumentParser(description="Merge and sort CSV files.")
    p.add_argument("--output", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--desc", action="store_true")
    p.add_argument("--schema")
    p.add_argument("--infer", choices=("strict", "loose"), default="strict")
    p.add_argument("--on-type-error", choices=("coerce-null", "fail", "keep-string"),
                   default="coerce-null")
    p.add_argument("--memory-limit-mb", type=int, default=256)
    p.add_argument("--temp-dir")
    p.add_argument("--csv-quotechar", default='"',
                   type=lambda v: single_char(v, "--csv-quotechar"))
    p.add_argument("--csv-escapechar", default=None,
                   type=lambda v: single_char(v, "--csv-escapechar"))
    p.add_argument("--csv-null-literal", default="")
    p.add_argument("inputs", nargs="+")
    return p


def run(args):
    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        raise FatalError("--key must list one or more column names")
    if args.memory_limit_mb <= 0:
        raise FatalError("--memory-limit-mb must be positive")
    for path in args.inputs:
        if not os.path.isfile(path):
            raise FatalError(f"input file not found: {path}")

    if args.schema:
        columns = load_schema(args.schema)
    else:
        columns = infer_schema(args.inputs, args)

    names = [c[0] for c in columns]
    missing = [k for k in keys if k not in names]
    if missing:
        raise FatalError(f"key column(s) not in schema: {', '.join(missing)}")
    key_idx = [names.index(k) for k in keys]

    if args.temp_dir:
        os.makedirs(args.temp_dir, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="merge_files_", dir=args.temp_dir)
    try:
        # Keep a conservative fraction of the limit for in-memory chunks.
        budget = max(256 * 1024, args.memory_limit_mb * 1024 * 1024 // 4)
        rows = generate_rows(args.inputs, columns, key_idx, args)
        merged = merge_sort(rows, budget, tmpdir, args.desc)

        if args.output == "-":
            out_fh = sys.stdout
            sys.stdout.reconfigure(newline="")
            close = False
        else:
            out_fh = open(args.output, "w", encoding="utf-8", newline="")
            close = True
        try:
            w = csv.writer(out_fh, delimiter=",", quotechar='"', doublequote=True,
                           lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
            w.writerow(names)
            for _, out in merged:
                w.writerow(out)
            out_fh.flush()
        finally:
            if close:
                out_fh.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except FatalError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (OSError, csv.Error, UnicodeDecodeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
