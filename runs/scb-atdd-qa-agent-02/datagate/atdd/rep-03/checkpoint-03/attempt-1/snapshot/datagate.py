"""datagate: ingest remote CSV files and serve them as JSON datasets."""

import argparse
import codecs
import csv
import hashlib
import io
import ipaddress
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
FETCH_TIMEOUT = 20
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
FLOAT_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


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
        parts = urllib.parse.urlsplit(source)
        parts.port  # raises ValueError on malformed port
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ApiError(400, "invalid source URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")
    return parts


def validate_charset(charset):
    if not charset or not re.fullmatch(r"[A-Za-z0-9._:\-]+", charset):
        raise ApiError(400, "unsupported or malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, f"unsupported charset: {charset}")
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, f"unsupported charset: {charset}")
    return info.name


def _is_loopback(host):
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def fetch(source, parts):
    handlers = []
    if _is_loopback(parts.hostname or ""):
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise ApiError(404, f"remote server returned HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, f"source unreachable: {e}")
    except Exception as e:  # http.client errors etc.
        raise ApiError(404, f"source unreachable: {e}")


def decode(data, charset):
    if charset:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, f"content cannot be decoded as {charset}")
        if text.startswith("﻿"):
            text = text[1:]
        return text
    for bom, enc in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                     (codecs.BOM_UTF8, "utf-8-sig"),
                     (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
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
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _parse_numbered(text, delimiter):
    """Return (source_row_number, row) pairs, 1-based, skipping blank rows.

    Blank rows are dropped from the data but still count toward the
    source-file row numbering, so numbers always match the file.
    """
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    return [(num, row) for num, row in enumerate(reader, start=1)
            if row and any(cell.strip() for cell in row)]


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


def convert_value(value):
    v = value.strip()
    if INT_RE.match(v):
        return int(v)
    if FLOAT_RE.match(v) and not (re.match(r"^[+-]?0\d", v)):
        try:
            return float(v)
        except ValueError:
            return value
    return value


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "content is not tabular")
    delimiter = infer_delimiter(text)
    try:
        numbered = _parse_numbered(text, delimiter)
    except csv.Error as e:
        raise ApiError(400, f"content is not tabular: {e}")
    if len(numbered) < 2:
        raise ApiError(400, "content is not tabular: need a header row and at least one data row")
    # Headers are returned exactly as they appear in the source (never trimmed).
    columns = list(numbered[0][1])
    width = len(columns)
    out = []
    rowids = []
    raws = []
    for num, row in numbered[1:]:
        rowids.append(num)
        raw = list(row[:width])
        if len(raw) < width:
            raw.extend([None] * (width - len(raw)))
        raws.append(raw)
        values = [convert_value(c) for c in row[:width]]
        if len(values) < width:
            values.extend([None] * (width - len(values)))
        out.append(values)
    return columns, out, rowids, raws


# ---------------------------------------------------------------- storage

class Store:
    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    def put(self, ds_id, columns, rows, rowids, raws):
        with self._lock:
            self._data[ds_id] = (columns, rows, rowids, raws)

    def get(self, ds_id):
        with self._lock:
            return self._data.get(ds_id)


STORE = Store()


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def _error(self, status, message):
        self._send(status, {"ok": False, "error": message})

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            parts = urllib.parse.urlsplit(self.path)
            path = parts.path
            if path == "/convert":
                self._send(200, self.handle_convert(parts.query))
            elif path.startswith("/datasets/") and path.count("/") == 2 and len(path) > len("/datasets/"):
                self._send(200, self.handle_dataset(urllib.parse.unquote(path[len("/datasets/"):]),
                                                    parts.query))
            else:
                raise ApiError(404, "not found")
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self._error(500, f"internal error: {e}")

    do_HEAD = do_GET

    def _other(self):
        self._error(404, "not found")

    do_POST = do_PUT = do_DELETE = do_PATCH = _other

    def handle_convert(self, query):
        params = urllib.parse.parse_qs(query, keep_blank_values=True)
        source = params.get("source", [None])[0]
        if source is None or source.strip() == "":
            raise ApiError(400, "missing required parameter: source")
        url_parts = validate_url(source)
        charset = None
        if "charset" in params:
            charset = validate_charset(params["charset"][0].strip())
        data = fetch(source, url_parts)
        text = decode(data, charset)
        columns, rows, rowids, raws = parse_csv(text)
        ds_id = dataset_id(source)
        STORE.put(ds_id, columns, rows, rowids, raws)
        return {"ok": True, "endpoint": f"/datasets/{ds_id}"}

    def handle_dataset(self, ds_id, query=""):
        start = time.perf_counter()
        entry = STORE.get(ds_id)
        if entry is None:
            raise ApiError(404, f"unknown dataset: {ds_id}")
        columns, rows, rowids, raws = entry
        controls = parse_controls(query, columns)
        filters = parse_filters(query, columns)
        keep = apply_filters(filters, raws, time.monotonic() + QUERY_TIMEOUT)
        if keep is not None:
            rows = [rows[i] for i in keep]
            rowids = [rowids[i] for i in keep]
        body = query_rows(columns, rows, rowids, controls)
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        body["query_ms"] = round(elapsed, 3)
        return body


# ---------------------------------------------------------------- query controls

CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
DIGITS_RE = re.compile(r"[0-9]+")


def _parse_int(name, value, minimum):
    if not DIGITS_RE.fullmatch(value) or int(value) < minimum:
        kind = "a positive integer" if minimum > 0 else "a non-negative integer"
        raise ApiError(400, f"{name} must be {kind}")
    return int(value)


def parse_controls(query, columns):
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    seen = {}
    for key, value in pairs:
        if key in CONTROL_PARAMS:
            if key in seen:
                raise ApiError(400, f"parameter {key} may only be given once")
            seen[key] = value
    controls = {"size": ROW_LIMIT, "offset": 0, "shape": "lists", "sort": None,
                "desc": False, "rowid": True, "total": True}
    if "_size" in seen:
        controls["size"] = _parse_int("_size", seen["_size"], 1)
    if "_offset" in seen:
        controls["offset"] = _parse_int("_offset", seen["_offset"], 0)
    if "_shape" in seen:
        if seen["_shape"] not in ("lists", "objects"):
            raise ApiError(400, "_shape must be 'lists' or 'objects'")
        controls["shape"] = seen["_shape"]
    for key in ("_sort", "_sort_desc"):
        if key in seen:
            col = seen[key]
            if col == "":
                raise ApiError(400, f"{key} requires a column name")
            if col not in columns:
                raise ApiError(400, f"{key}: unknown column: {col}")
    if "_sort_desc" in seen:
        controls["sort"], controls["desc"] = seen["_sort_desc"], True
    elif "_sort" in seen:
        controls["sort"] = seen["_sort"]
    for key in ("_rowid", "_total"):
        if key in seen:
            if seen[key] != "hide":
                raise ApiError(400, f"{key} only accepts the value 'hide'")
            controls[key[1:]] = False
    return controls


# ---------------------------------------------------------------- filters

COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 10.0  # seconds


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_filters(query, columns):
    """Return a list of (column_index, comparator, value) from the query.

    Filter params look like <column>__<comparator>=<value>. Names starting
    with '_' are control params; names without '__' are ignored.
    """
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    seen = set()
    filters = []
    for key, value in pairs:
        if key.startswith("_") or "__" not in key:
            continue
        if key in seen:
            raise ApiError(400, f"filter {key} may only be given once")
        seen.add(key)
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, f"invalid comparator: {comparator!r} "
                                f"(expected one of {', '.join(COMPARATORS)})")
        if column not in columns:
            raise ApiError(400, f"unknown filter column: {column}")
        if comparator in ("less", "greater"):
            target = _to_float(value)
            if target is None or target != target:  # reject non-numbers and NaN
                raise ApiError(400, f"{key}: filter value must be numeric")
            value = target
        filters.append((columns.index(column), comparator, value))
    return filters


def _matches(cell, comparator, target):
    if comparator == "exact":
        return cell is not None and cell == target
    if comparator == "contains":
        return cell is not None and target in cell
    num = _to_float(cell)
    if num is None or num != num:
        return False
    return num < target if comparator == "less" else num > target


def apply_filters(filters, raws, deadline):
    """Return indexes of rows matching all filters, or None if no filters."""
    if not filters:
        return None
    keep = []
    for i, raw in enumerate(raws):
        if i % 256 == 0 and time.monotonic() > deadline:
            raise ApiError(400, "query timed out")
        if all(_matches(raw[idx], comp, target) for idx, comp, target in filters):
            keep.append(i)
    return keep


def _sort_key(value):
    # Numbers before text; empty cells (None) sort after everything.
    if value is None:
        return (2, 0)
    if isinstance(value, (int, float)):
        return (0, value)
    return (1, value)


def query_rows(columns, rows, rowids, controls):
    # rowid = 1-based source-file row number (header is row 1); it is fixed
    # at parse time so sorting and pagination never change it.
    indexed = list(zip(rowids, rows))  # (rowid, values)
    if controls["sort"] is not None:
        idx = columns.index(controls["sort"])
        # Python's sort is stable for reverse=True too: ties keep source order.
        indexed.sort(key=lambda item: _sort_key(item[1][idx]), reverse=controls["desc"])
    total = len(indexed)
    off, size = controls["offset"], controls["size"]
    page = indexed[off:off + size]
    if controls["shape"] == "objects":
        out = []
        for rowid, values in page:
            obj = {"rowid": rowid} if controls["rowid"] else {}
            for col, val in zip(columns, values):
                obj.setdefault(col, val)
            out.append(obj)
    else:
        out = [list(values) for _, values in page]
    body = {"ok": True, "columns": list(columns), "rows": out}
    if controls["total"]:
        body["total"] = total
    return body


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
