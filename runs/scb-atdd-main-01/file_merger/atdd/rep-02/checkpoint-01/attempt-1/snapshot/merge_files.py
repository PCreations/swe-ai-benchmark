#!/usr/bin/env python3
"""Merge multiple CSV files, align their schemas and output one globally sorted CSV.

Uses an external merge sort (sorted runs spilled to a temp directory) so that
inputs larger than ``--memory-limit-mb`` can be processed.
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
    pass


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
    if s.strip() in ("0", "1"):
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


# ---------------------------------------------------------------- input

def open_reader(path, dialect):
    fh = open(path, "r", encoding="utf-8", newline="")
    return fh, csv.reader(fh, **dialect)


def is_null(cell, null_literal):
    return cell == "" or cell == null_literal


def infer_schema(paths, dialect, mode, null_literal):
    """Return list of (name, type) sorted lexicographically by name."""
    names = set()
    global_cands = {}  # loose: column -> remaining candidate list
    per_file_types = {}  # strict: column -> set of inferred types per file
    for path in paths:
        fh, reader = open_reader(path, dialect)
        with fh:
            header = next(reader, None)
            if header is None:
                continue
            names.update(header)
            idx = {}
            for i, n in enumerate(header):
                idx.setdefault(n, i)
            if mode == "loose":
                cands = {n: global_cands.setdefault(n, list(PRIORITY)) for n in idx}
            else:
                cands = {n: list(PRIORITY) for n in idx}
            seen = {n: False for n in idx}
            for row in reader:
                if not row:
                    continue
                for n, i in idx.items():
                    c = cands[n]
                    cell = row[i] if i < len(row) else ""
                    if is_null(cell, null_literal):
                        if mode == "loose":
                            continue
                        c.clear()  # strict: empty values are not typed
                        continue
                    seen[n] = True
                    if not c:
                        continue
                    keep = []
                    for t in c:
                        try:
                            INFER_PARSERS[t](cell)
                            keep.append(t)
                        except CastError:
                            pass
                    c[:] = keep
            if mode == "loose":
                for n in idx:
                    if seen[n]:
                        per_file_types.setdefault(n, set()).add("seen")
            else:
                for n in idx:
                    t = cands[n][0] if (cands[n] and seen[n]) else "string"
                    per_file_types.setdefault(n, set()).add(t)
    schema = []
    for n in sorted(names):
        if mode == "loose":
            c = global_cands.get(n, [])
            t = c[0] if (c and "seen" in per_file_types.get(n, ())) else "string"
        else:
            ts = per_file_types.get(n, {"string"})
            t = next(iter(ts)) if len(ts) == 1 else "string"
        schema.append((n, t))
    return schema


def load_schema(path):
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
        typ = c.get("type", "string")
        if typ not in TYPES:
            raise MergeError(f"invalid type {typ!r} for column {name!r}")
        if name in seen:
            raise MergeError(f"duplicate column {name!r} in schema")
        seen.add(name)
        schema.append((name, typ))
    return schema


# ---------------------------------------------------------------- sorting

def make_rows(paths, dialect, schema, key_idx, on_error, null_literal):
    """Yield (sort_key, output_row) in input order."""
    types = [t for _, t in schema]
    parsers = [PARSERS[t] for t in types]
    for path in paths:
        fh, reader = open_reader(path, dialect)
        with fh:
            header = next(reader, None)
            if header is None:
                continue
            pos = {}
            for i, n in enumerate(header):
                pos.setdefault(n, i)
            src = [pos.get(n) for n, _ in schema]
            lineno = 1
            for row in reader:
                lineno += 1
                if not row:
                    continue
                out = []
                keyvals = {}
                for ci, si in enumerate(src):
                    cell = row[si] if (si is not None and si < len(row)) else ""
                    if is_null(cell, null_literal):
                        out.append(null_literal)
                        keyvals[ci] = (0,)
                        continue
                    typ = types[ci]
                    try:
                        v = parsers[ci](cell)
                    except CastError:
                        if on_error == "fail":
                            raise MergeError(
                                f"{path}:{lineno}: cannot cast {cell!r} to {typ} "
                                f"for column {schema[ci][0]!r}")
                        if on_error == "keep-string":
                            out.append(cell)
                            keyvals[ci] = (2, cell)
                        else:
                            out.append(null_literal)
                            keyvals[ci] = (0,)
                        continue
                    out.append(format_value(typ, v))
                    keyvals[ci] = (1, v)
                yield tuple(keyvals[k] for k in key_idx), out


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
    """Return an iterator of output rows, sorted stably by key."""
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
        return (it[1] for it in chunk)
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
    merged = heapq.merge(*(read_run(r) for r in runs), key=first_key, reverse=desc)
    return (it[1] for it in merged)


# ---------------------------------------------------------------- main

def single_char(value, flag):
    if value is None:
        return None
    if len(value) != 1:
        raise MergeError(f"{flag} must be a single character")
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
    p.add_argument("--csv-quotechar", default='"')
    p.add_argument("--csv-escapechar", default=None)
    p.add_argument("--csv-null-literal", default="")
    p.add_argument("inputs", nargs="+")
    return p


def run(args):
    quote = single_char(args.csv_quotechar, "--csv-quotechar")
    esc = single_char(args.csv_escapechar, "--csv-escapechar")
    dialect = {"delimiter": ",", "quotechar": quote, "doublequote": True,
               "strict": False}
    if esc is not None:
        dialect["escapechar"] = esc
    if args.memory_limit_mb is not None and args.memory_limit_mb <= 0:
        raise MergeError("--memory-limit-mb must be positive")
    for path in args.inputs:
        if not os.path.isfile(path):
            raise MergeError(f"input file not found: {path}")

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        raise MergeError("--key must list one or more column names")

    if args.schema:
        schema = load_schema(args.schema)
    else:
        schema = infer_schema(args.inputs, dialect, args.infer, args.csv_null_literal)
    names = [n for n, _ in schema]
    key_idx = []
    for k in keys:
        if k not in names:
            raise MergeError(f"key column {k!r} not present in resolved schema")
        key_idx.append(names.index(k))

    if args.temp_dir:
        if not os.path.isdir(args.temp_dir):
            raise MergeError(f"temp dir does not exist: {args.temp_dir}")
    work = tempfile.mkdtemp(prefix="merge_files-", dir=args.temp_dir)
    try:
        rows = make_rows(args.inputs, dialect, schema, key_idx,
                         args.on_type_error, args.csv_null_literal)
        sorted_rows = external_sort(rows, args.memory_limit_mb, work, args.desc)
        if args.output == "-":
            out_fh = sys.stdout
            close = False
            sys.stdout.reconfigure(newline="")
        else:
            out_fh = open(args.output, "w", encoding="utf-8", newline="")
            close = True
        try:
            w = csv.writer(out_fh, delimiter=",", quotechar='"', doublequote=True,
                           lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
            w.writerow(names)
            for row in sorted_rows:
                w.writerow(row)
            out_fh.flush()
        finally:
            if close:
                out_fh.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except MergeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
