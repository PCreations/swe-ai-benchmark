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
CHARSET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]*$")
INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(\d+\.\d+|\.\d+|\d+\.)([eE][+-]?\d+)?$|^[+-]?\d+[eE][+-]?\d+$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# Ingestion helpers
# --------------------------------------------------------------------------

def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def validate_url(source):
    try:
        parts = urllib.parse.urlsplit(source)
        hostname = parts.hostname
        parts.port  # raises ValueError on invalid port
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parts.scheme.lower() not in ("http", "https") or not hostname:
        raise ApiError(400, "invalid source URL")


def validate_charset(charset):
    if not CHARSET_RE.match(charset):
        raise ApiError(400, f"malformed charset: {charset!r}")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, f"unsupported charset: {charset!r}")
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, f"unsupported charset: {charset!r}")
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    host = (urllib.parse.urlsplit(source).hostname or "").lower()
    if host == "localhost" or host == "::1" or host.startswith("127."):
        # Never route loopback requests through an environment proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = urllib.request.build_opener()
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, f"remote server returned HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, f"source unreachable: {e}")
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source file too large")
    return data


def decode(data, charset):
    if charset:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, f"could not decode content as {charset}")
        return text.lstrip("\ufeff")
    if data.startswith(codecs.BOM_UTF8):
        try:
            return data[len(codecs.BOM_UTF8):].decode("utf-8")
        except UnicodeDecodeError:
            pass
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        try:
            return data.decode("utf-16").lstrip("\ufeff")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ApiError(400, "could not detect content encoding")


def _parse_numbered(text, delimiter):
    """Return (source_row_number, row) pairs, 1-based, skipping blank rows."""
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    return [(n, row) for n, row in enumerate(reader, start=1)
            if any(cell.strip() for cell in row)]


def _parse(text, delimiter):
    return [row for _, row in _parse_numbered(text, delimiter)]


def infer_delimiter(text):
    sample_lines = text.splitlines()[:50]
    sample = "\n".join(sample_lines)
    best, best_score = ",", None
    for delim in CANDIDATE_DELIMITERS:
        try:
            rows = _parse(sample, delim)
        except csv.Error:
            continue
        if not rows:
            continue
        width = len(rows[0])
        if width < 2:
            continue
        consistent = sum(1 for r in rows if len(r) == width)
        score = (consistent / len(rows), width)
        if best_score is None or score > best_score:
            best, best_score = delim, score
    return best


def convert_value(cell):
    s = cell.strip()
    if INT_RE.match(s):
        return int(s)
    if DEC_RE.match(s):
        try:
            v = float(s)
        except ValueError:
            return cell
        if v == v and v not in (float("inf"), float("-inf")):
            return v
    return cell


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "content is not tabular text")
    delimiter = infer_delimiter(text)
    try:
        rows = _parse_numbered(text, delimiter)
    except csv.Error as e:
        raise ApiError(400, f"malformed CSV: {e}")
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular: need a header row and at least one data row")
    # Header names are stored exactly as they appear in the source.
    columns = list(rows[0][1])
    width = len(columns)
    data = []
    rowids = []
    raw = []
    for rowid, row in rows[1:]:
        rowids.append(rowid)
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        raw.append(list(row))
        data.append([convert_value(c) for c in row])
    return columns, data, rowids, raw


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

class Store:
    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    def put(self, ds_id, columns, rows, rowids, raw):
        with self._lock:
            self._data[ds_id] = (columns, rows, rowids, raw)

    def get(self, ds_id):
        with self._lock:
            return self._data.get(ds_id)


STORE = Store()


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

DATASET_RE = re.compile(r"^/datasets/([^/]+)/?$")


class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status, message):
        self._send_json(status, {"ok": False, "error": message})

    def do_OPTIONS(self):  # noqa: N802
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        try:
            parts = urllib.parse.urlsplit(self.path)
            path = parts.path
            if path in ("/convert", "/convert/"):
                params = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
                self._send_json(200, self.handle_convert(params))
                return
            m = DATASET_RE.match(path)
            if m:
                params = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
                self._send_json(200, self.handle_dataset(
                    urllib.parse.unquote(m.group(1)), params))
                return
            raise ApiError(404, f"route not found: {path}")
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - safety net
            self._error(500, f"internal error: {e}")

    do_HEAD = do_GET

    def _method_not_allowed(self):
        self._error(405, f"method {self.command} not allowed")

    do_POST = do_PUT = do_DELETE = do_PATCH = _method_not_allowed

    def handle_convert(self, params):
        source = params.get("source", [""])[0].strip()
        if not source:
            raise ApiError(400, "missing required parameter: source")
        validate_url(source)
        charset = None
        if "charset" in params:
            raw = params["charset"][0].strip()
            if not raw:
                raise ApiError(400, "malformed charset: empty")
            charset = validate_charset(raw)
        data = fetch(source)
        text = decode(data, charset)
        columns, rows, rowids, raw = parse_csv(text)
        ds_id = dataset_id(source)
        STORE.put(ds_id, columns, rows, rowids, raw)
        return {"ok": True, "endpoint": f"/datasets/{ds_id}"}

    def handle_dataset(self, ds_id, params=None):
        started = time.perf_counter()
        entry = STORE.get(ds_id)
        if entry is None:
            raise ApiError(404, f"dataset not found: {ds_id}")
        columns, rows, rowids, raw = entry
        params = params or {}
        opts = parse_controls(params, columns)
        filters = parse_filters(params, columns)

        # rowid: 1-based source-file row number (the header is row 1).
        indexed = apply_filters(filters, rowids, rows, raw, started)
        if opts["sort_col"] is not None:
            idx = columns.index(opts["sort_col"])
            indexed.sort(key=lambda item: sort_key(item[1][idx]),
                         reverse=opts["sort_desc"])
        total = len(indexed)
        page = indexed[opts["offset"]:opts["offset"] + opts["size"]]

        if opts["shape"] == "objects":
            result_rows = []
            for rowid, row in page:
                obj = {}
                if not opts["hide_rowid"]:
                    obj["rowid"] = rowid
                for name, value in zip(columns, row):
                    obj[name] = value
                result_rows.append(obj)
        else:
            result_rows = [list(row) for _, row in page]

        elapsed = max(0.0, (time.perf_counter() - started) * 1000.0)
        result = {
            "ok": True,
            "columns": list(columns),
            "rows": result_rows,
        }
        if not opts["hide_total"]:
            result["total"] = total
        result["query_ms"] = round(elapsed, 3)
        return result


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
NON_NEG_INT_RE = re.compile(r"[0-9]+")


def _parse_int(name, raw, minimum):
    if not NON_NEG_INT_RE.fullmatch(raw) or int(raw) < minimum:
        kind = "positive" if minimum > 0 else "non-negative"
        raise ApiError(400, f"{name} must be a {kind} integer, got {raw!r}")
    return int(raw)


def parse_controls(params, columns):
    for name in CONTROL_PARAMS:
        if len(params.get(name, [])) > 1:
            raise ApiError(400, f"parameter {name} may only be given once")

    def single(name):
        values = params.get(name)
        return values[0] if values else None

    opts = {"size": ROW_LIMIT, "offset": 0, "shape": "lists", "sort_col": None,
            "sort_desc": False, "hide_rowid": False, "hide_total": False}

    raw = single("_size")
    if raw is not None:
        opts["size"] = _parse_int("_size", raw, 1)
    raw = single("_offset")
    if raw is not None:
        opts["offset"] = _parse_int("_offset", raw, 0)

    raw = single("_shape")
    if raw is not None:
        if raw not in ("lists", "objects"):
            raise ApiError(400, f"_shape must be 'lists' or 'objects', got {raw!r}")
        opts["shape"] = raw

    sort_asc, sort_desc = single("_sort"), single("_sort_desc")
    for name, value in (("_sort", sort_asc), ("_sort_desc", sort_desc)):
        if value is None:
            continue
        if value == "":
            raise ApiError(400, f"{name} requires a column name")
        if value not in columns:
            raise ApiError(400, f"{name}: unknown column {value!r}")
    if sort_desc is not None:
        opts["sort_col"], opts["sort_desc"] = sort_desc, True
    elif sort_asc is not None:
        opts["sort_col"] = sort_asc

    for name, key in (("_rowid", "hide_rowid"), ("_total", "hide_total")):
        raw = single(name)
        if raw is not None:
            if raw != "hide":
                raise ApiError(400, f"{name} only accepts 'hide', got {raw!r}")
            opts[key] = True
    return opts


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def _to_float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def parse_filters(params, columns):
    """Return a list of (column_index, comparator, value) filters.

    Filter params look like ``<column>__<comparator>=<value>``; params whose
    name starts with ``_`` are controls and params without ``__`` are ignored.
    """
    filters = []
    for key in sorted(params):
        if key.startswith("_") or "__" not in key:
            continue
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, f"invalid comparator {comparator!r} in {key!r}; "
                                f"expected one of {', '.join(COMPARATORS)}")
        if column not in columns:
            raise ApiError(400, f"unknown filter column {column!r}")
        values = params[key]
        if len(values) > 1:
            raise ApiError(400, f"duplicate filter parameter {key!r}")
        value = values[0]
        if comparator in ("less", "greater"):
            number = _to_float(value)
            if number is None:
                raise ApiError(400, f"{key} requires a numeric value, got {value!r}")
            value = number
        filters.append((columns.index(column), comparator, value))
    return filters


def _matches(cell, comparator, value):
    if comparator == "exact":
        return cell == value
    if comparator == "contains":
        return value in cell
    number = _to_float(cell)
    if number is None:
        return False
    if comparator == "less":
        return number < value
    return number > value


def apply_filters(filters, rowids, rows, raw, started):
    """Return (rowid, row) pairs matching every filter (AND)."""
    if not filters:
        return list(zip(rowids, rows))
    deadline = started + QUERY_TIMEOUT
    result = []
    for i, (rowid, row, cells) in enumerate(zip(rowids, rows, raw)):
        if i % 1024 == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "query timed out")
        if all(_matches(cells[idx], comp, val) for idx, comp, val in filters):
            result.append((rowid, row))
    return result


def sort_key(value):
    # Numbers sort before text; values of the same kind compare naturally.
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    return (1, 0, str(value))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)

    if args.command == "start":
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
