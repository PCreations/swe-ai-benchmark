#!/usr/bin/env python3
"""CSV merger and sorter: merges multiple CSVs, aligns schemas, external-sorts output."""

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
from datetime import date, datetime, timedelta, timezone

VALID_TYPES = ("string", "int", "float", "bool", "date", "timestamp")
# Inference priority (highest first); string is the fallback.
INFER_ORDER = ("timestamp", "date", "bool", "int", "float")

TRUE_VALUES = {"true", "t", "yes", "y", "1"}
FALSE_VALUES = {"false", "f", "no", "n", "0"}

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


# ---------------------------------------------------------------- CLI

def build_parser():
    p = argparse.ArgumentParser(prog="merge_files.py", description=__doc__)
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


def reader_kwargs(args):
    kw = {"delimiter": ",", "quotechar": args.csv_quotechar, "doublequote": True,
          "strict": False}
    if args.csv_escapechar:
        kw["escapechar"] = args.csv_escapechar
    return kw


def iter_csv(path, args):
    """Yield (header, row_iterator) for a CSV file."""
    f = open(path, "r", encoding="utf-8-sig", newline="")
    try:
        reader = csv.reader(f, **reader_kwargs(args))
        try:
            header = next(reader)
        except StopIteration:
            header = []
        yield header, reader
    finally:
        f.close()


def is_null(s, null_literal):
    return s == "" or (null_literal != "" and s == null_literal)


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


def infer_schema(args):
    loose = args.infer == "loose"
    columns = set()
    # per file: column -> feasible set (None = nothing observed)
    global_feasible = {}
    file_types = []  # list of dict col->type
    for path in args.inputs:
        feasible = {}
        for header, rows in iter_csv(path, args):
            columns.update(header)
            names = list(header)
            for row in rows:
                for i, name in enumerate(names):
                    if i >= len(row):
                        continue
                    v = row[i]
                    if is_null(v, args.csv_null_literal):
                        if loose or v != "":
                            continue
                        # strict: empty string is an observed non-parseable value
                        feasible[name] = set()
                        continue
                    cur = feasible.get(name)
                    if cur is None:
                        cur = set(INFER_ORDER)
                    if cur:
                        cur = cur & detect_type(v, cur)
                    feasible[name] = cur
        if loose:
            for name, s in feasible.items():
                g = global_feasible.get(name)
                global_feasible[name] = s if g is None else (g & s)
        else:
            ft = {}
            for name, s in feasible.items():
                ft[name] = best_type(s)
            file_types.append(ft)

    result = []
    for name in sorted(columns):
        if loose:
            s = global_feasible.get(name)
            typ = best_type(s) if s is not None else "string"
        else:
            types = {ft[name] for ft in file_types if name in ft}
            typ = types.pop() if len(types) == 1 else "string"
        result.append((name, typ))
    return result


def best_type(s):
    for t in INFER_ORDER:
        if t in s:
            return t
    return "string"


# ---------------------------------------------------------------- processing

def process_rows(args, schema, key_idx):
    """Yield (sort_key, output_row) in input order."""
    null_lit = args.csv_null_literal
    on_err = args.on_type_error
    names = [n for n, _ in schema]
    types = [t for _, t in schema]
    for path in args.inputs:
        for header, rows in iter_csv(path, args):
            pos = {}
            for i, h in enumerate(header):
                if h not in pos:
                    pos[h] = i
            mapping = [pos.get(n) for n in names]
            line = 1
            for row in rows:
                line += 1
                if not row:
                    continue
                out = []
                keyvals = {}
                for ci, src in enumerate(mapping):
                    typ = types[ci]
                    raw = row[src] if src is not None and src < len(row) else None
                    if raw is None or is_null(raw, null_lit):
                        out.append(null_lit)
                        keyvals[ci] = (0,)
                        continue
                    if typ == "string":
                        out.append(raw)
                        keyvals[ci] = (1, 0, raw)
                        continue
                    try:
                        v = PARSERS[typ](raw)
                    except CastError:
                        if on_err == "fail":
                            raise FatalError(
                                f"{path}:{line}: cannot cast value {raw!r} in column "
                                f"'{names[ci]}' to {typ}")
                        if on_err == "keep-string":
                            out.append(raw)
                            keyvals[ci] = (1, 1, raw)
                        else:
                            out.append(null_lit)
                            keyvals[ci] = (0,)
                        continue
                    out.append(format_value(typ, v))
                    keyvals[ci] = (1, 0, sortable(typ, v))
                key = tuple(keyvals[k] for k in key_idx)
                yield key, out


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
        raise FatalError("--memory-limit-mb must be positive")
    if len(args.csv_quotechar) != 1:
        raise FatalError("--csv-quotechar must be a single character")
    if args.csv_escapechar is not None and len(args.csv_escapechar) != 1:
        raise FatalError("--csv-escapechar must be a single character")
    for p in args.inputs:
        if not os.path.isfile(p):
            raise FatalError(f"input file not found: {p}")

    keys = [k.strip() for k in args.key.split(",")]
    if not keys or any(k == "" for k in keys):
        raise FatalError("--key must list one or more column names")

    schema = load_schema(args.schema) if args.schema else infer_schema(args)
    names = [n for n, _ in schema]
    key_idx = []
    for k in keys:
        if k not in names:
            raise FatalError(f"key column '{k}' not present in resolved schema")
        key_idx.append(names.index(k))

    budget = max(64 * 1024, args.memory_limit_mb * 1024 * 1024 // 4)
    if args.temp_dir:
        os.makedirs(args.temp_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="merge_files-", dir=args.temp_dir)
    try:
        runs = []
        chunk = []
        used = 0
        for rec in process_rows(args, schema, key_idx):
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


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except FatalError as e:
        sys.stderr.write(f"error: {e}\n")
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
