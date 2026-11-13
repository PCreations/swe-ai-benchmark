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
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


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

    def put(self, dataset_id, dataset):
        with self._lock:
            self._data[dataset_id] = dataset

    def get(self, dataset_id):
        with self._lock:
            return self._data.get(dataset_id)


STORE = Store()


def dataset_id_for(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- parsing

def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ApiError(400, "invalid source URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


def validate_charset(charset):
    if not charset or not charset.strip():
        raise ApiError(400, "malformed charset")
    try:
        info = codecs.lookup(charset.strip())
    except (LookupError, ValueError):
        raise ApiError(400, f"unsupported charset: {charset}")
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, f"unsupported charset: {charset}")
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with _opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise ApiError(404, f"remote source returned HTTP {e.code}")
    except Exception as e:  # URLError, socket errors, timeouts, etc.
        raise ApiError(404, f"source unreachable: {e}")


def decode(data, charset):
    if charset:
        try:
            return data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, f"content cannot be decoded as {charset}")
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8):].decode("utf-8", errors="replace")
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        try:
            return data.decode("utf-16")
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


def _parse_rows(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    for row in reader:
        if not row or all(cell.strip() == "" for cell in row):
            continue
        rows.append(row)
    return rows


def infer_delimiter(text):
    lines = [ln for ln in text.splitlines() if ln.strip()][:50]
    sample = "\n".join(lines)
    best = None
    best_score = None
    for index, delim in enumerate(CANDIDATE_DELIMITERS):
        try:
            rows = _parse_rows(sample, delim)
        except csv.Error:
            continue
        if not rows:
            continue
        width = len(rows[0])
        if width < 2:
            continue
        consistent = sum(1 for r in rows if len(r) == width)
        score = (consistent / len(rows), width, -index)
        if best_score is None or score > best_score:
            best_score = score
            best = delim
    return best or ","


def convert_value(cell):
    s = cell.strip()
    if _INT_RE.match(s):
        try:
            return int(s)
        except ValueError:
            return cell
    if _FLOAT_RE.match(s):
        try:
            return float(s)
        except ValueError:
            return cell
    return cell


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "content is not tabular")
    delimiter = infer_delimiter(text)
    try:
        rows = _parse_rows(text, delimiter)
    except csv.Error as e:
        raise ApiError(400, f"content is not tabular: {e}")
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular: need a header row and at least one data row")
    columns = [c.strip() for c in rows[0]]
    width = len(columns)
    data = []
    raw = []
    for row in rows[1:]:
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        raw.append(list(row))
        data.append([convert_value(c) for c in row])
    return {"columns": columns, "rows": data, "raw": raw}


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        req_headers = self.headers.get("Access-Control-Request-Headers")
        self.send_header("Access-Control-Allow-Headers", req_headers or "Content-Type")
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

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if path == "/convert":
                self._send_json(200, handle_convert(query))
            elif path.startswith("/datasets/") and path.count("/") == 2:
                self._send_json(200, handle_dataset(path[len("/datasets/"):], query))
            else:
                raise ApiError(404, "not found")
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - safety net
            self._error(500, f"internal error: {e}")

    do_HEAD = do_GET

    def _method_not_allowed(self):
        self._error(405, "method not allowed")

    do_POST = do_PUT = do_DELETE = do_PATCH = _method_not_allowed


def handle_convert(query):
    sources = query.get("source")
    if not sources or not sources[0].strip():
        raise ApiError(400, "missing 'source' parameter")
    source = sources[0]
    validate_url(source)
    charset = None
    if "charset" in query:
        charset = validate_charset(query["charset"][0])
    data = fetch(source)
    text = decode(data, charset)
    dataset = parse_csv(text)
    dataset_id = dataset_id_for(source)
    STORE.put(dataset_id, dataset)
    return {"ok": True, "endpoint": f"/datasets/{dataset_id}"}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_NONNEG_RE = re.compile(r"^[0-9]+$")


def _parse_controls(query, columns):
    controls = {}
    for name in CONTROL_PARAMS:
        values = query.get(name)
        if values is None:
            continue
        if len(values) > 1:
            raise ApiError(400, f"parameter '{name}' may only be given once")
        controls[name] = values[0]

    size = ROW_LIMIT
    if "_size" in controls:
        v = controls["_size"]
        if not _NONNEG_RE.match(v) or int(v) <= 0:
            raise ApiError(400, "'_size' must be a positive integer")
        size = int(v)

    offset = 0
    if "_offset" in controls:
        v = controls["_offset"]
        if not _NONNEG_RE.match(v):
            raise ApiError(400, "'_offset' must be a non-negative integer")
        offset = int(v)

    shape = controls.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "'_shape' must be 'lists' or 'objects'")

    for name in ("_sort", "_sort_desc"):
        if name in controls:
            v = controls[name]
            if not v:
                raise ApiError(400, f"'{name}' requires a column name")
            if v not in columns:
                raise ApiError(400, f"unknown column for '{name}': {v}")

    sort_col, descending = None, False
    if "_sort_desc" in controls:
        sort_col, descending = controls["_sort_desc"], True
    elif "_sort" in controls:
        sort_col = controls["_sort"]

    for name in ("_rowid", "_total"):
        if name in controls and controls[name] != "hide":
            raise ApiError(400, f"'{name}' only accepts the value 'hide'")

    return {
        "size": size,
        "offset": offset,
        "shape": shape,
        "sort_col": sort_col,
        "descending": descending,
        "hide_rowid": "_rowid" in controls,
        "hide_total": "_total" in controls,
    }


def _sort_key(value):
    # Numbers sort numerically and before strings; strings sort by code point.
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    return (1, 0, str(value))


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 30.0


def _parse_float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _parse_filters(query, columns):
    filters = []
    for key, values in query.items():
        if key.startswith("_") or "__" not in key:
            continue
        if len(values) > 1:
            raise ApiError(400, f"duplicate filter parameter: '{key}'")
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, f"invalid comparator '{comparator}' in '{key}'; "
                                "expected one of exact, contains, less, greater")
        if column not in columns:
            raise ApiError(400, f"unknown filter column: {column}")
        value = values[0]
        if comparator in ("less", "greater"):
            number = _parse_float(value)
            if number is None:
                raise ApiError(400, f"filter '{key}' requires a numeric value")
            value = number
        filters.append((columns.index(column), comparator, value))
    return filters


def _matches(raw_row, filters):
    for idx, comparator, target in filters:
        cell = raw_row[idx]
        if comparator == "exact":
            if cell != target:
                return False
        elif comparator == "contains":
            if target not in cell:
                return False
        else:
            number = _parse_float(cell)
            if number is None:
                return False
            if comparator == "less":
                if not number < target:
                    return False
            elif not number > target:
                return False
    return True


def _apply_filters(dataset, filters, start):
    rows = dataset["rows"]
    raw = dataset.get("raw")
    if raw is None:
        raw = [["" if v is None else str(v) for v in row] for row in rows]
    result = []
    for i, (row, raw_row) in enumerate(zip(rows, raw)):
        if i % 1024 == 0 and time.perf_counter() - start > QUERY_TIMEOUT:
            raise ApiError(400, "query timed out")
        if _matches(raw_row, filters):
            result.append((i + 1, row))
    return result


def handle_dataset(dataset_id, query=None):
    start = time.perf_counter()
    dataset = STORE.get(dataset_id)
    if dataset is None:
        raise ApiError(404, f"unknown dataset: {dataset_id}")
    columns = list(dataset["columns"])
    ctl = _parse_controls(query or {}, columns)
    filters = _parse_filters(query or {}, columns)

    if filters:
        indexed = _apply_filters(dataset, filters, start)
    else:
        indexed = list(enumerate(dataset["rows"], start=1))
    if ctl["sort_col"] is not None:
        idx = columns.index(ctl["sort_col"])
        # list.sort is stable, including with reverse=True.
        indexed.sort(key=lambda item: _sort_key(item[1][idx]), reverse=ctl["descending"])
    total = len(indexed)
    page = indexed[ctl["offset"]:ctl["offset"] + ctl["size"]]

    if ctl["shape"] == "objects":
        rows = []
        for rowid, row in page:
            obj = {} if ctl["hide_rowid"] else {"rowid": rowid}
            for col, val in zip(columns, row):
                obj[col] = val
            rows.append(obj)
    else:
        rows = [list(r) for _, r in page]

    result = {"ok": True, "columns": columns, "rows": rows}
    if not ctl["hide_total"]:
        result["total"] = total
    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    result["query_ms"] = round(elapsed, 3)
    return result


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
