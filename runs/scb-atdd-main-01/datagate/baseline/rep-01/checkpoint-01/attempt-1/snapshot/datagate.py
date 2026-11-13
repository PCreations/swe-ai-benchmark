#!/usr/bin/env python3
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
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

try:  # optional, improves encoding detection
    from charset_normalizer import from_bytes as _cn_from_bytes
except Exception:  # pragma: no cover
    _cn_from_bytes = None

ROW_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 200 * 1024 * 1024

DATASETS = {}
LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# Fetching / decoding
# --------------------------------------------------------------------------

def validate_url(source):
    try:
        parts = urlsplit(source)
    except Exception:
        raise ApiError(400, "Invalid URL")
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc or not parts.hostname:
        raise ApiError(400, "Invalid URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "Invalid URL")
    try:
        parts.port
    except ValueError:
        raise ApiError(400, "Invalid URL")


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote server returned HTTP %d" % e.code)
    except Exception as e:
        raise ApiError(404, "Source unreachable: %s" % (getattr(e, "reason", None) or e))
    return data, ctype


def resolve_charset(charset):
    if charset is None:
        return None
    name = charset.strip()
    if not name or not re.match(r"^[A-Za-z0-9._:\-]+$", name):
        raise ApiError(400, "Malformed charset")
    try:
        info = codecs.lookup(name)
    except LookupError:
        raise ApiError(400, "Unsupported charset: %s" % name)
    # Only text encodings are acceptable.
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported charset: %s" % name)
    return info.name


# Single-byte Latin-script encodings: ambiguous among each other, so prefer
# the most common one (cp1252, a superset of printable latin-1).
LATIN_FAMILY = {
    "cp1250", "cp1252", "cp1254", "cp1257", "cp1258", "latin-1", "iso8859-1",
    "iso8859-2", "iso8859-3", "iso8859-4", "iso8859-9", "iso8859-10",
    "iso8859-13", "iso8859-14", "iso8859-15", "iso8859-16", "mac-roman",
    "mac-latin2", "mac-turkish", "mac-iceland", "cp437", "cp850", "cp852",
    "cp858", "cp1125", "ascii",
}


def decode(data, charset):
    if charset:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, "Content cannot be decoded with charset %s" % charset)
        return text.lstrip("﻿")
    # BOM detection
    for bom, enc in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF32_LE, "utf-32"),
                     (codecs.BOM_UTF32_BE, "utf-32"), (codecs.BOM_UTF16_LE, "utf-16"),
                     (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(bom):
            try:
                return data.decode(enc).lstrip("﻿")
            except UnicodeDecodeError:
                break
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if _cn_from_bytes is not None:
        try:
            best = _cn_from_bytes(data).best()
            if best is not None and best.encoding:
                enc = codecs.lookup(best.encoding).name
                if enc not in LATIN_FAMILY:
                    return data.decode(enc).lstrip("﻿")
        except Exception:
            pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


# --------------------------------------------------------------------------
# CSV parsing
# --------------------------------------------------------------------------

CANDIDATE_DELIMS = [",", ";", "\t", "|"]


def sniff_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:50]
    sample = "\n".join(lines)
    best, best_score = ",", None
    for d in CANDIDATE_DELIMS:
        try:
            rows = list(csv.reader(io.StringIO(sample), delimiter=d))
        except csv.Error:
            continue
        rows = [r for r in rows if r]
        if not rows:
            continue
        counts = [len(r) for r in rows]
        header = counts[0]
        if header < 2:
            continue
        consistent = sum(1 for c in counts if c == header)
        # score: prefer consistency, then more columns
        score = (consistent / len(counts), header)
        if best_score is None or score > best_score:
            best, best_score = d, score
    return best


def looks_non_tabular(text, ctype):
    ct = ctype.split(";")[0].strip().lower()
    if ct in ("text/html", "application/xhtml+xml", "application/json",
              "application/xml", "text/xml") or ct.startswith("image/") \
            or ct.startswith("audio/") or ct.startswith("video/"):
        return True
    if "\x00" in text:
        return True
    stripped = text.lstrip()
    if stripped.startswith("<"):
        return True
    if stripped[:1] in ("{", "["):
        try:
            json.loads(stripped)
            return True
        except ValueError:
            pass
    # Many control characters => binary
    ctrl = sum(1 for ch in text[:4096] if ord(ch) < 32 and ch not in "\r\n\t")
    if ctrl > 0:
        return True
    return False


INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(\d+\.\d+|\.\d+|\d+\.)([eE][+-]?\d+)?$|^[+-]?\d+[eE][+-]?\d+$")


def convert_value(v):
    s = v.strip()
    if INT_RE.match(s):
        return int(s)
    if DEC_RE.match(s):
        try:
            f = float(s)
        except ValueError:
            return v
        if f != f or f in (float("inf"), float("-inf")):
            return v
        return f
    return v


def parse_csv(data, ctype, charset):
    if not data or not data.strip():
        raise ApiError(400, "Empty content is not tabular")
    text = decode(data, charset)
    if looks_non_tabular(text, ctype):
        raise ApiError(400, "Content is not tabular CSV data")
    delim = sniff_delimiter(text)
    try:
        rows = [r for r in csv.reader(io.StringIO(text, newline=""), delimiter=delim, strict=False)]
    except csv.Error as e:
        raise ApiError(400, "Malformed CSV: %s" % e)
    rows = [r for r in rows if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise ApiError(400, "CSV requires a header row and at least one data row")
    columns = [c.strip() for c in rows[0]]
    ncols = len(columns)
    body = rows[1:]
    if ncols >= 2:
        matching = sum(1 for r in body if len(r) == ncols)
        if matching == 0:
            raise ApiError(400, "Content is not tabular CSV data")
    out = []
    for r in body:
        if len(r) < ncols:
            r = r + [""] * (ncols - len(r))
        elif len(r) > ncols:
            r = r[:ncols]
        out.append([convert_value(v) for v in r])
    return columns, out


def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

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

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status, msg):
        self._send(status, {"ok": False, "error": msg})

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

    def do_HEAD(self):
        self.do_GET()

    def _other(self):
        self._error(405 if self._known_path() else 404,
                    "Method not allowed" if self._known_path() else "Not found")

    do_POST = do_PUT = do_DELETE = do_PATCH = _other

    def _known_path(self):
        path = urlsplit(self.path).path.rstrip("/") or "/"
        return path == "/convert" or path.startswith("/datasets/")

    def _route(self):
        parts = urlsplit(self.path)
        path = parts.path
        if len(path) > 1:
            path = path.rstrip("/")
        if path == "/convert":
            return self._convert(parse_qs(parts.query, keep_blank_values=True))
        m = re.match(r"^/datasets/([^/]+)$", path)
        if m:
            return self._dataset(m.group(1))
        raise ApiError(404, "Not found")

    def _convert(self, qs):
        source = qs.get("source", [None])[0]
        if source is None or not source.strip():
            raise ApiError(400, "Missing required parameter: source")
        validate_url(source)
        charset = qs.get("charset", [None])[0]
        if charset is not None:
            charset = resolve_charset(charset)
        data, ctype = fetch(source)
        if len(data) > MAX_BYTES:
            raise ApiError(400, "Source too large")
        columns, rows = parse_csv(data, ctype, charset)
        did = dataset_id(source)
        with LOCK:
            DATASETS[did] = {"columns": columns, "rows": rows}
        self._send(200, {"ok": True, "endpoint": "/datasets/%s" % did})

    def _dataset(self, did):
        start = time.perf_counter()
        with LOCK:
            ds = DATASETS.get(did)
        if ds is None:
            raise ApiError(404, "Unknown dataset: %s" % did)
        rows = ds["rows"][:ROW_LIMIT]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        self._send(200, {"ok": True, "columns": list(ds["columns"]),
                         "rows": rows, "query_ms": round(elapsed, 3)})


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="cmd")
    sp = sub.add_parser("start")
    sp.add_argument("--port", type=int, default=8001)
    sp.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.cmd != "start":
        parser.print_help()
        return 2
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True
    print("datagate listening on http://%s:%d" % (args.address, args.port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
