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
FETCH_TIMEOUT = 20
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------- decoding

_BOMS = [
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
]


def validate_charset(charset):
    if not charset or not re.match(r"^[A-Za-z0-9._:-]+$", charset):
        raise ApiError(400, "Malformed charset: %r" % charset)
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "Unsupported charset: %s" % charset)
    # Only text encodings are acceptable.
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported charset: %s" % charset)
    return info.name


def decode_bytes(data, charset=None):
    if charset is not None:
        name = validate_charset(charset)
        try:
            text = data.decode(name)
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "Content could not be decoded as %s" % charset)
        return text.lstrip("\ufeff")
    for bom, enc in _BOMS:
        if data.startswith(bom):
            try:
                return data[len(bom):].decode(enc)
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


# --------------------------------------------------------------- parsing

def _non_empty_rows(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    try:
        for row in reader:
            if not row or all(cell.strip() == "" for cell in row):
                continue
            rows.append(row)
    except csv.Error:
        return None
    return rows


def detect_delimiter(text):
    sample = "\n".join(text.splitlines()[:50])
    best = None
    best_score = None
    for index, delim in enumerate(CANDIDATE_DELIMITERS):
        rows = _non_empty_rows(sample, delim)
        if not rows:
            continue
        width = len(rows[0])
        if width < 2:
            continue
        consistent = sum(1 for r in rows if len(r) == width)
        score = (consistent / len(rows), width, -index)
        if best_score is None or score > best_score:
            best, best_score = delim, score
    return best


def convert_value(cell):
    s = cell.strip()
    if _INT_RE.match(s):
        digits = s.lstrip("+-")
        if len(digits) > 1 and digits.startswith("0"):
            return cell
        return int(s)
    if _DEC_RE.match(s):
        try:
            value = float(s)
        except ValueError:
            return cell
        if value != value or value in (float("inf"), float("-inf")):
            return cell
        return value
    return cell


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "Content is not tabular (binary data)")
    stripped = text.strip()
    if not stripped:
        raise ApiError(400, "Content is empty")
    delimiter = detect_delimiter(text)
    if delimiter is None:
        if stripped[:1] in ("<", "{", "["):
            raise ApiError(400, "Content is not tabular")
        delimiter = ","
    rows = _non_empty_rows(text, delimiter)
    if rows is None:
        raise ApiError(400, "Content is not valid CSV")
    if len(rows) < 2:
        raise ApiError(400, "CSV requires a header row and at least one data row")
    # Header cells are stored exactly as in the source (no trimming),
    # consistent with how data cells are preserved.
    header = list(rows[0])
    width = len(header)
    data = []
    raw = []
    for row in rows[1:]:
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        raw.append(list(row))
        data.append([convert_value(c) for c in row])
    return header, data, raw


# --------------------------------------------------------------- fetching

def validate_source(source):
    if source is None:
        raise ApiError(400, "Missing required parameter: source")
    try:
        parsed = urllib.parse.urlparse(source)
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ApiError(400, "Invalid URL: %s" % source)
    if any(ch.isspace() for ch in source):
        raise ApiError(400, "Invalid URL: %s" % source)
    return source


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "Source unreachable: %s" % e)


def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------- store

class Store:
    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    def put(self, ident, columns, rows, raw):
        with self._lock:
            self._data[ident] = (columns, rows, raw)

    def get(self, ident):
        with self._lock:
            return self._data.get(ident)


STORE = Store()


def handle_convert(params):
    source = params.get("source")
    validate_source(source)
    charset = params.get("charset")
    if charset is not None:
        validate_charset(charset)
    raw = fetch(source)
    text = decode_bytes(raw, charset)
    columns, rows, raw = parse_csv(text)
    ident = dataset_id(source)
    STORE.put(ident, columns, rows, raw)
    return 200, {"ok": True, "endpoint": "/datasets/%s" % ident}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc",
                  "_rowid", "_total")
_UINT_RE = re.compile(r"^[0-9]+$")


def _parse_controls(pairs):
    controls = {}
    for key, value in pairs:
        if key in CONTROL_PARAMS:
            if key in controls:
                raise ApiError(400, "Parameter %s may only be given once" % key)
            controls[key] = value
    return controls


QUERY_TIMEOUT = 10.0
COMPARATORS = ("exact", "contains", "less", "greater")


def _to_float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _parse_filters(pairs):
    """Return [(column, comparator, value)] for filter params, validated."""
    seen = set()
    filters = []
    for key, value in pairs:
        if key.startswith("_") or "__" not in key:
            continue
        if key in seen:
            raise ApiError(400, "Duplicate filter: %s" % key)
        seen.add(key)
        column, _, comparator = key.rpartition("__")
        if comparator not in COMPARATORS:
            raise ApiError(400, "Invalid comparator %r in %s (expected one of %s)"
                           % (comparator, key, "|".join(COMPARATORS)))
        if comparator in ("less", "greater"):
            number = _to_float(value)
            if number is None:
                raise ApiError(400, "Filter %s requires a numeric value, got %r"
                               % (key, value))
            value = number
        filters.append((column, comparator, value))
    return filters


def _make_predicate(index, comparator, value):
    if comparator == "exact":
        return lambda row: row[index] == value
    if comparator == "contains":
        return lambda row: value in row[index]

    def numeric(row):
        stored = _to_float(row[index])
        if stored is None or stored != stored:
            return False
        return stored < value if comparator == "less" else stored > value
    return numeric


def _resolve_filters(filters, columns):
    predicates = []
    for column, comparator, value in filters:
        if column not in columns:
            raise ApiError(400, "Unknown filter column: %s" % column)
        predicates.append(_make_predicate(columns.index(column), comparator, value))
    return predicates


def _parse_int(name, value, minimum):
    if not _UINT_RE.match(value):
        raise ApiError(400, "Invalid %s: %r" % (name, value))
    number = int(value)
    if number < minimum:
        raise ApiError(400, "Invalid %s: %r" % (name, value))
    return number


def _sort_key(index):
    def key(item):
        value = item[1][index]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return (0, value, "")
        return (1, 0, str(value))
    return key


def handle_dataset(ident, pairs=()):
    start = time.perf_counter()
    controls = _parse_controls(pairs)
    filters = _parse_filters(pairs)
    size = ROW_LIMIT
    if "_size" in controls:
        size = _parse_int("_size", controls["_size"], 1)
    offset = 0
    if "_offset" in controls:
        offset = _parse_int("_offset", controls["_offset"], 0)
    shape = controls.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "Invalid _shape: %r (expected lists or objects)" % shape)
    for toggle in ("_rowid", "_total"):
        if toggle in controls and controls[toggle] != "hide":
            raise ApiError(400, "Invalid %s: %r (only 'hide' is allowed)"
                           % (toggle, controls[toggle]))
    for name in ("_sort", "_sort_desc"):
        if name in controls and controls[name] == "":
            raise ApiError(400, "Empty value for %s" % name)

    entry = STORE.get(ident)
    if entry is None:
        raise ApiError(404, "Unknown dataset: %s" % ident)
    columns, rows, raw = entry
    predicates = _resolve_filters(filters, columns)

    sort_col, descending = None, False
    if "_sort_desc" in controls:
        sort_col, descending = controls["_sort_desc"], True
    elif "_sort" in controls:
        sort_col = controls["_sort"]
    if sort_col is not None and sort_col not in columns:
        raise ApiError(400, "Unknown sort column: %s" % sort_col)

    # rowid is the 1-based source-file row number; the header is row 1,
    # so the first data row is row 2.
    indexed = []
    deadline = start + QUERY_TIMEOUT
    for position, (row, raw_row) in enumerate(zip(rows, raw)):
        if predicates and position % 1024 == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "Query timed out")
        if all(pred(raw_row) for pred in predicates):
            indexed.append((position + 2, row))
    if sort_col is not None:
        idx = columns.index(sort_col)
        # sorted() is stable for both directions when reverse=True is used.
        indexed = sorted(indexed, key=_sort_key(idx), reverse=descending)
    total = len(indexed)
    page = indexed[offset:offset + size]

    show_rowid = controls.get("_rowid") != "hide"
    if shape == "objects":
        result_rows = []
        for rowid, row in page:
            obj = {}
            if show_rowid:
                obj["rowid"] = rowid
            obj.update(zip(columns, row))
            result_rows.append(obj)
    else:
        result_rows = [list(row) for _, row in page]

    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    payload = {
        "ok": True,
        "columns": list(columns),
        "rows": result_rows,
    }
    if controls.get("_total") != "hide":
        payload["total"] = total
    payload["query_ms"] = round(elapsed, 3)
    return 200, payload


# --------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            params = dict(pairs)
            if path in ("/convert", "/convert/"):
                status, payload = handle_convert(params)
            elif path.startswith("/datasets/") and path.count("/") == 2 and len(path) > len("/datasets/"):
                status, payload = handle_dataset(path[len("/datasets/"):], pairs)
            else:
                raise ApiError(404, "Not found: %s" % path)
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover - safety net
            status, payload = 500, {"ok": False, "error": "Internal error: %s" % e}
        self._send(status, payload)

    def _not_allowed(self):
        self._send(405, {"ok": False, "error": "Method not allowed"})

    do_POST = do_PUT = do_DELETE = do_PATCH = _not_allowed

    def do_HEAD(self):
        self.do_GET()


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
