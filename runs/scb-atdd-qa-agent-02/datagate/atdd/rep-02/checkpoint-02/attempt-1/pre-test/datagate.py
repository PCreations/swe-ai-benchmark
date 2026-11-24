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

DEFAULT_LIMIT = 100
FETCH_TIMEOUT = 20
MAX_BYTES = 200 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------- parsing

def validate_url(source):
    if not source or not source.strip():
        raise ApiError(400, "missing 'source' parameter")
    if any(c.isspace() for c in source):
        raise ApiError(400, "invalid URL")
    try:
        parsed = urllib.parse.urlsplit(source)
        _ = parsed.port
    except ValueError:
        raise ApiError(400, "invalid URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ApiError(400, "invalid URL")


def validate_charset(charset):
    if charset is None:
        return None
    name = charset.strip()
    if not name or not re.match(r"^[A-Za-z0-9._:\-]+$", name):
        raise ApiError(400, f"malformed charset: {charset!r}")
    try:
        info = codecs.lookup(name)
    except LookupError:
        raise ApiError(400, f"unsupported charset: {charset!r}")
    # Only text encodings are acceptable (exclude e.g. base64/zlib codecs).
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, f"unsupported charset: {charset!r}")
    return info.name


def decode_bytes(data, charset):
    if charset is not None:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, f"content cannot be decoded as {charset}")
        return text.lstrip("\ufeff")
    if data.startswith(codecs.BOM_UTF8):
        try:
            return data[len(codecs.BOM_UTF8):].decode("utf-8")
        except UnicodeDecodeError:
            pass
    for bom, enc in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                     (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(bom):
            try:
                return data.decode(enc).lstrip("\ufeff")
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


def _parse(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    for row in reader:
        if not row or all(cell.strip() == "" for cell in row):
            continue
        rows.append(row)
    return rows


def infer_delimiter(text):
    sample_lines = text.splitlines()[:50]
    sample = "\n".join(sample_lines)
    best = None
    best_score = None
    for index, delim in enumerate(CANDIDATE_DELIMITERS):
        if delim not in sample:
            continue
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
        score = (consistent / len(rows), width, -index)
        if best_score is None or score > best_score:
            best, best_score = delim, score
    return best or ","


def convert_value(cell):
    s = cell.strip()
    if _INT_RE.match(s):
        return int(s)
    if _DEC_RE.match(s):
        value = float(s)
        if math.isfinite(value):
            return value
    return cell


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "content is not tabular (binary data)")
    if not text.strip():
        raise ApiError(400, "content is not tabular (empty)")
    delimiter = infer_delimiter(text)
    try:
        rows = _parse(text, delimiter)
    except csv.Error as exc:
        raise ApiError(400, f"content is not tabular: {exc}")
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular: a header row and at least one data row are required")
    # Header cells are stored verbatim (only a leading BOM is removed at decode).
    header = list(rows[0])
    if header and header[0].startswith("\ufeff"):
        header[0] = header[0][1:]
    width = len(header)
    data = []
    for row in rows[1:]:
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        data.append([convert_value(c) for c in row])
    return header, data


# --------------------------------------------------------------------- fetching

def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise ApiError(404, f"remote server returned HTTP {exc.code}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ApiError(404, f"source unreachable: {reason}")
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source too large")
    return data


# --------------------------------------------------------------------- storage

class Store:
    def __init__(self):
        self._lock = threading.Lock()
        self._datasets = {}

    @staticmethod
    def dataset_id(source):
        return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]

    def put(self, source, columns, rows):
        ds_id = self.dataset_id(source)
        with self._lock:
            self._datasets[ds_id] = {"source": source, "columns": columns, "rows": rows}
        return ds_id

    def get(self, ds_id):
        with self._lock:
            return self._datasets.get(ds_id)


STORE = Store()


# --------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def _send_json(self, status, payload, head_only=False):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _error(self, status, message, head_only=False):
        self._send_json(status, {"ok": False, "error": message}, head_only)

    def do_OPTIONS(self):  # noqa: N802
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        self._handle_get(head_only=False)

    def do_HEAD(self):  # noqa: N802
        self._handle_get(head_only=True)

    def _not_allowed(self):
        self._error(405, "method not allowed")

    do_POST = do_PUT = do_DELETE = do_PATCH = _not_allowed

    def _handle_get(self, head_only):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if len(path) > 1:
                path = path.rstrip("/")
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if path == "/convert":
                status, payload = self._convert(params)
            elif path.startswith("/datasets/") and path.count("/") == 2:
                status, payload = self._dataset(path[len("/datasets/"):])
            else:
                raise ApiError(404, "not found")
        except ApiError as exc:
            return self._error(exc.status, exc.message, head_only)
        except Exception as exc:  # pragma: no cover - defensive
            return self._error(500, f"internal error: {exc}", head_only)
        self._send_json(status, payload, head_only)

    def _convert(self, params):
        source = params.get("source", [None])[0]
        if source is None or source.strip() == "":
            raise ApiError(400, "missing 'source' parameter")
        validate_url(source)
        charset = params.get("charset", [None])[0]
        if charset is not None:
            charset = validate_charset(charset)
        data = fetch(source)
        text = decode_bytes(data, charset)
        columns, rows = parse_csv(text)
        ds_id = STORE.put(source, columns, rows)
        return 200, {"ok": True, "endpoint": f"/datasets/{ds_id}"}

    def _dataset(self, ds_id):
        start = time.perf_counter()
        ds = STORE.get(ds_id) if ds_id else None
        if ds is None:
            raise ApiError(404, f"unknown dataset: {ds_id}")
        rows = ds["rows"][:DEFAULT_LIMIT]
        payload = {"ok": True, "columns": list(ds["columns"]), "rows": [list(r) for r in rows]}
        elapsed = (time.perf_counter() - start) * 1000.0
        payload["query_ms"] = round(max(elapsed, 0.0), 3)
        return 200, payload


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
        print(f"datagate listening on http://{args.address}:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
