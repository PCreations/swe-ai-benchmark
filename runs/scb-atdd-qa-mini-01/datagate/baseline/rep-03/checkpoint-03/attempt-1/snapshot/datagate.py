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
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROW_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 50 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

DATASETS = {}
DATASETS_LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def dataset_id_for(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(400, "Invalid URL")
    try:
        host = parsed.hostname
        parsed.port  # raises ValueError on bad port
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "Invalid URL")


def validate_charset(charset):
    if not charset or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]*$", charset):
        raise ApiError(400, "Unsupported or malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "Unsupported or malformed charset")
    # Reject non-text codecs (e.g. base64, rot13, zlib).
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported or malformed charset")
    return info.name


def fetch(source):
    req = urllib.request.Request(
        source, headers={"User-Agent": "datagate/1.0", "Accept": "*/*"}
    )
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "Source unreachable: %s" % (getattr(e, "reason", e),))
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, "Source unreachable: %s" % e)
    if len(data) > MAX_BYTES:
        raise ApiError(400, "Source file too large")
    return data, ctype


def detect_and_decode(data):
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
                return data.decode(enc)
            except UnicodeDecodeError:
                break
    # BOM-less UTF-16 heuristic: many NUL bytes at alternating positions.
    if len(data) >= 4 and b"\x00" in data:
        even_nul = data[0::2].count(0)
        odd_nul = data[1::2].count(0)
        half = len(data) / 2
        for enc, cnt in (("utf-16-le", odd_nul), ("utf-16-be", even_nul)):
            if cnt > half * 0.4:
                try:
                    return data.decode(enc)
                except UnicodeDecodeError:
                    pass
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        import charset_normalizer  # optional

        best = charset_normalizer.from_bytes(data).best()
        if best is not None:
            return str(best)
    except Exception:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def decode(data, charset):
    if charset:
        enc = validate_charset(charset)
        try:
            text = data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, "Content could not be decoded with charset %s" % charset)
        if text.startswith("\ufeff"):
            text = text[1:]
        return text
    text = detect_and_decode(data)
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def looks_non_tabular(text):
    stripped = text.lstrip()
    if not stripped:
        return True
    if "\x00" in text:
        return True
    low = stripped[:200].lower()
    if low.startswith("<!doctype") or low.startswith("<html") or low.startswith("<?xml"):
        return True
    if re.match(r"^<[a-z!?]", low) and re.search(r"</?[a-z]+[^>]*>", low):
        return True
    if stripped[0] in "{[":
        try:
            json.loads(stripped)
            return True
        except ValueError:
            pass
    # Excess of control characters -> binary.
    ctrl = sum(1 for c in text[:4096] if ord(c) < 32 and c not in "\r\n\t")
    if ctrl > 0:
        return True
    return False


def parse_with(text, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim, quotechar='"')
    rows = []
    try:
        for row in reader:
            if not row or all(cell.strip() == "" for cell in row):
                continue
            rows.append(row)
    except csv.Error:
        return None
    return rows


def infer_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:50]
    best = None
    best_score = None
    for d in CANDIDATE_DELIMITERS:
        sample = "\n".join(lines)
        rows = parse_with(sample, d)
        if not rows:
            continue
        counts = [len(r) for r in rows]
        header = counts[0]
        if header < 2:
            continue
        consistent = sum(1 for c in counts if c == header)
        score = (consistent / len(counts), header, -CANDIDATE_DELIMITERS.index(d))
        if best_score is None or score > best_score:
            best, best_score = d, score
    return best


INT_RE = re.compile(r"^[+-]?\d+$")
DEC_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")


def convert_value(value):
    s = value.strip()
    if not s:
        return value
    if INT_RE.match(s):
        try:
            return int(s)
        except ValueError:
            return value
    if DEC_RE.match(s):
        try:
            f = float(s)
        except ValueError:
            return value
        if f != f or f in (float("inf"), float("-inf")):
            return value
        return f
    return value


def parse_csv(text):
    if looks_non_tabular(text):
        raise ApiError(400, "Content is not tabular")
    delim = infer_delimiter(text)
    if delim is None:
        # No multi-column delimiter found: treat as a single-column CSV.
        delim = ","
    rows = parse_with(text, delim)
    if not rows or len(rows) < 2:
        raise ApiError(400, "CSV must contain a header row and at least one data row")
    columns = list(rows[0])
    ncols = len(columns)
    data_rows = []
    raw_rows = []
    for row in rows[1:]:
        if len(row) < ncols:
            row = row + [""] * (ncols - len(row))
        elif len(row) > ncols:
            row = row[:ncols]
        raw_rows.append(list(row))
        data_rows.append([convert_value(v) for v in row])
    return columns, data_rows, raw_rows


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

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

    def _error(self, status, message):
        self._send(status, {"ok": False, "error": message})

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
            self._error(500, "Internal server error: %s" % e)

    def do_HEAD(self):
        self.do_GET()

    def _not_allowed(self):
        self._error(405, "Method not allowed")

    do_POST = do_PUT = do_DELETE = do_PATCH = _not_allowed

    def _route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")
        if path == "/convert":
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            return self._convert(params)
        m = re.match(r"^/datasets/([^/]+)$", path)
        if m:
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            return self._dataset(urllib.parse.unquote(m.group(1)), params)
        raise ApiError(404, "Not found")

    def _convert(self, params):
        source = (params.get("source") or [None])[0]
        if source is None or source.strip() == "":
            raise ApiError(400, "Missing required parameter: source")
        source_key = source
        source = source.strip()
        validate_url(source)
        charset = (params.get("charset") or [None])[0]
        if charset is not None:
            charset = charset.strip()
            validate_charset(charset)
        data, _ctype = fetch(source)
        text = decode(data, charset)
        columns, rows, raw_rows = parse_csv(text)
        ds_id = dataset_id_for(source_key)
        with DATASETS_LOCK:
            DATASETS[ds_id] = {"columns": columns, "rows": rows, "raw": raw_rows,
                               "source": source_key}
        self._send(200, {"ok": True, "endpoint": "/datasets/%s" % ds_id})

    def _dataset(self, ds_id, params=None):
        start = time.perf_counter()
        params = params or {}
        for name in CONTROL_PARAMS:
            if len(params.get(name, [])) > 1:
                raise ApiError(400, "Parameter %s may only be given once" % name)

        def get(name):
            vals = params.get(name)
            return vals[0] if vals else None

        size = get("_size")
        if size is None:
            size = ROW_LIMIT
        else:
            if not re.match(r"^[0-9]+$", size) or int(size) <= 0:
                raise ApiError(400, "_size must be a positive integer")
            size = int(size)
        offset = get("_offset")
        if offset is None:
            offset = 0
        else:
            if not re.match(r"^[0-9]+$", offset):
                raise ApiError(400, "_offset must be a non-negative integer")
            offset = int(offset)
        shape = get("_shape")
        if shape is None:
            shape = "lists"
        elif shape not in ("lists", "objects"):
            raise ApiError(400, "_shape must be 'lists' or 'objects'")
        for name in ("_rowid", "_total"):
            v = get(name)
            if v is not None and v != "hide":
                raise ApiError(400, "%s only accepts the value 'hide'" % name)
        hide_rowid = get("_rowid") == "hide"
        hide_total = get("_total") == "hide"

        with DATASETS_LOCK:
            ds = DATASETS.get(ds_id)
        if ds is None:
            raise ApiError(404, "Dataset not found")
        columns = list(ds["columns"])

        sort_col = get("_sort")
        sort_desc = get("_sort_desc")
        for name, v in (("_sort", sort_col), ("_sort_desc", sort_desc)):
            if v is not None and (v == "" or v not in columns):
                raise ApiError(400, "%s: unknown column %r" % (name, v))

        filters = parse_filters(params, columns)

        # rowid is the 1-based row number in the source file; the header is
        # row 1, so the first data row is row 2.
        indexed = list(enumerate(ds["rows"], start=2))
        if filters:
            indexed = apply_filters(indexed, ds.get("raw"), filters, start)
        if sort_desc is not None:
            ci = columns.index(sort_desc)
            indexed.sort(key=lambda t: sort_key(t[1][ci]), reverse=True)
        elif sort_col is not None:
            ci = columns.index(sort_col)
            indexed.sort(key=lambda t: sort_key(t[1][ci]))

        total = len(indexed)
        page = indexed[offset:offset + size]
        if shape == "objects":
            rows = []
            for rid, r in page:
                obj = {}
                if not hide_rowid:
                    obj["rowid"] = rid
                for c, v in zip(columns, r):
                    obj.setdefault(c, v)
                rows.append(obj)
        else:
            rows = [list(r) for _rid, r in page]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        payload = {"ok": True, "columns": columns, "rows": rows}
        if not hide_total:
            payload["total"] = total
        payload["query_ms"] = round(elapsed, 3)
        self._send(200, payload)


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")


FILTER_COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0  # seconds


def to_float(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if v is None:
        return None
    try:
        f = float(str(v).strip())
    except (ValueError, OverflowError):
        return None
    if f != f:
        return None
    return f


def parse_filters(params, columns):
    filters = []
    for key, vals in params.items():
        if key.startswith("_") or "__" not in key:
            continue
        col, _sep, comp = key.rpartition("__")
        if len(vals) > 1:
            raise ApiError(400, "Duplicate filter key: %s" % key)
        if comp not in FILTER_COMPARATORS:
            raise ApiError(400, "Invalid comparator %r (expected one of %s)"
                           % (comp, "|".join(FILTER_COMPARATORS)))
        if col not in columns:
            raise ApiError(400, "Unknown filter column %r" % col)
        value = vals[0]
        target = value
        if comp in ("less", "greater"):
            target = to_float(value)
            if target is None:
                raise ApiError(400, "Filter %s requires a numeric value, got %r"
                               % (key, value))
        filters.append((columns.index(col), comp, target))
    return filters


def _match(stored, raw, comp, target):
    if comp == "exact":
        return raw == target
    if comp == "contains":
        return target in raw
    num = to_float(stored)
    if num is None:
        num = to_float(raw)
    if num is None:
        return False
    if comp == "less":
        return num < target
    return num > target


def apply_filters(indexed, raw_rows, filters, start):
    deadline = start + QUERY_TIMEOUT
    out = []
    for n, (rid, row) in enumerate(indexed):
        if n % 1000 == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "Query timed out")
        raw = raw_rows[rid - 2] if raw_rows is not None else None
        ok = True
        for ci, comp, target in filters:
            stored = row[ci]
            rawv = raw[ci] if raw is not None else (
                "" if stored is None else str(stored))
            if not _match(stored, rawv, comp, target):
                ok = False
                break
        if ok:
            out.append((rid, row))
    return out


def sort_key(v):
    """Order: empty values, then numbers, then text."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return (1, v, "")
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return (0, 0, "")
    return (2, 0, str(v))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command")
    start = sub.add_parser("start", help="Start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command != "start":
        parser.print_help()
        return 2
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    server.daemon_threads = True
    sys.stderr.write("datagate listening on http://%s:%d\n" % (args.address, args.port))
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
