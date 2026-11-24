#!/usr/bin/env python3
"""datagate: fetch remote CSV files and expose them as JSON datasets."""
import argparse
import codecs
import csv
import hashlib
import io
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROW_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 64 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))

DATASETS = {}
DATASETS_LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# helpers

def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def validate_url(source):
    if not source or source.strip() != source or any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")
    try:
        parsed = urllib.parse.urlsplit(source)
        _ = parsed.port  # raises ValueError for bad ports
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ApiError(400, "invalid source URL: only http and https URLs are supported")


def validate_charset(charset):
    if not charset or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]*$", charset):
        raise ApiError(400, "malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "unsupported charset: %s" % charset)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "unsupported charset: %s" % charset)
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0",
                                                  "Accept": "text/csv, text/plain, */*"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "source returned HTTP error %d" % e.code)
    except Exception as e:  # URLError, timeouts, connection errors, ...
        raise ApiError(404, "source unreachable: %s" % (getattr(e, "reason", None) or e))
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source file too large")
    return data, ctype


def detect_and_decode(data):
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
                return data.decode(enc)
            except UnicodeDecodeError:
                break
    # UTF-16 without BOM: many NUL bytes at alternating positions
    if len(data) >= 4 and data.count(b"\x00") > len(data) // 4:
        even_nuls = data[0::2].count(b"\x00")
        odd_nuls = data[1::2].count(b"\x00")
        enc = "utf-16-be" if even_nuls > odd_nuls else "utf-16-le"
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


def decode(data, charset):
    if charset is None:
        return detect_and_decode(data)
    try:
        text = data.decode(charset)
    except (UnicodeDecodeError, LookupError):
        raise ApiError(400, "could not decode source with charset %s" % charset)
    if text.startswith("﻿"):
        text = text[1:]
    return text


def _parse(text, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim, quotechar='"',
                        skipinitialspace=False, strict=False)
    rows = _Rows()
    for num, row in enumerate(reader, start=1):
        if not row or all(c.strip() == "" for c in row):
            continue
        rows.append(row)
        rows.nums.append(num)
    return rows


class _Rows(list):
    """List of parsed records that also remembers each record's 1-based
    row number in the source file (the header is row 1)."""

    def __init__(self):
        super().__init__()
        self.nums = []


def _score(rows):
    """Return a score tuple for a parse; higher is better, None if unusable."""
    if len(rows) < 2:
        return None
    width = len(rows[0])
    if width < 2:
        return None
    sample = rows[: 200]
    consistent = sum(1 for r in sample if len(r) == width)
    ratio = consistent / len(sample)
    return (ratio, width)


def looks_non_tabular(text, ctype):
    head = text.lstrip()[:2048].lower()
    if "\x00" in text:
        return True
    if "html" in ctype.lower() or head.startswith("<!doctype") or head.startswith("<html") \
            or head.startswith("<?xml") or (head.startswith("<") and ">" in head):
        return True
    if head.startswith("{") or head.startswith("["):
        try:
            json.loads(text)
            return True
        except ValueError:
            pass
    return False


def parse_csv(text, ctype):
    if looks_non_tabular(text, ctype):
        raise ApiError(400, "source content is not tabular")
    best = None
    for delim in CANDIDATE_DELIMITERS:
        try:
            rows = _parse(text, delim)
        except csv.Error:
            continue
        score = _score(rows)
        if score is None or score[0] < 0.8:
            continue
        if best is None or score > best[0]:
            best = (score, delim, rows)
    if best is None:
        # Fall back to a single-column file: no delimiter in the header.
        single = False
        for cand in CANDIDATE_DELIMITERS:
            try:
                cand_rows = _parse(text, cand)
            except csv.Error:
                continue
            if len(cand_rows) >= 2 and len(cand_rows[0]) == 1:
                single = True
                break
        if not single:
            raise ApiError(400, "source content is not tabular (need a header row and at least one data row)")
        delim = "\x1f"
        rows = _parse(text, delim)
        if len(rows) < 2:
            raise ApiError(400, "source content is not tabular (need a header row and at least one data row)")
    else:
        _, delim, rows = best
    header = list(rows[0])
    width = len(header)
    data = []
    raw = []
    rownums = list(rows.nums[1:])
    for r in rows[1:]:
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width]
        raw.append(list(r))
        data.append([convert_value(v, delim) for v in r])
    return header, data, rownums, raw


INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(\d+\.\d+|\.\d+|\d+\.)([eE][+-]?\d+)?$|^[+-]?\d+[eE][+-]?\d+$")
COMMA_DEC_RE = re.compile(r"^[+-]?\d+,\d+$")


def convert_value(value, delim):
    s = value.strip()
    if INT_RE.match(s):
        return int(s)
    if DEC_RE.match(s):
        # reject decimals with leading zeros like 00.5 -> keep text
        intpart = s.lstrip("+-").split(".")[0].split("e")[0].split("E")[0]
        if len(intpart) > 1 and intpart.startswith("0"):
            return value
        f = float(s)
        if f != f or f in (float("inf"), float("-inf")):
            return value
        return f
    if delim != "," and COMMA_DEC_RE.match(s):
        intpart = s.lstrip("+-").split(",")[0]
        if len(intpart) > 1 and intpart.startswith("0"):
            return value
        return float(s.replace(",", "."))
    return value


# --------------------------------------------------------------------------
# handlers

def handle_convert(params):
    if "source" not in params or not params["source"] or not params["source"][0].strip():
        raise ApiError(400, "missing required parameter: source")
    source = params["source"][0]
    validate_url(source)
    charset = None
    if "charset" in params:
        charset = validate_charset(params["charset"][0].strip())
    data, ctype = fetch(source)
    text = decode(data, charset)
    columns, rows, rownums, raw = parse_csv(text, ctype)
    ds_id = dataset_id(source)
    with DATASETS_LOCK:
        DATASETS[ds_id] = {"source": source, "columns": columns, "rows": rows, "rownums": rownums,
                           "raw": raw}
    return 200, {"ok": True, "endpoint": "/datasets/%s" % ds_id}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
DIGITS_RE = re.compile(r"^[0-9]+$")


def _sort_key(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    if value is None:
        return (-1, 0, "")
    return (1, 0, str(value))


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def _num(s):
    try:
        f = float(s.strip())
    except (ValueError, AttributeError):
        return None
    if f != f:  # NaN never compares meaningfully
        return None
    return f


def parse_filters(params, columns):
    filters = []
    for key, values in params.items():
        if key.startswith("_") or "__" not in key:
            continue
        column, comp = key.rsplit("__", 1)
        if len(values) > 1:
            raise ApiError(400, "duplicate filter key: %s" % key)
        if comp not in COMPARATORS:
            raise ApiError(400, "invalid comparator: %s (expected exact, contains, less or greater)"
                           % comp)
        if column not in columns:
            raise ApiError(400, "unknown filter column: %s" % column)
        value = values[0]
        if comp in ("less", "greater"):
            num = _num(value)
            if num is None:
                raise ApiError(400, "filter value for %s must be numeric" % key)
            value = num
        filters.append((columns.index(column), comp, value))
    return filters


def _stored_num(conv, raw):
    if isinstance(conv, (int, float)) and not isinstance(conv, bool):
        return float(conv)
    return _num(raw)


def apply_filters(ds, filters, start):
    rows, rownums = ds["rows"], ds["rownums"]
    if not filters:
        return list(zip(rownums, rows))
    raws = ds.get("raw")
    deadline = start + QUERY_TIMEOUT
    out = []
    for n, (rowid, r) in enumerate(zip(rownums, rows)):
        if n % 1024 == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "query timed out")
        raw = raws[n] if raws is not None else None
        ok = True
        for ci, comp, value in filters:
            conv = r[ci] if ci < len(r) else ""
            if raw is not None and ci < len(raw):
                rv = raw[ci]
            else:
                rv = conv if isinstance(conv, str) else str(conv)
            if comp == "exact":
                ok = rv == value
            elif comp == "contains":
                ok = value in rv
            else:
                sv = _stored_num(conv, rv)
                if sv is None:
                    ok = False
                elif comp == "less":
                    ok = sv < value
                else:
                    ok = sv > value
            if not ok:
                break
        if ok:
            out.append((rowid, r))
    return out


def handle_dataset(ds_id, params=None):
    start = time.perf_counter()
    params = params or {}
    for name in CONTROL_PARAMS:
        if name in params and len(params[name]) > 1:
            raise ApiError(400, "parameter %s may only be given once" % name)
    p = {name: params[name][0] for name in CONTROL_PARAMS if name in params}

    size = ROW_LIMIT
    if "_size" in p:
        v = p["_size"]
        if not DIGITS_RE.match(v) or int(v) <= 0:
            raise ApiError(400, "_size must be a positive integer")
        size = int(v)
    offset = 0
    if "_offset" in p:
        v = p["_offset"]
        if not DIGITS_RE.match(v):
            raise ApiError(400, "_offset must be a non-negative integer")
        offset = int(v)
    shape = p.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects'")
    for name in ("_rowid", "_total"):
        if name in p and p[name] != "hide":
            raise ApiError(400, "%s only accepts the value 'hide'" % name)

    with DATASETS_LOCK:
        ds = DATASETS.get(ds_id)
    if ds is None:
        raise ApiError(404, "dataset not found")
    columns = list(ds["columns"])

    for name in ("_sort", "_sort_desc"):
        if name in p:
            v = p[name]
            if v == "":
                raise ApiError(400, "%s requires a column name" % name)
            if v not in columns:
                raise ApiError(400, "unknown sort column: %s" % v)
    sort_col, desc = None, False
    if "_sort_desc" in p:
        sort_col, desc = p["_sort_desc"], True
    elif "_sort" in p:
        sort_col = p["_sort"]

    filters = parse_filters(params, columns)
    indexed = apply_filters(ds, filters, start)
    if sort_col is not None:
        ci = columns.index(sort_col)
        # Python's sort is stable, also with reverse=True.
        indexed = sorted(indexed, key=lambda t: _sort_key(t[1][ci] if ci < len(t[1]) else None),
                         reverse=desc)
    total = len(indexed)
    page = indexed[offset:offset + size]

    if shape == "objects":
        show_rowid = p.get("_rowid") != "hide"
        out_rows = []
        for rowid, r in page:
            obj = {}
            if show_rowid:
                obj["rowid"] = rowid
            for i, c in enumerate(columns):
                if c not in obj:
                    obj[c] = r[i] if i < len(r) else ""
            out_rows.append(obj)
    else:
        out_rows = [list(r) for _, r in page]

    result = {"ok": True, "columns": columns, "rows": out_rows}
    if p.get("_total") != "hide":
        result["total"] = total
    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    result["query_ms"] = round(elapsed, 3)
    return 200, result


class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/")
        params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if path == "/convert":
            return handle_convert(params)
        m = re.match(r"^/datasets/([^/]+)$", path)
        if m:
            return handle_dataset(urllib.parse.unquote(m.group(1)), params)
        raise ApiError(404, "route not found")

    def do_GET(self):
        try:
            status, payload = self._route()
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "internal error: %s" % e}
        self._send(status, payload)

    do_HEAD = do_GET

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _not_allowed(self):
        self._send(405, {"ok": False, "error": "method not allowed"})

    do_POST = do_PUT = do_DELETE = do_PATCH = _not_allowed


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command")
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command != "start":
        parser.print_help()
        return 2
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True
    print("datagate listening on http://%s:%d" % (args.address, args.port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
