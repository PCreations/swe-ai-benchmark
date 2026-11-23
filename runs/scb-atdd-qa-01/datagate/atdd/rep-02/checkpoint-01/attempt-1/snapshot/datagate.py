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
FETCH_TIMEOUT = 15
MAX_BYTES = 50 * 1024 * 1024
CANDIDATE_DELIMITERS = (",", ";", "\t", "|")

_INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
_DEC_RE = re.compile(r"^[+-]?(\d+\.\d+|\.\d+|\d+\.)([eE][+-]?\d+)?$|^[+-]?\d+[eE][+-]?\d+$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- storage

class Store:
    def __init__(self):
        self._lock = threading.Lock()
        self._datasets = {}

    def put(self, ds_id, columns, rows):
        with self._lock:
            self._datasets[ds_id] = (columns, rows)

    def get(self, ds_id):
        with self._lock:
            return self._datasets.get(ds_id)


def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- fetching

def validate_source(source):
    if source is None:
        raise ApiError(400, "missing required parameter 'source'")
    source = source.strip()
    if not source:
        raise ApiError(400, "missing required parameter 'source'")
    try:
        parts = urllib.parse.urlsplit(source)
        port = parts.port  # may raise ValueError
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ApiError(400, "invalid source URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")
    del port
    return source


def validate_charset(charset):
    if charset is None:
        return None
    name = charset.strip()
    if not name or not re.fullmatch(r"[A-Za-z0-9._:\-]+", name):
        raise ApiError(400, f"malformed charset '{charset}'")
    try:
        info = codecs.lookup(name)
    except LookupError:
        raise ApiError(400, f"unsupported charset '{charset}'")
    # Only text encodings are acceptable.
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, f"unsupported charset '{charset}'")
    return info.name


def fetch(source):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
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


# ---------------------------------------------------------------- decoding

def decode(data, charset):
    if charset is not None:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, f"content cannot be decoded as '{charset}'")
        return text.lstrip("﻿")
    if data.startswith(codecs.BOM_UTF8):
        try:
            return data[len(codecs.BOM_UTF8):].decode("utf-8")
        except UnicodeDecodeError:
            raise ApiError(400, "content is not valid text")
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        try:
            return data.decode("utf-16").lstrip("﻿")
        except UnicodeDecodeError:
            raise ApiError(400, "content is not valid text")
    if b"\x00" in data:
        raise ApiError(400, "content is not tabular text")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def looks_binary(text):
    if "\x00" in text:
        return True
    if not text:
        return False
    bad = sum(1 for c in text if ord(c) < 32 and c not in "\r\n\t\f\v")
    return bad / len(text) > 0.01


# ---------------------------------------------------------------- parsing

def _read(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    for row in reader:
        if not row or all(not cell.strip() for cell in row):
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
            rows = _read(sample, delim)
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
            best, best_score = delim, score
    return best or ","


def convert_value(value):
    v = value.strip()
    if _INT_RE.match(v):
        return int(v)
    if _DEC_RE.match(v):
        try:
            f = float(v)
        except ValueError:
            return value
        if f != f or f in (float("inf"), float("-inf")):
            return value
        return f
    return value


def parse_csv(text):
    if looks_binary(text):
        raise ApiError(400, "content is not tabular text")
    text = text.lstrip("﻿")
    if not text.strip():
        raise ApiError(400, "content is empty")
    delimiter = infer_delimiter(text)
    try:
        rows = _read(text, delimiter)
    except csv.Error as e:
        raise ApiError(400, f"content is not valid CSV: {e}")
    if len(rows) < 2:
        raise ApiError(400, "content needs a header row and at least one data row")
    columns = [c.strip() for c in rows[0]]
    width = len(columns)
    data = []
    for row in rows[1:]:
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        data.append([convert_value(cell) for cell in row])
    return columns, data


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

    def _error(self, status, message):
        self._send(status, {"ok": False, "error": message})

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            self._route()
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, f"internal error: {e}")

    def _not_allowed(self):
        self._error(404, "route not found")

    do_POST = do_PUT = do_DELETE = do_PATCH = _not_allowed

    def _route(self):
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        params = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        if path == "/convert":
            self._convert(params)
            return
        m = re.fullmatch(r"/datasets/([^/]+)", path)
        if m:
            self._dataset(urllib.parse.unquote(m.group(1)))
            return
        raise ApiError(404, "route not found")

    def _convert(self, params):
        source = params.get("source", [None])[0]
        source = validate_source(source)
        charset = params.get("charset", [None])[0]
        charset = validate_charset(charset)
        data = fetch(source)
        text = decode(data, charset)
        columns, rows = parse_csv(text)
        ds_id = dataset_id(source)
        self.server.store.put(ds_id, columns, rows)
        self._send(200, {"ok": True, "endpoint": f"/datasets/{ds_id}"})

    def _dataset(self, ds_id):
        start = time.perf_counter()
        entry = self.server.store.get(ds_id)
        if entry is None:
            raise ApiError(404, f"dataset '{ds_id}' not found")
        columns, rows = entry
        result_rows = [list(r) for r in rows[:ROW_LIMIT]]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        self._send(200, {
            "ok": True,
            "columns": list(columns),
            "rows": result_rows,
            "query_ms": round(elapsed, 3),
        })


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr):
        super().__init__(addr, Handler)
        self.store = Store()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command == "start":
        server = Server((args.address, args.port))
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
