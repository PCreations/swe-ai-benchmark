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

    def put(self, dataset_id, columns, rows):
        with self._lock:
            self._data[dataset_id] = (columns, rows)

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
    for rec in records[1:]:
        values = [infer_value(v) for v in rec[:width]]
        if len(values) < width:
            values.extend([None] * (width - len(values)))
        rows.append(values)
    return columns, rows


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
        columns, rows = parse_csv(text)
        dataset_id = dataset_id_for(source)
        self.store.put(dataset_id, columns, rows)
        return 200, {"ok": True, "endpoint": "/datasets/%s" % dataset_id}

    def dataset(self, dataset_id):
        start = time.perf_counter()
        entry = self.store.get(dataset_id)
        if entry is None:
            raise ApiError(404, "dataset '%s' not found" % dataset_id)
        columns, rows = entry
        out_rows = [list(r) for r in rows[:ROW_LIMIT]]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        return 200, {
            "ok": True,
            "columns": list(columns),
            "rows": out_rows,
            "query_ms": round(elapsed, 3),
        }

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
            return self.dataset(urllib.parse.unquote(match.group(1)))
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
