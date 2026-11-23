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
MAX_BYTES = 50 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]
SINGLE_COLUMN_DELIM = "\x1f"

DATASETS = {}
DATASETS_LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- helpers

def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(400, "Invalid URL")
    try:
        host = parsed.hostname
        parsed.port  # may raise ValueError for bad ports
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "Invalid URL")


def validate_charset(charset):
    if not charset or not re.fullmatch(r"[A-Za-z0-9._:\-]+", charset):
        raise ApiError(400, "Unsupported or malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "Unsupported or malformed charset: %s" % charset)
    # Reject non-text codecs (e.g. base64, rot13, zlib)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported or malformed charset: %s" % charset)
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "Source unreachable: %s" % getattr(e, "reason", e))
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, "Source unreachable: %s" % e)
    if len(data) > MAX_BYTES:
        raise ApiError(400, "Source file too large")
    return data, ctype


BOMS = [
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
]


def detect_decode(data):
    for bom, enc in BOMS:
        if data.startswith(bom):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                break
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        from charset_normalizer import from_bytes  # optional

        best = from_bytes(data).best()
        if best is not None:
            return str(best)
    except Exception:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def decode(data, charset):
    if charset:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError) as e:
            raise ApiError(400, "Cannot decode content with charset %s: %s" % (charset, e))
        if text.startswith("﻿"):
            text = text[1:]
        return text
    return detect_decode(data)


def looks_non_tabular(text, ctype):
    head = text.lstrip()[:512].lower()
    if head.startswith(("<!doctype", "<html", "<?xml", "<head", "<body")):
        return True
    if head.startswith(("{", "[")):
        if "json" in ctype.lower():
            return True
        try:
            json.loads(text)
            return True
        except ValueError:
            pass
    if re.search(r"<(html|head|body|div|script|table|svg)\b", head):
        return True
    if "\x00" in text:
        return True
    return False


def parse_rows(text, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim, quotechar='"', strict=False)
    rows = []
    for row in reader:
        if not row or all(c.strip() == "" for c in row):
            continue
        rows.append(row)
    return rows


def choose_delimiter(text):
    best = None
    for delim in CANDIDATE_DELIMITERS:
        try:
            rows = parse_rows(text, delim)
        except csv.Error:
            continue
        if len(rows) < 2:
            continue
        ncols = len(rows[0])
        if ncols < 2:
            continue
        sample = rows[:200]
        consistent = sum(1 for r in sample if len(r) == ncols)
        score = (consistent / len(sample), ncols)
        if best is None or score > best[0]:
            best = (score, delim, rows)
    if best is not None:
        (ratio, _), delim, rows = best
        if ratio >= 0.5:
            return delim, rows
    # Single-column fallback: each non-blank line is one cell.
    try:
        rows = parse_rows(text, SINGLE_COLUMN_DELIM)
    except csv.Error:
        return None
    if len(rows) < 2 or any(len(r) != 1 for r in rows):
        return None
    return ",", rows


INT_RE = re.compile(r"[+-]?\d+")
DEC_RE = re.compile(r"[+-]?(\d+\.\d*|\.\d+|\d+(\.\d*)?[eE][+-]?\d+|\d+\.\d*[eE][+-]?\d+)")
COMMA_DEC_RE = re.compile(r"[+-]?\d+,\d+")


def convert_value(raw, delim):
    v = raw.strip()
    if v == "":
        return None
    if INT_RE.fullmatch(v):
        digits = v.lstrip("+-")
        if len(digits) > 1 and digits.startswith("0"):
            return raw  # leading zeros: identifier-like, keep as text
        return int(v)
    if DEC_RE.fullmatch(v):
        digits = v.lstrip("+-")
        if len(digits) > 1 and digits[0] == "0" and digits[1].isdigit():
            return raw
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return raw
        return f
    if delim != "," and COMMA_DEC_RE.fullmatch(v):
        digits = v.lstrip("+-")
        if len(digits) > 1 and digits[0] == "0" and digits[1].isdigit():
            return raw
        return float(v.replace(",", "."))
    return raw


def build_dataset(text, ctype):
    if not text.strip() or looks_non_tabular(text, ctype):
        raise ApiError(400, "Content is not tabular")
    chosen = choose_delimiter(text)
    if chosen is None:
        raise ApiError(400, "Content is not tabular")
    delim, rows = chosen
    header = list(rows[0])
    if header and header[0].startswith("﻿"):
        header[0] = header[0][1:]
    ncols = len(header)
    data_rows = []
    raw_rows = []
    for row in rows[1:]:
        if len(row) < ncols:
            row = row + [""] * (ncols - len(row))
        elif len(row) > ncols:
            extra = row[ncols:]
            if any(c.strip() for c in extra):
                pass  # drop overflow cells deterministically
            row = row[:ncols]
        data_rows.append([convert_value(c, delim) for c in row])
        raw_rows.append(list(row))
    if not data_rows:
        raise ApiError(400, "Content is not tabular")
    return {"columns": header, "rows": data_rows, "raw": raw_rows}


# ---------------------------------------------------------------- handlers

def handle_convert(query):
    sources = query.get("source")
    source = sources[0] if sources else None
    if source is None or source.strip() == "":
        raise ApiError(400, "Missing required parameter: source")
    validate_url(source)
    charset = None
    if "charset" in query:
        charset = validate_charset(query["charset"][0].strip())
    data, ctype = fetch(source)
    text = decode(data, charset)
    ds = build_dataset(text, ctype)
    did = dataset_id(source)
    with DATASETS_LOCK:
        DATASETS[did] = ds
    return 200, {"ok": True, "endpoint": "/datasets/%s" % did}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
DIGITS_RE = re.compile(r"[0-9]+")


def _parse_int(value, name, minimum):
    v = value
    if not DIGITS_RE.fullmatch(v) or int(v) < minimum:
        kind = "a positive integer" if minimum > 0 else "a non-negative integer"
        raise ApiError(400, "%s must be %s" % (name, kind))
    return int(v)


def _sort_key(value):
    # SQLite-like ordering: NULL < numbers < text
    if value is None:
        return (0, 0)
    if isinstance(value, (int, float)):
        return (1, value)
    return (2, str(value))


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def _to_float(value):
    if value is None or isinstance(value, bool):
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


def _text_forms(value, raw):
    forms = []
    if value is None:
        forms.append("")
    else:
        forms.append(str(value))
    if raw is not None and raw not in forms:
        forms.append(raw)
    return forms


def parse_filters(query, columns):
    filters = []
    for key, values in query.items():
        if key.startswith("_") or "__" not in key:
            continue
        col, comp = key.rsplit("__", 1)
        if comp not in COMPARATORS:
            raise ApiError(400, "Invalid comparator '%s' in filter %s; expected one of: %s"
                           % (comp, key, ", ".join(COMPARATORS)))
        if col not in columns:
            raise ApiError(400, "Unknown filter column: %s" % col)
        if len(values) > 1:
            raise ApiError(400, "Duplicate filter key: %s" % key)
        value = values[0]
        if comp in ("less", "greater"):
            target = _to_float(value)
            if target is None:
                raise ApiError(400, "Filter %s requires a numeric value, got: %s" % (key, value))
            value = target
        filters.append((columns.index(col), comp, value))
    return filters


def _matches(row, raw, filters):
    for idx, comp, target in filters:
        value = row[idx]
        if comp == "exact" or comp == "contains":
            forms = _text_forms(value, raw[idx] if raw is not None else None)
            if comp == "exact":
                if target not in forms:
                    return False
            elif not any(target in f for f in forms):
                return False
        else:
            num = _to_float(value)
            if num is None:
                return False
            if comp == "less" and not num < target:
                return False
            if comp == "greater" and not num > target:
                return False
    return True


def handle_dataset(did, query):
    start = time.perf_counter()
    with DATASETS_LOCK:
        ds = DATASETS.get(did)
    if ds is None:
        raise ApiError(404, "Dataset not found")

    for name in CONTROL_PARAMS:
        if len(query.get(name, [])) > 1:
            raise ApiError(400, "Parameter %s may only be given once" % name)
    params = {name: query[name][0] for name in CONTROL_PARAMS if name in query}

    size = _parse_int(params["_size"], "_size", 1) if "_size" in params else ROW_LIMIT
    offset = _parse_int(params["_offset"], "_offset", 0) if "_offset" in params else 0

    shape = params.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects'")

    for name in ("_rowid", "_total"):
        if name in params and params[name] != "hide":
            raise ApiError(400, "%s only accepts the value 'hide'" % name)

    columns = list(ds["columns"])
    for name in ("_sort", "_sort_desc"):
        if name in params:
            col = params[name]
            if col == "":
                raise ApiError(400, "%s requires a column name" % name)
            if col not in columns:
                raise ApiError(400, "Unknown column for %s: %s" % (name, col))
    sort_col, descending = None, False
    if "_sort_desc" in params:
        sort_col, descending = params["_sort_desc"], True
    elif "_sort" in params:
        sort_col = params["_sort"]

    filters = parse_filters(query, columns)

    # rowid is the 1-based source-file row number; the header occupies row 1
    indexed = list(enumerate(ds["rows"], start=2))
    if filters:
        raws = ds.get("raw") or [None] * len(indexed)
        deadline = start + QUERY_TIMEOUT
        kept = []
        for n, (item, raw) in enumerate(zip(indexed, raws)):
            if n % 1024 == 0 and time.perf_counter() > deadline:
                raise ApiError(400, "Query timed out")
            if _matches(item[1], raw, filters):
                kept.append(item)
        indexed = kept
    if sort_col is not None:
        idx = columns.index(sort_col)
        # reverse=True keeps equal elements in original order (stable)
        indexed.sort(key=lambda item: _sort_key(item[1][idx]), reverse=descending)

    total = len(indexed)
    page = indexed[offset:offset + size]

    if shape == "objects":
        show_rowid = params.get("_rowid") != "hide"
        rows = []
        for rowid, row in page:
            obj = {"rowid": rowid} if show_rowid else {}
            for col, val in zip(columns, row):
                if col not in obj:
                    obj[col] = val
            rows.append(obj)
    else:
        rows = [list(row) for _, row in page]

    payload = {"ok": True, "columns": columns, "rows": rows}
    if params.get("_total") != "hide":
        payload["total"] = total
    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    payload["query_ms"] = round(elapsed, 3)
    return 200, payload


class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def _send(self, status, payload, head_only=False):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if path == "/convert":
            return handle_convert(query)
        m = re.fullmatch(r"/datasets/([^/]+)/?", path)
        if m:
            return handle_dataset(urllib.parse.unquote(m.group(1)), query)
        raise ApiError(404, "Not found")

    def do_GET(self, head_only=False):
        try:
            status, payload = self._route()
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "Internal error: %s" % e}
        self._send(status, payload, head_only)

    def do_HEAD(self):
        self.do_GET(head_only=True)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _not_allowed(self):
        self._send(405, {"ok": False, "error": "Method not allowed"})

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
