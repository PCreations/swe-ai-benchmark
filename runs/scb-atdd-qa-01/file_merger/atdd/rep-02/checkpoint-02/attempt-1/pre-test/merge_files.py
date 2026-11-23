#!/usr/bin/env python3
"""CSV merger and sorter: merge many CSVs, align schemas, external-sort by key."""

import argparse
import csv
import datetime as dt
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

INT_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|z|[+-]\d{2}(:?\d{2})?)?$"
)
BOOL_TRUE = {"true", "1"}
BOOL_FALSE = {"false", "0"}

CHUNK = 2000  # records per pickle chunk in run files
MERGE_FANIN = 64


class CastError(Exception):
    pass


class UserError(Exception):
    pass


# --------------------------------------------------------------------- casting


def parse_int(s):
    t = s.strip()
    if not INT_RE.match(t):
        raise CastError
    return int(t)


def parse_float(s):
    t = s.strip()
    try:
        v = float(t)
    except ValueError:
        raise CastError
    if v != v or v in (float("inf"), float("-inf")):
        raise CastError
    return v


def parse_bool(s):
    t = s.strip().lower()
    if t in BOOL_TRUE:
        return True
    if t in BOOL_FALSE:
        return False
    raise CastError


def parse_date(s):
    t = s.strip()
    if not DATE_RE.match(t):
        raise CastError
    try:
        return dt.date.fromisoformat(t)
    except ValueError:
        raise CastError


def parse_timestamp(s):
    t = s.strip()
    if not (TS_RE.match(t) or DATE_RE.match(t)):
        raise CastError
    if t[-1] in "zZ":
        t = t[:-1] + "+00:00"
    try:
        v = dt.datetime.fromisoformat(t)
    except ValueError:
        raise CastError
    if v.tzinfo is None:
        v = v.replace(tzinfo=dt.timezone.utc)
    else:
        v = v.astimezone(dt.timezone.utc)
    return v


def fmt_float(v):
    r = repr(v)
    return r


def fmt_timestamp(v):
    if v.microsecond:
        return v.strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0") + "Z"
    return v.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_caster(typ):
    """Return fn(text) -> (sort_value, output_text); raises CastError."""
    if typ == "string":
        return lambda s: (s, s)
    if typ == "int":
        def c(s):
            v = parse_int(s)
            return v, str(v)
        return c
    if typ == "float":
        def c(s):
            v = parse_float(s)
            return v, fmt_float(v)
        return c
    if typ == "bool":
        def c(s):
            v = parse_bool(s)
            return int(v), ("true" if v else "false")
        return c
    if typ == "date":
        def c(s):
            v = parse_date(s)
            iso = v.isoformat()
            return iso, iso
        return c
    if typ == "timestamp":
        def c(s):
            v = parse_timestamp(s)
            out = fmt_timestamp(v)
            # sortable representation: full-precision UTC iso string
            return v.strftime("%Y-%m-%dT%H:%M:%S.%f"), out
        return c
    raise UserError(f"unknown type: {typ}")


# ------------------------------------------------------------------- inference


ALL_TYPES = frozenset(("int", "float", "bool", "date", "timestamp"))
# When several candidate types remain for a column, pick the most specific
# natural reading: a pure 0/1 column stays int, pure dates stay date.
RESOLVE_ORDER = ("date", "timestamp", "int", "bool", "float")


def classify(s):
    """Return the frozenset of types the value can be cast to (empty = string)."""
    t = s.strip()
    out = set()
    if INT_RE.match(t):
        out.update(("int", "float"))
    elif FLOAT_RE.match(t):
        out.add("float")
    if t.lower() in BOOL_TRUE or t.lower() in BOOL_FALSE:
        out.add("bool")
    if DATE_RE.match(t):
        try:
            dt.date.fromisoformat(t)
            out.update(("date", "timestamp"))
        except ValueError:
            pass
    elif TS_RE.match(t):
        try:
            parse_timestamp(t)
            out.add("timestamp")
        except CastError:
            pass
    return frozenset(out)


def combine(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return a & b


def resolve(cands):
    if cands is None:
        return None
    for t in RESOLVE_ORDER:
        if t in cands:
            return t
    return "string"


# ------------------------------------------------------------------------- io


def open_reader(path, args):
    f = open(path, "r", encoding="utf-8", newline="")
    kwargs = dict(delimiter=",", quotechar=args.csv_quotechar, doublequote=True)
    if args.csv_escapechar:
        kwargs["escapechar"] = args.csv_escapechar
    return f, csv.reader(f, **kwargs)


def is_null(cell, null_literal):
    return cell == "" or cell == null_literal


def infer_schema(paths, args):
    mode = args.infer
    names = set()
    global_types = {}
    per_file_types = []
    for path in paths:
        f, reader = open_reader(path, args)
        with f:
            header = next(reader, None)
            if header is None:
                per_file_types.append({})
                continue
            names.update(header)
            ftypes = {h: None for h in header}
            for row in reader:
                if not row:
                    continue
                for i, h in enumerate(header):
                    if i >= len(row):
                        break
                    cell = row[i]
                    if is_null(cell, args.csv_null_literal):
                        continue
                    cur = ftypes[h]
                    if cur is not None and not cur:
                        continue
                    ftypes[h] = combine(cur, classify(cell))
            per_file_types.append(ftypes)
    cols = sorted(names)
    result = []
    for name in cols:
        if mode == "loose":
            t = None
            for ft in per_file_types:
                if name in ft:
                    t = combine(t, ft[name])
            t = resolve(t)
        else:
            sets = [ft[name] for ft in per_file_types
                    if name in ft and ft[name] is not None]
            seen = {resolve(c) for c in sets}
            if len(seen) == 1:
                t = seen.pop()
            elif not seen:
                t = None
            else:
                # Files disagree on their natural type. The only accepted
                # reconciliation is 0/1 values in one file and bool words in
                # another; everything else is a conflict -> string.
                common = sets[0]
                for c in sets[1:]:
                    common = common & c
                t = "bool" if seen <= {"int", "bool"} and "bool" in common else "string"
        result.append((name, t or "string"))
    return result


def load_schema(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise UserError(f"cannot read schema {path}: {e}")
    cols = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(cols, list) or not cols:
        raise UserError("schema must contain a non-empty 'columns' list")
    result = []
    seen = set()
    for c in cols:
        if not isinstance(c, dict) or "name" not in c:
            raise UserError("each schema column needs a 'name'")
        typ = c.get("type", "string")
        if typ not in VALID_TYPES:
            raise UserError(f"invalid type {typ!r} for column {c['name']!r}")
        if c["name"] in seen:
            raise UserError(f"duplicate column {c['name']!r} in schema")
        seen.add(c["name"])
        result.append((c["name"], typ))
    return result


# ---------------------------------------------------------------- run storage


def write_run(records, tmpdir, idx):
    path = os.path.join(tmpdir, f"run-{idx:06d}.bin")
    with open(path, "wb") as f:
        for i in range(0, len(records), CHUNK):
            pickle.dump(records[i:i + CHUNK], f, protocol=pickle.HIGHEST_PROTOCOL)
    return path


def read_run(path):
    with open(path, "rb") as f:
        while True:
            try:
                chunk = pickle.load(f)
            except EOFError:
                return
            yield from chunk


def merge_runs(paths, reverse):
    iters = [read_run(p) for p in paths]
    return heapq.merge(*iters, key=lambda r: r[0], reverse=reverse)


# ----------------------------------------------------------------------- main


def build_parser():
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
    return p


def run(args):
    if len(args.csv_quotechar) != 1:
        raise UserError("--csv-quotechar must be a single character")
    if args.csv_escapechar is not None and len(args.csv_escapechar) != 1:
        raise UserError("--csv-escapechar must be a single character")
    if args.memory_limit_mb <= 0:
        raise UserError("--memory-limit-mb must be positive")
    for p in args.inputs:
        if not os.path.isfile(p):
            raise UserError(f"input file not found: {p}")

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(not k for k in keys):
        raise UserError("invalid --key")

    schema = load_schema(args.schema) if args.schema else infer_schema(args.inputs, args)
    col_names = [n for n, _ in schema]
    col_index = {n: i for i, n in enumerate(col_names)}
    for k in keys:
        if k not in col_index:
            raise UserError(f"key column {k!r} not in resolved schema")
    key_idx = [col_index[k] for k in keys]
    casters = [make_caster(t) for _, t in schema]
    ncols = len(schema)
    null_lit = args.csv_null_literal
    on_err = args.on_type_error
    reverse = args.desc
    seq_sign = -1 if reverse else 1

    budget = max(1 << 20, args.memory_limit_mb * (1 << 20) // 4)

    tmpdir = None
    runs = []
    buf = []
    buf_bytes = 0
    seq = 0
    try:
        for path in args.inputs:
            f, reader = open_reader(path, args)
            with f:
                header = next(reader, None)
                if header is None:
                    continue
                mapping = [(i, col_index[h]) for i, h in enumerate(header) if h in col_index]
                line_no = 1
                for row in reader:
                    line_no += 1
                    if not row:
                        continue
                    out = [null_lit] * ncols
                    sortv = [None] * ncols
                    nrow = len(row)
                    for src, dst in mapping:
                        if src >= nrow:
                            continue
                        cell = row[src]
                        if is_null(cell, null_lit):
                            continue
                        try:
                            sv, ov = casters[dst](cell)
                            sortv[dst] = (1, sv)
                            out[dst] = ov
                        except CastError:
                            if on_err == "fail":
                                raise UserError(
                                    f"{path}:{line_no}: cannot cast {cell!r} to "
                                    f"{schema[dst][1]} for column {schema[dst][0]!r}")
                            if on_err == "keep-string":
                                sortv[dst] = (2, cell)
                                out[dst] = cell
                    key = tuple(sortv[i] if sortv[i] is not None else (0,) for i in key_idx)
                    buf.append(((key, seq * seq_sign), out))
                    seq += 1
                    buf_bytes += 200 + sum(len(c) for c in out) * 2
                    if buf_bytes >= budget:
                        buf.sort(key=lambda r: r[0], reverse=reverse)
                        if tmpdir is None:
                            tmpdir = tempfile.mkdtemp(prefix="merge_files-", dir=args.temp_dir)
                        runs.append(write_run(buf, tmpdir, len(runs)))
                        buf = []
                        buf_bytes = 0

        buf.sort(key=lambda r: r[0], reverse=reverse)
        if runs:
            if buf:
                runs.append(write_run(buf, tmpdir, len(runs)))
            buf = []
            # multi-pass merge to bound open files
            counter = len(runs)
            while len(runs) > MERGE_FANIN:
                new_runs = []
                for i in range(0, len(runs), MERGE_FANIN):
                    group = runs[i:i + MERGE_FANIN]
                    path = os.path.join(tmpdir, f"run-{counter:06d}.bin")
                    counter += 1
                    with open(path, "wb") as fo:
                        chunk = []
                        for rec in merge_runs(group, reverse):
                            chunk.append(rec)
                            if len(chunk) >= CHUNK:
                                pickle.dump(chunk, fo, protocol=pickle.HIGHEST_PROTOCOL)
                                chunk = []
                        if chunk:
                            pickle.dump(chunk, fo, protocol=pickle.HIGHEST_PROTOCOL)
                    for g in group:
                        os.remove(g)
                    new_runs.append(path)
                runs = new_runs
            records = merge_runs(runs, reverse)
        else:
            records = iter(buf)

        write_output(args.output, col_names, records)
    finally:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)


def write_output(dest, header, records):
    if dest == "-":
        fo = sys.stdout
        close = False
        try:
            fo.reconfigure(newline="", encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    else:
        fo = open(dest, "w", encoding="utf-8", newline="")
        close = True
    try:
        w = csv.writer(fo, delimiter=",", quotechar='"', doublequote=True,
                       lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
        w.writerow(header)
        for _, out in records:
            w.writerow(out)
        fo.flush()
    finally:
        if close:
            fo.close()


def _on_signal(signum, frame):
    raise SystemExit(128 + signum)


def main(argv=None):
    for s in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if s is not None:
            try:
                signal.signal(s, _on_signal)
            except (ValueError, OSError):
                pass
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except UserError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except csv.Error as e:
        print(f"error: CSV parse error: {e}", file=sys.stderr)
        return 1
    except UnicodeDecodeError as e:
        print(f"error: input is not valid UTF-8: {e}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
