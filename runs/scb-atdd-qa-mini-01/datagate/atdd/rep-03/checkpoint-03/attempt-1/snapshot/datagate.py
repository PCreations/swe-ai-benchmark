"""datagate: ingest remote CSV files and serve them as JSON datasets."""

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
FETCH_TIMEOUT = 20
MAX_BYTES = 50 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- storage

class Store:
    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    def put(self, ds_id, dataset):
        with self._lock:
            self._data[ds_id] = dataset

    def get(self, ds_id):
        with self._lock:
            return self._data.get(ds_id)


STORE = Store()


def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- ingestion

def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "Invalid URL: %s" % source)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ApiError(400, "Invalid URL: scheme must be http or https")
    try:
        host = parsed.hostname
        parsed.port  # validates port
    except ValueError:
        raise ApiError(400, "Invalid URL: bad port")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "Invalid URL: %s" % source)


def validate_charset(charset):
    if charset is None:
        return None
    name = charset.strip()
    if not name or not re.fullmatch(r"[A-Za-z0-9._:\-]+", name):
        raise ApiError(400, "Malformed charset: %r" % charset)
    try:
        info = codecs.lookup(name)
    except LookupError:
        raise ApiError(400, "Unsupported charset: %r" % charset)
    # Reject non-text codecs (e.g. base64, zlib)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported charset: %r" % charset)
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "Source unreachable: %s" % e)
    if len(data) > MAX_BYTES:
        raise ApiError(400, "Source too large")
    return data


_BOMS = [
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
]


def decode(data, charset):
    if charset is not None:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, "Cannot decode content with charset %s" % charset)
        if text.startswith("\ufeff"):
            text = text[1:]
        return text
    for bom, enc in _BOMS:
        if data.startswith(bom):
            try:
                return data.decode(enc).lstrip("\ufeff")
            except UnicodeDecodeError:
                break
    if b"\x00" in data:
        raise ApiError(400, "Content is not tabular text")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def detect_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:50]
    sample = "\n".join(lines)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(CANDIDATE_DELIMITERS))
        if dialect.delimiter in CANDIDATE_DELIMITERS:
            return dialect.delimiter
    except csv.Error:
        pass
    # Fallback: delimiter with most consistent non-zero count across lines.
    best, best_score = ",", -1
    for d in CANDIDATE_DELIMITERS:
        counts = [l.count(d) for l in lines]
        if not counts or counts[0] == 0:
            continue
        score = sum(1 for c in counts if c == counts[0]) * 1000 + counts[0]
        if score > best_score:
            best, best_score = d, score
    return best


def convert_value(raw):
    if raw is None:
        return None
    s = raw.strip()
    if _INT_RE.match(s):
        return int(s)
    if _DEC_RE.match(s):
        return float(s)
    return raw


def parse_csv(text):
    if not text.strip():
        raise ApiError(400, "Content is empty; not tabular")
    delim = detect_delimiter(text)
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
        # Keep each record's 1-based position in the source file (the header
        # is source row 1); blank records are skipped but still counted.
        records = [(n, r) for n, r in enumerate(reader, start=1)
                   if any(c.strip() for c in r)]
    except csv.Error as e:
        raise ApiError(400, "Content is not valid CSV: %s" % e)
    if len(records) < 2:
        raise ApiError(400, "Content is not tabular: need a header row and at least one data row")
    columns = list(records[0][1])
    width = len(columns)
    rows = []
    raws = []
    rowids = []
    for n, rec in records[1:]:
        rec = list(rec[:width]) + [None] * (width - len(rec))
        rows.append([convert_value(v) for v in rec])
        raws.append(rec)
        rowids.append(n)
    return columns, rows, rowids, raws


def ingest(source, charset):
    validate_url(source)
    enc = validate_charset(charset)
    data = fetch(source)
    text = decode(data, enc)
    columns, rows, rowids, raws = parse_csv(text)
    ds_id = dataset_id(source)
    STORE.put(ds_id, {"columns": columns, "rows": rows, "rowids": rowids,
                      "raws": raws})
    return ds_id


# ---------------------------------------------------------------- querying

CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_NONNEG_RE = re.compile(r"^[0-9]+$")


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 10.0  # seconds


def parse_controls(query_string):
    pairs = urllib.parse.parse_qsl(query_string, keep_blank_values=True)
    controls = {}
    for key, value in pairs:
        if key not in CONTROL_PARAMS:
            continue
        if key in controls:
            raise ApiError(400, "Parameter %s may only be given once" % key)
        controls[key] = value
    return controls


def parse_filters(query_string, columns):
    """Return a list of (column_index, comparator, value) filter triples."""
    pairs = urllib.parse.parse_qsl(query_string, keep_blank_values=True)
    seen = set()
    filters = []
    for key, value in pairs:
        if key.startswith("_") or "__" not in key:
            continue
        if key in seen:
            raise ApiError(400, "Filter %s may only be given once" % key)
        seen.add(key)
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, "Invalid comparator %r; expected one of %s"
                           % (comparator, "|".join(COMPARATORS)))
        if column not in columns:
            raise ApiError(400, "Unknown filter column: %r" % column)
        if comparator in ("less", "greater"):
            try:
                value = float(value)
            except ValueError:
                raise ApiError(400, "Filter %s requires a numeric value, got %r"
                               % (key, value))
        filters.append((columns.index(column), comparator, value))
    return filters


def _to_float(raw):
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _matches(raw, comparator, target):
    if raw is None:
        return False
    if comparator == "exact":
        return raw == target
    if comparator == "contains":
        return target in raw
    num = _to_float(raw)
    if num is None:
        return False
    return num < target if comparator == "less" else num > target


def apply_filters(ds, filters, deadline):
    indexed = list(zip(ds["rowids"], ds["rows"]))
    if not filters:
        return indexed
    raws = ds.get("raws")
    if raws is None:
        raws = [[None if v is None else str(v) for v in row] for row in ds["rows"]]
    out = []
    for n, (item, raw) in enumerate(zip(indexed, raws)):
        if n % 1024 == 0 and time.monotonic() > deadline:
            raise ApiError(400, "Query timed out")
        if all(_matches(raw[ci], comp, val) for ci, comp, val in filters):
            out.append(item)
    return out


def _parse_int(name, raw, minimum):
    if raw is None:
        return None
    if not _NONNEG_RE.match(raw) or int(raw) < minimum:
        kind = "a positive" if minimum > 0 else "a non-negative"
        raise ApiError(400, "%s must be %s integer, got %r" % (name, kind, raw))
    return int(raw)


def _sort_key(value):
    if value is None:
        return (0, 0)
    if isinstance(value, bool):
        return (1, int(value))
    if isinstance(value, (int, float)):
        return (1, value)
    return (2, str(value))


def query_dataset(ds, controls, filters=(), deadline=None):
    columns = ds["columns"]
    size = _parse_int("_size", controls.get("_size"), 1)
    size = ROW_LIMIT if size is None else size
    offset = _parse_int("_offset", controls.get("_offset"), 0) or 0

    shape = controls.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects', got %r" % shape)
    for toggle in ("_rowid", "_total"):
        if toggle in controls and controls[toggle] != "hide":
            raise ApiError(400, "%s only accepts the value 'hide'" % toggle)

    sort_col, descending = None, False
    for key, desc in (("_sort", False), ("_sort_desc", True)):
        if key in controls:
            col = controls[key]
            if col == "":
                raise ApiError(400, "%s requires a column name" % key)
            if col not in columns:
                raise ApiError(400, "Unknown column for %s: %r" % (key, col))
    if "_sort_desc" in controls:
        sort_col, descending = controls["_sort_desc"], True
    elif "_sort" in controls:
        sort_col = controls["_sort"]

    if deadline is None:
        deadline = time.monotonic() + QUERY_TIMEOUT
    indexed = apply_filters(ds, filters, deadline)
    if sort_col is not None:
        ci = columns.index(sort_col)
        indexed.sort(key=lambda item: _sort_key(item[1][ci]), reverse=descending)
    total = len(indexed)
    page = indexed[offset:offset + size]

    if shape == "objects":
        hide_rowid = "_rowid" in controls
        rows = []
        for rowid, row in page:
            obj = {} if hide_rowid else {"rowid": rowid}
            for col, val in zip(columns, row):
                obj[col] = val
            rows.append(obj)
    else:
        rows = [row for _, row in page]

    payload = {"ok": True, "columns": columns, "rows": rows}
    if "_total" not in controls:
        payload["total"] = total
    return payload


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status, message):
        self._json(status, {"ok": False, "error": message})

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            self._route()
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self._error(500, "Internal error: %s" % e)

    def _other(self):
        self._error(404 if not self._known_path() else 405, "Method not allowed")

    do_POST = do_PUT = do_DELETE = do_PATCH = _other

    def _known_path(self):
        path = urllib.parse.urlsplit(self.path).path
        return path == "/convert" or path.startswith("/datasets/")

    def _route(self):
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path
        query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        if path == "/convert":
            sources = query.get("source")
            if not sources or not sources[0].strip():
                raise ApiError(400, "Missing required parameter: source")
            charset = query.get("charset", [None])[0]
            ds_id = ingest(sources[0], charset)
            self._json(200, {"ok": True, "endpoint": "/datasets/%s" % ds_id})
            return
        m = re.fullmatch(r"/datasets/([^/]+)/?", path)
        if m:
            start = time.perf_counter()
            ds = STORE.get(urllib.parse.unquote(m.group(1)))
            if ds is None:
                raise ApiError(404, "Unknown dataset")
            controls = parse_controls(parts.query)
            filters = parse_filters(parts.query, ds["columns"])
            deadline = time.monotonic() + QUERY_TIMEOUT
            payload = query_dataset(ds, controls, filters, deadline)
            elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
            payload["query_ms"] = round(elapsed, 3)
            self._json(200, payload)
            return
        raise ApiError(404, "Not found: %s" % path)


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
