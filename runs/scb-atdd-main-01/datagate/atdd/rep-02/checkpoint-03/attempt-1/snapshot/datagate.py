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
DELIMITERS = [",", ";", "\t", "|"]

_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?$|^[+-]?\d+[eE][+-]?\d+$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ------------------------------------------------------------------ storage

_store = {}
_store_lock = threading.Lock()


def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:24]


# ------------------------------------------------------------------ parsing

def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ApiError(400, "invalid source URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


def validate_charset(charset):
    try:
        info = codecs.lookup(charset)
    except (LookupError, TypeError, ValueError):
        raise ApiError(400, f"unsupported charset: {charset}")
    # Reject non-text codecs (e.g. base64, zlib)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, f"unsupported charset: {charset}")
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, f"remote server returned HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, f"source unreachable: {getattr(e, 'reason', e)}")
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, f"source unreachable: {e}")
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source file too large")
    return data


def decode(data, charset):
    if charset:
        name = validate_charset(charset)
        if name in ("utf-8", "utf_8") and data.startswith(codecs.BOM_UTF8):
            name = "utf-8-sig"
        try:
            text = data.decode(name)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, f"content cannot be decoded with charset {charset}")
        return text.lstrip("﻿")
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


def detect_delimiter(text):
    lines = [ln for ln in text.splitlines() if ln.strip()][:50]
    if not lines:
        return ","
    best, best_score = ",", None
    for d in DELIMITERS:
        counts = []
        for ln in lines:
            try:
                row = next(csv.reader([ln], delimiter=d))
            except (csv.Error, StopIteration):
                row = [ln]
            counts.append(len(row))
        header = counts[0]
        if header < 2:
            continue
        consistent = sum(1 for c in counts if c == header)
        score = (consistent, header)
        if best_score is None or score > best_score:
            best, best_score = d, score
    return best


def convert_value(v):
    s = v.strip()
    if _INT_RE.match(s):
        try:
            return int(s)
        except ValueError:
            return v
    if _DEC_RE.match(s):
        try:
            f = float(s)
        except ValueError:
            return v
        if f != f or f in (float("inf"), float("-inf")):
            return v
        return f
    return v


def looks_non_tabular(text):
    head = text.lstrip()[:512].lower()
    if head.startswith("<!doctype") or head.startswith("<html") or head.startswith("<?xml"):
        return True
    if head.startswith("{") or head.startswith("["):
        try:
            json.loads(text)
            return True
        except ValueError:
            pass
    if "\x00" in text:
        return True
    return False


def parse_csv(text):
    if not text.strip() or looks_non_tabular(text):
        raise ApiError(400, "content is not tabular")
    delim = detect_delimiter(text)
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
        rows = [r for r in reader if any(cell.strip() for cell in r)]
    except csv.Error as e:
        raise ApiError(400, f"content is not tabular: {e}")
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular: need a header row and at least one data row")
    columns = [c.strip() for c in rows[0]]
    width = len(columns)
    data_rows = []
    raw_rows = []
    for r in rows[1:]:
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width]
        raw_rows.append(list(r))
        data_rows.append([convert_value(c) for c in r])
    return columns, data_rows, raw_rows


# ------------------------------------------------------------------ HTTP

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
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if path in ("/convert", "/convert/"):
                self._convert(params)
            elif path.startswith("/datasets/"):
                self._dataset(path[len("/datasets/"):].strip("/"), params)
            else:
                raise ApiError(404, "not found")
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, f"internal error: {e}")

    def do_HEAD(self):
        self.do_GET()

    def _other(self):
        self._error(405 if self.path.split("?")[0] in ("/convert",) else 404,
                    "method not allowed" if self.path.split("?")[0] == "/convert" else "not found")

    do_POST = do_PUT = do_DELETE = do_PATCH = _other

    def _convert(self, params):
        sources = params.get("source")
        if not sources or not sources[0].strip():
            raise ApiError(400, "missing required parameter: source")
        source = sources[0]
        charset = params.get("charset", [None])[0]
        if charset is not None:
            if not charset.strip():
                raise ApiError(400, "malformed charset")
            validate_charset(charset.strip())
            charset = charset.strip()
        validate_url(source)
        ds_id = dataset_id(source)
        with _store_lock:
            existing = _store.get(ds_id)
        if existing is None:
            data = fetch(source)
            text = decode(data, charset)
            columns, rows, raw = parse_csv(text)
            with _store_lock:
                _store.setdefault(ds_id, {"columns": columns, "rows": rows, "raw": raw})
        self._send(200, {"ok": True, "endpoint": f"/datasets/{ds_id}"})

    def _dataset(self, ds_id, params=None):
        start = time.perf_counter()
        params = params or {}
        with _store_lock:
            ds = _store.get(ds_id)
        if ds is None:
            raise ApiError(404, "dataset not found")
        ctl = parse_controls(params, ds["columns"])
        filters = parse_filters(params, ds["columns"])
        columns = list(ds["columns"])
        indexed = apply_filters(ds, filters, start + QUERY_TIMEOUT)
        if ctl["sort"] is not None:
            col, desc = ctl["sort"]
            idx = columns.index(col)
            # list.sort is stable, including with reverse=True
            indexed.sort(key=lambda item: sort_key(item[1][idx]), reverse=desc)
        total = len(indexed)
        page = indexed[ctl["offset"]:ctl["offset"] + ctl["size"]]
        if ctl["shape"] == "objects":
            rows = []
            for rowid, r in page:
                obj = {} if ctl["hide_rowid"] else {"rowid": rowid}
                for c, v in zip(columns, r):
                    obj.setdefault(c, v)
                rows.append(obj)
        else:
            rows = [list(r) for _, r in page]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        payload = {"ok": True, "columns": columns, "rows": rows}
        if not ctl["hide_total"]:
            payload["total"] = total
        payload["query_ms"] = round(elapsed, 3)
        self._send(200, payload)


_CONTROLS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_DIGITS_RE = re.compile(r"[0-9]+")


def sort_key(v):
    """Numbers sort before text; numbers numerically, text lexically."""
    if isinstance(v, (int, float)):
        return (0, v, "")
    return (1, 0, str(v))


def parse_controls(params, columns):
    single = {}
    for name in _CONTROLS:
        values = params.get(name)
        if values is None:
            continue
        if len(values) > 1:
            raise ApiError(400, f"parameter {name} must not be repeated")
        single[name] = values[0]

    size = ROW_LIMIT
    if "_size" in single:
        v = single["_size"]
        if not _DIGITS_RE.fullmatch(v) or int(v) <= 0:
            raise ApiError(400, "_size must be a positive integer")
        size = int(v)
    offset = 0
    if "_offset" in single:
        v = single["_offset"]
        if not _DIGITS_RE.fullmatch(v):
            raise ApiError(400, "_offset must be a non-negative integer")
        offset = int(v)
    shape = single.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects'")
    toggles = {}
    for name in ("_rowid", "_total"):
        if name in single and single[name] != "hide":
            raise ApiError(400, f"{name} only accepts the value 'hide'")
        toggles[name] = name in single
    sort = None
    for name, desc in (("_sort", False), ("_sort_desc", True)):
        if name in single:
            col = single[name]
            if not col:
                raise ApiError(400, f"{name} requires a column name")
            if col not in columns:
                raise ApiError(400, f"unknown sort column: {col}")
            sort = (col, desc)  # _sort_desc is processed last, so it wins
    return {"size": size, "offset": offset, "shape": shape, "sort": sort,
            "hide_rowid": toggles["_rowid"], "hide_total": toggles["_total"]}


QUERY_TIMEOUT = 20.0  # seconds
COMPARATORS = ("exact", "contains", "less", "greater")


def _to_float(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def parse_filters(params, columns):
    """Return a list of (column_index, comparator, value) filters."""
    filters = []
    for key, values in params.items():
        if key.startswith("_") or "__" not in key:
            continue
        if len(values) > 1:
            raise ApiError(400, f"duplicate filter: {key}")
        col, comp = key.rsplit("__", 1)
        if comp not in COMPARATORS:
            raise ApiError(400, f"invalid comparator '{comp}' in {key}; "
                                "expected one of exact, contains, less, greater")
        if col not in columns:
            raise ApiError(400, f"unknown filter column: {col}")
        value = values[0]
        if comp in ("less", "greater"):
            num = _to_float(value)
            if num is None:
                raise ApiError(400, f"{key} requires a numeric value")
            value = num
        filters.append((columns.index(col), comp, value))
    return filters


def _matches(raw_row, filters):
    for idx, comp, value in filters:
        cell = raw_row[idx]
        if comp == "exact":
            if cell != value:
                return False
        elif comp == "contains":
            if value not in cell:
                return False
        else:
            num = _to_float(cell)
            if num is None:
                return False
            if comp == "less" and not num < value:
                return False
            if comp == "greater" and not num > value:
                return False
    return True


def apply_filters(ds, filters, deadline):
    rows = ds["rows"]
    if not filters:
        return list(enumerate(rows, start=1))
    raw = ds["raw"]
    out = []
    for i, raw_row in enumerate(raw):
        if (i & 1023) == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "query timed out")
        if _matches(raw_row, filters):
            out.append((i + 1, rows[i]))
    return out


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def shutdown_request(self, request):
        """Let the client close first so TIME_WAIT lands on the client side,
        not on the server's listening port (keeps restarts on a fixed port clean)."""
        try:
            request.settimeout(2.0)
            while request.recv(4096):
                pass
        except OSError:
            pass
        self.close_request(request)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command == "start":
        server = Server((args.address, args.port), Handler)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
