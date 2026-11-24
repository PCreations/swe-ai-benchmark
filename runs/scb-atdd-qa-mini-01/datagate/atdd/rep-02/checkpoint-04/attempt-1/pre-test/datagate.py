"""datagate: fetch remote CSV files and expose them as JSON datasets."""
import argparse
import codecs
import csv
import hashlib
import io
import json
import math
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
SNIFF_LINES = 50

_INT_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)$")
_DEC_RE = re.compile(r"^[+-]?([0-9]+\.[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?$")
_CHARSET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]*$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ----------------------------------------------------------------- storage

class Store:
    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    def put(self, dataset_id, columns, rows, raw_rows):
        with self._lock:
            self._data[dataset_id] = (columns, rows, raw_rows)

    def get(self, dataset_id):
        with self._lock:
            return self._data.get(dataset_id)


def dataset_id_for(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# ----------------------------------------------------------------- parsing

def validate_source(source):
    if source is None or source.strip() == "":
        raise ApiError(400, "missing required parameter 'source'")
    try:
        parts = urllib.parse.urlsplit(source)
        hostname = parts.hostname
        parts.port  # raises ValueError for bad ports
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parts.scheme.lower() not in ("http", "https") or not hostname:
        raise ApiError(400, "invalid source URL: must be an absolute http(s) URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


def validate_charset(charset):
    if not _CHARSET_RE.match(charset):
        raise ApiError(400, "malformed charset '%s'" % charset)
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "unsupported charset '%s'" % charset)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "unsupported charset '%s'" % charset)
    try:
        b"a".decode(info.name)
    except Exception:
        raise ApiError(400, "unsupported charset '%s'" % charset)
    return info.name


def decode_bytes(data, charset=None):
    if charset is not None:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, "content cannot be decoded as '%s'" % charset)
        if text.startswith("\ufeff"):
            text = text[1:]
        return text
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
                text = data.decode(enc)
            except UnicodeDecodeError:
                break
            return text.lstrip("\ufeff")
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")  # pragma: no cover - latin-1 never fails


def _records(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    out = []
    for rec in reader:
        if not rec or all(f.strip() == "" for f in rec):
            continue
        out.append(rec)
    return out


def sniff_delimiter(text):
    sample_lines = []
    for line in text.splitlines():
        if line.strip():
            sample_lines.append(line)
        if len(sample_lines) >= SNIFF_LINES:
            break
    sample = "\n".join(sample_lines)
    best = None
    best_score = None
    for index, delim in enumerate(CANDIDATE_DELIMITERS):
        try:
            recs = _records(sample, delim)
        except csv.Error:
            continue
        if not recs:
            continue
        width = len(recs[0])
        if width < 2:
            continue
        consistent = sum(1 for r in recs if len(r) == width)
        score = (consistent, width, -index)
        if best_score is None or score > best_score:
            best_score = score
            best = delim
    return best or ","


def infer_value(raw):
    value = raw.strip()
    if value == "":
        return None
    if _INT_RE.match(value):
        return int(value)
    if _DEC_RE.match(value):
        number = float(value)
        if math.isfinite(number):
            return number
    return raw


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "content is not tabular (binary data)")
    if text.strip() == "":
        raise ApiError(400, "content is not tabular (empty)")
    delimiter = sniff_delimiter(text)
    try:
        records = _records(text, delimiter)
    except csv.Error as exc:
        raise ApiError(400, "content is not tabular: %s" % exc)
    if len(records) < 2:
        raise ApiError(400, "content is not tabular: a header row and at least one data row are required")
    # Header cells are kept verbatim (no whitespace trimming).
    columns = list(records[0])
    width = len(columns)
    rows = []
    raw_rows = []
    for rec in records[1:]:
        raw = list(rec[:width])
        if len(raw) < width:
            raw.extend([""] * (width - len(raw)))
        rows.append([infer_value(v) for v in raw])
        raw_rows.append(raw)
    return columns, rows, raw_rows


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    host = (urllib.parse.urlsplit(source).hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.startswith("127."):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = urllib.request.build_opener()
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise ApiError(404, "remote source returned HTTP %d" % exc.code)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    except Exception as exc:
        raise ApiError(404, "source unreachable: %s" % exc)
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source too large")
    return data


# ----------------------------------------------------------------- controls

CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_UINT_RE = re.compile(r"\A[0-9]+\Z")


def _parse_uint(name, raw, minimum):
    if not _UINT_RE.match(raw) or int(raw) < minimum:
        kind = "a positive" if minimum > 0 else "a non-negative"
        raise ApiError(400, "'%s' must be %s integer" % (name, kind))
    return int(raw)


def parse_controls(pairs):
    seen = {}
    for key, value in pairs:
        if key in CONTROL_PARAMS:
            if key in seen:
                raise ApiError(400, "parameter '%s' may only be given once" % key)
            seen[key] = value
    controls = {"size": ROW_LIMIT, "offset": 0, "shape": "lists",
                "sort": (None, False), "hide_rowid": False, "hide_total": False}
    if "_size" in seen:
        controls["size"] = _parse_uint("_size", seen["_size"], 1)
    if "_offset" in seen:
        controls["offset"] = _parse_uint("_offset", seen["_offset"], 0)
    if "_shape" in seen:
        if seen["_shape"] not in ("lists", "objects"):
            raise ApiError(400, "'_shape' must be 'lists' or 'objects'")
        controls["shape"] = seen["_shape"]
    for key, flag in (("_rowid", "hide_rowid"), ("_total", "hide_total")):
        if key in seen:
            if seen[key] != "hide":
                raise ApiError(400, "'%s' only accepts the value 'hide'" % key)
            controls[flag] = True
    for key in ("_sort", "_sort_desc"):
        if key in seen and seen[key] == "":
            raise ApiError(400, "'%s' requires a column name" % key)
    if "_sort_desc" in seen:
        controls["sort"] = (seen["_sort_desc"], True)
    elif "_sort" in seen:
        controls["sort"] = (seen["_sort"], False)
    return controls


QUERY_TIMEOUT = 10.0
COMPARATORS = ("exact", "contains", "less", "greater")


def parse_filters(pairs):
    """Return a list of (column, comparator, target) from query pairs.

    Filters look like ``<column>__<comparator>=<value>``; names starting with
    ``_`` are control params and names without ``__`` are ignored.
    """
    filters = []
    seen = set()
    for key, value in pairs:
        if key.startswith("_") or "__" not in key:
            continue
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, "invalid comparator '%s' in filter '%s' "
                           "(expected exact, contains, less or greater)"
                           % (comparator, key))
        if key in seen:
            raise ApiError(400, "filter '%s' may only be given once" % key)
        seen.add(key)
        target = value
        if comparator in ("less", "greater"):
            target = _to_float(value)
            if target is None:
                raise ApiError(400, "filter '%s' requires a numeric value, got '%s'"
                               % (key, value))
        filters.append((column, comparator, target))
    return filters


def _to_float(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def apply_filters(columns, rows, raw_rows, filters, deadline):
    """Return [(rowid, row)] for rows matching every filter (ANDed)."""
    compiled = []
    for column, comparator, target in filters:
        if column not in columns:
            raise ApiError(400, "unknown filter column '%s'" % column)
        compiled.append((columns.index(column), comparator, target))
    out = []
    for n, (row, raw) in enumerate(zip(rows, raw_rows)):
        if n % 1000 == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "query timed out")
        for ci, comparator, target in compiled:
            if comparator == "exact":
                if raw[ci] != target:
                    break
            elif comparator == "contains":
                if target not in raw[ci]:
                    break
            else:
                number = _to_float(row[ci])
                if number is None:
                    break
                if comparator == "less" and not number < target:
                    break
                if comparator == "greater" and not number > target:
                    break
        else:
            out.append((n + 2, row))
    return out


def sort_key(value):
    """Total ordering over mixed cell values: numbers < text < null."""
    if value is None:
        return (2, 0, "")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    return (1, 0, str(value))


# ----------------------------------------------------------------- HTTP

class App:
    def __init__(self):
        self.store = Store()

    def convert(self, params):
        source = params.get("source")
        validate_source(source)
        charset = params.get("charset")
        if charset is not None:
            charset = validate_charset(charset)
        data = fetch(source)
        text = decode_bytes(data, charset)
        columns, rows, raw_rows = parse_csv(text)
        dataset_id = dataset_id_for(source)
        self.store.put(dataset_id, columns, rows, raw_rows)
        return 200, {"ok": True, "endpoint": "/datasets/%s" % dataset_id}

    def dataset(self, dataset_id, pairs=()):
        start = time.perf_counter()
        controls = parse_controls(pairs)
        filters = parse_filters(pairs)
        entry = self.store.get(dataset_id)
        if entry is None:
            raise ApiError(404, "dataset '%s' not found" % dataset_id)
        columns, rows, raw_rows = entry
        # rowid is the 1-based source-file row number; the header is row 1,
        # so the first data row is row 2.
        indexed = apply_filters(columns, rows, raw_rows, filters,
                                start + QUERY_TIMEOUT)
        sort_col, descending = controls["sort"]
        if sort_col is not None:
            if sort_col not in columns:
                raise ApiError(400, "unknown sort column '%s'" % sort_col)
            ci = columns.index(sort_col)
            indexed = sorted(indexed, key=lambda item: sort_key(item[1][ci]),
                             reverse=descending)
        total = len(indexed)
        offset, size = controls["offset"], controls["size"]
        page = indexed[offset:offset + size]
        if controls["shape"] == "objects":
            out_rows = []
            for rowid, row in page:
                obj = {}
                if not controls["hide_rowid"]:
                    obj["rowid"] = rowid
                for name, value in zip(columns, row):
                    obj[name] = value
                out_rows.append(obj)
        else:
            out_rows = [list(row) for _, row in page]
        payload = {
            "ok": True,
            "columns": list(columns),
            "rows": out_rows,
        }
        if not controls["hide_total"]:
            payload["total"] = total
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        payload["query_ms"] = round(elapsed, 3)
        return 200, payload

    def handle_get(self, raw_path):
        parts = urllib.parse.urlsplit(raw_path)
        path = parts.path
        if path == "/convert":
            pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            params = {}
            for key, value in pairs:
                params.setdefault(key, value)
            return self.convert(params)
        match = re.match(r"^/datasets/([^/]+)/?$", path)
        if match:
            pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            return self.dataset(urllib.parse.unquote(match.group(1)), pairs)
        raise ApiError(404, "route not found: %s" % path)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "datagate/1.0"

        def log_message(self, *args):
            pass

        def _cors(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.send_header("Access-Control-Max-Age", "86400")

        def _send(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            try:
                status, payload = app.handle_get(self.path)
            except ApiError as exc:
                status, payload = exc.status, {"ok": False, "error": exc.message}
            except Exception as exc:  # pragma: no cover
                status, payload = 500, {"ok": False, "error": "internal error: %s" % exc}
            self._send(status, payload)

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _not_allowed(self):
            self._send(405, {"ok": False, "error": "method not allowed"})

        do_POST = do_PUT = do_DELETE = do_PATCH = _not_allowed

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command == "start":
        server = ThreadingHTTPServer((args.address, args.port), make_handler(App()))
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
