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

DEFAULT_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 200 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

_DATASETS = {}
_LOCK = threading.Lock()

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- helpers

def dataset_id_for(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(400, "invalid source URL")
    try:
        host = parsed.hostname
        parsed.port  # may raise ValueError for bad ports
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


def validate_charset(charset):
    if not charset or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]*$", charset):
        raise ApiError(400, "unsupported or malformed charset")
    try:
        info = codecs.lookup(charset)
    except (LookupError, ValueError):
        raise ApiError(400, "unsupported or malformed charset")
    # Reject non-text codecs (e.g. base64, zlib).
    if getattr(info, "_is_text_encoding", True) is False:
        raise ApiError(400, "unsupported or malformed charset")
    return info.name


def fetch(source):
    req = urllib.request.Request(
        source, headers={"User-Agent": "datagate/1.0", "Accept": "text/csv, */*"}
    )
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, "remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "source unreachable: %s" % getattr(e, "reason", e))
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, "source unreachable: %s" % e)
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source too large")
    return data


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
    # UTF-16 without BOM heuristic: many NUL bytes at alternating positions.
    if len(data) >= 4 and b"\x00" in data[:200]:
        sample = data[:200]
        even_nuls = sample[0::2].count(0)
        odd_nuls = sample[1::2].count(0)
        half = len(sample) / 2
        for enc, cond in (("utf-16-le", odd_nuls > half * 0.6),
                          ("utf-16-be", even_nuls > half * 0.6)):
            if cond:
                try:
                    return data.decode(enc)
                except UnicodeDecodeError:
                    pass
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        from charset_normalizer import from_bytes  # optional

        best = from_bytes(data).best()
        if best is not None:
            return str(best)
    except Exception:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def decode(data, charset):
    if charset is None:
        return detect_and_decode(data)
    try:
        text = data.decode(charset)
    except (UnicodeDecodeError, LookupError):
        raise ApiError(400, "content cannot be decoded with charset %s" % charset)
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def _parse(text, delim, max_rows=None):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim,
                        quotechar='"', strict=False)
    rows = []
    for row in reader:
        if not row or all(c.strip() == "" for c in row):
            continue
        rows.append(row)
        if max_rows is not None and len(rows) >= max_rows:
            break
    return rows


def infer_delimiter(text):
    best = None
    best_score = None
    for delim in CANDIDATE_DELIMITERS:
        try:
            rows = _parse(text, delim, max_rows=50)
        except csv.Error:
            continue
        if len(rows) < 2:
            continue
        ncols = len(rows[0])
        if ncols < 2:
            continue
        matches = sum(1 for r in rows[1:] if len(r) == ncols)
        consistency = matches / float(len(rows) - 1)
        score = (consistency, ncols)
        if best_score is None or score > best_score:
            best, best_score = delim, score
    if best is None or best_score[0] < 0.5:
        return None
    return best


_INT_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)$")
_DEC_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)?\.[0-9]+$|^[+-]?(0|[1-9][0-9]*)\.[0-9]*$")
_EXP_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)(\.[0-9]+)?[eE][+-]?[0-9]+$")


def convert_value(raw):
    s = raw.strip()
    if _INT_RE.match(s):
        return int(s)
    if _DEC_RE.match(s) or _EXP_RE.match(s):
        try:
            v = float(s)
        except ValueError:
            return raw
        if v != v or v in (float("inf"), float("-inf")):
            return raw
        return v
    return raw


def looks_non_tabular(text):
    head = text.lstrip()[:512].lower()
    if head.startswith(("<!doctype", "<html", "<?xml", "<")):
        return True
    if head.startswith(("{", "[")):
        try:
            json.loads(text)
            return True
        except ValueError:
            pass
    if "\x00" in text[:4096]:
        return True
    return False


def build_dataset(text):
    if looks_non_tabular(text):
        raise ApiError(400, "content is not tabular")
    delim = infer_delimiter(text)
    if delim is None:
        raise ApiError(400, "content is not tabular")
    try:
        rows = _parse(text, delim)
    except csv.Error:
        raise ApiError(400, "content is not tabular")
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular")
    columns = [c.strip() for c in rows[0]]
    ncols = len(columns)
    data = []
    raw = []
    for r in rows[1:]:
        if len(r) < ncols:
            r = r + [""] * (ncols - len(r))
        elif len(r) > ncols:
            r = r[:ncols]
        raw.append(list(r))
        data.append([convert_value(v) for v in r])
    return {"columns": columns, "rows": data, "raw": raw}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc",
                  "_rowid", "_total")


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def _to_float(s):
    try:
        v = float(s.strip())
    except (ValueError, AttributeError):
        return None
    if v != v:
        return None
    return v


def parse_filters(params, columns):
    """Return a list of (col_index, comparator, value, numeric_value)."""
    filters = []
    for key, vals in params.items():
        if key.startswith("_") or "__" not in key:
            continue
        col, comp = key.rsplit("__", 1)
        if comp not in COMPARATORS:
            raise ApiError(400, "invalid comparator '%s' in filter %s (expected one of: %s)"
                           % (comp, key, ", ".join(COMPARATORS)))
        if len(vals) > 1:
            raise ApiError(400, "duplicate filter key: %s" % key)
        if col not in columns:
            raise ApiError(400, "unknown column for filter %s: %s" % (key, col))
        value = vals[0]
        num = None
        if comp in ("less", "greater"):
            num = _to_float(value)
            if num is None:
                raise ApiError(400, "filter %s requires a numeric value, got '%s'"
                               % (key, value))
        filters.append((columns.index(col), comp, value, num))
    return filters


def _match(cell, comp, value, num):
    if comp == "exact":
        return cell == value
    if comp == "contains":
        return value in cell
    v = _to_float(cell)
    if v is None:
        return False
    if comp == "less":
        return v < num
    return v > num


def _sort_key(v):
    # Empty < numbers < text (similar to SQLite NULL < numeric < text).
    if isinstance(v, bool):
        return (1, float(v), "")
    if isinstance(v, (int, float)):
        return (1, v, "")
    if v == "":
        return (0, 0, "")
    return (2, 0, v)


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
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
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, "internal error: %s" % e)

    do_HEAD = do_GET

    def _other(self):
        self._error(405, "method not allowed")

    do_POST = do_PUT = do_DELETE = do_PATCH = _other

    def _route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/")
        params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if path == "/convert":
            return self._convert(params)
        m = re.match(r"^/datasets/([^/]+)$", path)
        if m:
            return self._dataset(urllib.parse.unquote(m.group(1)), params)
        raise ApiError(404, "not found")

    def _convert(self, params):
        sources = params.get("source")
        if not sources or not sources[0].strip():
            raise ApiError(400, "missing required parameter: source")
        source = sources[0]
        validate_url(source.strip())
        charset = None
        if "charset" in params:
            charset = validate_charset(params["charset"][0].strip())
        data = fetch(source.strip())
        text = decode(data, charset)
        ds = build_dataset(text)
        ds_id = dataset_id_for(source)
        with _LOCK:
            _DATASETS[ds_id] = ds
        self._send(200, {"ok": True, "endpoint": "/datasets/%s" % ds_id})

    def _dataset(self, ds_id, params):
        start = time.perf_counter()
        with _LOCK:
            ds = _DATASETS.get(ds_id)
        if ds is None:
            raise ApiError(404, "dataset not found")
        for name in CONTROL_PARAMS:
            if len(params.get(name, [])) > 1:
                raise ApiError(400, "parameter %s may only be given once" % name)

        def one(name):
            vals = params.get(name)
            return vals[0] if vals else None

        size = DEFAULT_LIMIT
        raw = one("_size")
        if raw is not None:
            if not re.match(r"^[0-9]+$", raw) or int(raw) <= 0:
                raise ApiError(400, "_size must be a positive integer")
            size = int(raw)
        offset = 0
        raw = one("_offset")
        if raw is not None:
            if not re.match(r"^[0-9]+$", raw):
                raise ApiError(400, "_offset must be a non-negative integer")
            offset = int(raw)
        shape = one("_shape")
        if shape is None:
            shape = "lists"
        if shape not in ("lists", "objects"):
            raise ApiError(400, "_shape must be 'lists' or 'objects'")
        hide_rowid = hide_total = False
        for name in ("_rowid", "_total"):
            raw = one(name)
            if raw is not None:
                if raw != "hide":
                    raise ApiError(400, "%s only accepts the value 'hide'" % name)
                if name == "_rowid":
                    hide_rowid = True
                else:
                    hide_total = True

        columns = list(ds["columns"])
        sort_col, desc = None, False
        if "_sort_desc" in params:
            sort_col, desc = one("_sort_desc"), True
            pname = "_sort_desc"
        elif "_sort" in params:
            sort_col = one("_sort")
            pname = "_sort"
        filters = parse_filters(params, columns)
        if filters:
            deadline = start + QUERY_TIMEOUT
            raw_rows = ds.get("raw") or [[str(v) for v in r] for r in ds["rows"]]
            indexed = []
            for n, (r, rr) in enumerate(zip(ds["rows"], raw_rows), start=1):
                if (n & 1023) == 0 and time.perf_counter() > deadline:
                    raise ApiError(400, "query timed out")
                if all(_match(rr[i], c, v, x) for i, c, v, x in filters):
                    indexed.append((n, r))
        else:
            indexed = list(enumerate(ds["rows"], start=1))
        if sort_col is not None:
            if sort_col == "":
                raise ApiError(400, "%s requires a column name" % pname)
            if sort_col not in columns:
                raise ApiError(400, "unknown column for %s: %s" % (pname, sort_col))
            idx = columns.index(sort_col)
            indexed.sort(key=lambda item: _sort_key(item[1][idx]), reverse=desc)

        total = len(indexed)
        page = indexed[offset:offset + size]
        if shape == "objects":
            rows = []
            for rowid, r in page:
                obj = {}
                if not hide_rowid:
                    obj["rowid"] = rowid
                for c, v in zip(columns, r):
                    obj[c] = v
                rows.append(obj)
        else:
            rows = [list(r) for _, r in page]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        payload = {"ok": True, "columns": columns, "rows": rows}
        if not hide_total:
            payload["total"] = total
        payload["query_ms"] = round(elapsed, 3)
        self._send(200, payload)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command")
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command != "start":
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
