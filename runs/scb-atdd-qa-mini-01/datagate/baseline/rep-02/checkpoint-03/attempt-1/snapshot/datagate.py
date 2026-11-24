#!/usr/bin/env python3
"""datagate: fetch remote CSV files and expose them as JSON datasets."""

import argparse
import codecs
import csv
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 50 * 1024 * 1024

DATASETS = {}
LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# URL / fetching
# --------------------------------------------------------------------------

def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(400, "invalid source URL")
    try:
        host = parsed.hostname
        parsed.port  # raises ValueError on bad port
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "remote source returned HTTP %d" % e.code)
    except Exception as e:  # URLError, timeouts, connection errors...
        raise ApiError(404, "source unreachable: %s" % (getattr(e, "reason", None) or e))
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source too large")
    return data, ctype


# --------------------------------------------------------------------------
# Decoding
# --------------------------------------------------------------------------

def resolve_charset(charset):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:\-]*", charset or ""):
        raise ApiError(400, "malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "unsupported charset: %s" % charset)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "unsupported charset: %s" % charset)
    return info.name


def decode_with(data, charset):
    try:
        text = data.decode(charset)
    except (UnicodeDecodeError, LookupError):
        raise ApiError(400, "content cannot be decoded with charset %s" % charset)
    return text.lstrip("﻿")


def detect_decode(data):
    boms = [
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    ]
    for bom, enc in boms:
        if data.startswith(bom):
            try:
                return data.decode(enc).lstrip("﻿")
            except UnicodeDecodeError:
                break
    # UTF-16 without BOM: many NUL bytes in alternating positions
    if len(data) >= 4 and data.count(b"\x00") > len(data) // 4:
        even = data[0::2].count(b"\x00")
        odd = data[1::2].count(b"\x00")
        enc = "utf-16-le" if odd > even else "utf-16-be"
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


# --------------------------------------------------------------------------
# CSV parsing
# --------------------------------------------------------------------------

CANDIDATES = [",", ";", "\t", "|"]


class _Rows(list):
    """List of parsed records that also remembers each record's 1-based
    row number in the source file (header is row 1)."""

    def __init__(self):
        super().__init__()
        self.nums = []


def split_rows(text, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim,
                        quotechar='"', doublequote=True, strict=False)
    rows = _Rows()
    try:
        for recno, row in enumerate(reader, start=1):
            if not row or all(c.strip() == "" for c in row):
                continue
            rows.append(row)
            rows.nums.append(recno)
    except csv.Error:
        return None
    return rows


def score_delim(text, delim):
    rows = split_rows(text, delim)
    if not rows or len(rows) < 1:
        return None, (0, 0, 0)
    sample = rows[:200]
    ncols = len(sample[0])
    consistent = sum(1 for r in sample if len(r) == ncols)
    ratio = consistent / len(sample)
    if ncols < 2:
        # single-column candidate: lowest priority, valid only if every row
        # has exactly one field
        return rows, (1 if ratio == 1.0 else 0, ratio, ncols)
    return rows, (2 if ratio >= 0.8 else 0, ratio, ncols)


def looks_non_tabular(text, ctype):
    ct = ctype.lower().split(";")[0].strip()
    if ct in ("text/html", "application/xhtml+xml", "application/json",
              "application/xml", "text/xml", "application/javascript",
              "image/png", "image/jpeg", "image/gif", "application/pdf",
              "application/zip", "application/octet-stream+binary"):
        return True
    s = text.lstrip()[:512].lower()
    if s.startswith("<") and ("<html" in s or "<!doctype" in s or "<?xml" in s or "<body" in s or "<div" in s):
        return True
    if s[:1] in ("{", "["):
        try:
            json.loads(text)
            return True
        except ValueError:
            pass
    if "\x00" in text[:4096]:
        return True
    return False


def parse_csv(text, ctype):
    if not text.strip():
        raise ApiError(400, "empty content is not tabular")
    if looks_non_tabular(text, ctype):
        raise ApiError(400, "content is not tabular")
    best = None
    best_score = None
    for d in CANDIDATES:
        rows, score = score_delim(text, d)
        if rows is None:
            continue
        if best_score is None or score > best_score:
            best, best_score, best_delim = rows, score, d
    if best is None or best_score[0] == 0:
        raise ApiError(400, "content is not tabular (no delimiter detected)")
    rows = best
    if len(rows) < 2:
        raise ApiError(400, "a header row and at least one data row are required")
    header = list(rows[0])
    n = len(header)
    data = []
    raw = []
    rowids = list(rows.nums[1:])
    for r in rows[1:]:
        if len(r) < n:
            r = r + [""] * (n - len(r))
        elif len(r) > n:
            extra = r[n:]
            if any(c.strip() for c in extra):
                # tolerate only trailing empty fields
                r = r[:n]
            else:
                r = r[:n]
        raw.append(list(r))
        data.append([convert_value(v, best_delim) for v in r])
    return header, data, rowids, raw


INT_RE = re.compile(r"[+-]?(?:0|[1-9]\d*)")
DEC_RE = re.compile(r"[+-]?(?:\d+\.\d+|\.\d+|\d+\.)(?:[eE][+-]?\d+)?|[+-]?\d+[eE][+-]?\d+")
DEC_COMMA_RE = re.compile(r"[+-]?\d+,\d+")


def convert_value(v, delim):
    s = v.strip()
    if not s:
        return v
    if INT_RE.fullmatch(s):
        return int(s)
    if DEC_RE.fullmatch(s):
        f = float(s)
        if f != f or f in (float("inf"), float("-inf")):
            return v
        return f
    if delim != "," and DEC_COMMA_RE.fullmatch(s):
        return float(s.replace(",", "."))
    return v


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------

def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def handle_convert(params):
    sources = params.get("source")
    if not sources or not sources[0].strip():
        raise ApiError(400, "missing required parameter: source")
    source = sources[0]
    validate_url(source)
    charset = None
    if "charset" in params:
        charset = resolve_charset(params["charset"][0].strip())
    data, ctype = fetch(source)
    text = decode_with(data, charset) if charset else detect_decode(data)
    columns, rows, rowids, raw = parse_csv(text, ctype)
    did = dataset_id(source)
    with LOCK:
        DATASETS[did] = {"columns": columns, "rows": rows, "rowids": rowids,
                         "raw": raw}
    return 200, {"ok": True, "endpoint": "/datasets/%s" % did}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc",
                  "_rowid", "_total")
UINT_RE = re.compile(r"[0-9]+")


def _single(params, name):
    vals = params.get(name)
    if vals is None:
        return None
    if len(vals) > 1:
        raise ApiError(400, "parameter %s may only be specified once" % name)
    return vals[0]


def _parse_int(value, name, minimum):
    if value is None:
        return None
    kind = "positive" if minimum > 0 else "non-negative"
    if not UINT_RE.fullmatch(value) or int(value) < minimum:
        raise ApiError(400, "%s must be a %s integer" % (name, kind))
    return int(value)


def sort_key(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (1, value, "")
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return (0, 0, "")
    return (2, 0, str(value))


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = float(os.environ.get("DATAGATE_QUERY_TIMEOUT", "10"))


def parse_filters(params):
    """Return a list of (column, comparator, value, numeric_value)."""
    filters = []
    for key, vals in params.items():
        if key.startswith("_") or "__" not in key:
            continue
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, "invalid comparator '%s' in filter %s "
                           "(expected one of: exact, contains, less, greater)"
                           % (comparator, key))
        if len(vals) > 1:
            raise ApiError(400, "duplicate filter key: %s" % key)
        value = vals[0]
        num = None
        if comparator in ("less", "greater"):
            num = _to_float(value)
            if num is None:
                raise ApiError(400, "filter %s requires a numeric value, got '%s'"
                               % (key, value))
        filters.append((column, comparator, value, num))
    return filters


def _to_float(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
    else:
        try:
            f = float(str(value).strip())
        except (ValueError, OverflowError):
            return None
    if f != f:
        return None
    return f


def _text_forms(raw, conv):
    forms = [raw]
    if isinstance(conv, (int, float)) and not isinstance(conv, bool):
        alt = json.dumps(conv)
        if alt != raw:
            forms.append(alt)
    return forms


def _match(comparator, value, num, raw, conv):
    if comparator == "exact":
        return value in _text_forms(raw, conv)
    if comparator == "contains":
        return any(value in f for f in _text_forms(raw, conv))
    stored = _to_float(conv)
    if stored is None:
        stored = _to_float(raw)
    if stored is None:
        return False
    if comparator == "less":
        return stored < num
    return stored > num


def handle_dataset(did, params):
    start = time.perf_counter()
    for name in CONTROL_PARAMS:
        _single(params, name)
    size = _parse_int(_single(params, "_size"), "_size", 1)
    offset = _parse_int(_single(params, "_offset"), "_offset", 0)
    size = DEFAULT_LIMIT if size is None else size
    offset = 0 if offset is None else offset
    shape = _single(params, "_shape")
    if shape is None:
        shape = "lists"
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects'")
    hide = {}
    for name in ("_rowid", "_total"):
        v = _single(params, name)
        if v is not None and v != "hide":
            raise ApiError(400, "%s only accepts the value 'hide'" % name)
        hide[name] = v == "hide"
    filters = parse_filters(params)
    sort_asc = _single(params, "_sort")
    sort_desc = _single(params, "_sort_desc")
    for pname, val in (("_sort", sort_asc), ("_sort_desc", sort_desc)):
        if val is not None and val == "":
            raise ApiError(400, "%s requires a column name" % pname)

    with LOCK:
        ds = DATASETS.get(did)
    if ds is None:
        raise ApiError(404, "dataset not found")
    columns = list(ds["columns"])

    def col_index(name, pname):
        if name is None:
            return None
        if name not in columns:
            raise ApiError(400, "%s: unknown column: %s" % (pname, name))
        return columns.index(name)

    asc_idx = col_index(sort_asc, "_sort")
    desc_idx = col_index(sort_desc, "_sort_desc")

    compiled = []
    for column, comparator, value, num in filters:
        if column not in columns:
            raise ApiError(400, "unknown filter column: %s" % column)
        compiled.append((columns.index(column), comparator, value, num))

    raw_rows = ds.get("raw") or ds["rows"]
    indexed = []
    deadline = start + QUERY_TIMEOUT
    for i, (rowid, row) in enumerate(zip(ds["rowids"], ds["rows"])):
        if compiled and (i & 1023) == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "query timed out")
        if compiled:
            raw = raw_rows[i]
            ok = True
            for idx, comparator, value, num in compiled:
                rv = raw[idx]
                if not isinstance(rv, str):
                    rv = "" if rv is None else str(rv)
                if not _match(comparator, value, num, rv, row[idx]):
                    ok = False
                    break
            if not ok:
                continue
        indexed.append((rowid, row))
    if time.perf_counter() > deadline:
        raise ApiError(400, "query timed out")
    if desc_idx is not None:
        # Python's sort with reverse=True preserves the order of equal items
        indexed.sort(key=lambda t: sort_key(t[1][desc_idx]), reverse=True)
    elif asc_idx is not None:
        indexed.sort(key=lambda t: sort_key(t[1][asc_idx]))
    total = len(indexed)
    page = indexed[offset:offset + size]

    if shape == "objects":
        out_rows = []
        for rowid, r in page:
            obj = {}
            if not hide["_rowid"]:
                obj["rowid"] = rowid
            for c, v in zip(columns, r):
                if c not in obj:
                    obj[c] = v
            out_rows.append(obj)
    else:
        out_rows = [list(r) for _, r in page]

    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    payload = {"ok": True, "columns": columns, "rows": out_rows}
    if not hide["_total"]:
        payload["total"] = total
    payload["query_ms"] = round(elapsed, 3)
    return 200, payload


class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            parts = urllib.parse.urlsplit(self.path)
            path = parts.path
            params = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
            if path.rstrip("/") == "/convert":
                status, payload = handle_convert(params)
            else:
                m = re.fullmatch(r"/datasets/([^/]+)/?", path)
                if m:
                    status, payload = handle_dataset(m.group(1), params)
                else:
                    raise ApiError(404, "route not found")
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "internal error: %s" % e}
        self.send_json(status, payload)

    do_HEAD = do_GET

    def _not_allowed(self):
        self.send_json(405, {"ok": False, "error": "method not allowed"})

    do_POST = do_PUT = do_DELETE = do_PATCH = _not_allowed


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="cmd")
    start = sub.add_parser("start")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.cmd != "start":
        parser.print_help()
        return 2
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
