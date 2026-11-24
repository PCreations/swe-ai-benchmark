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

try:  # optional, improves encoding detection
    from charset_normalizer import from_bytes as _cn_from_bytes
except Exception:  # pragma: no cover
    _cn_from_bytes = None

ROW_LIMIT = 100
FETCH_TIMEOUT = 15
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

DATASETS = {}
DATASETS_LOCK = threading.Lock()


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
        raise ApiError(400, "Invalid URL")
    if parsed.scheme.lower() not in ("http", "https"):
        raise ApiError(400, "Invalid URL: scheme must be http or https")
    try:
        host = parsed.hostname
        parsed.port  # validates the port
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "Invalid URL")


_CHARSET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]*$")


def validate_charset(charset):
    if not charset or not _CHARSET_RE.match(charset):
        raise ApiError(400, "Malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "Unsupported charset: %s" % charset)
    # Reject non-text codecs (e.g. base64, rot13, zlib).
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported charset: %s" % charset)
    return info.name


def fetch(source):
    req = urllib.request.Request(
        source, headers={"User-Agent": "datagate/1.0", "Accept": "text/csv, */*"}
    )
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            status = getattr(resp, "status", 200)
            if status >= 400:
                raise ApiError(404, "Remote source returned HTTP %d" % status)
            return resp.read()
    except ApiError:
        raise
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except Exception as e:
        raise ApiError(404, "Source unreachable: %s" % (getattr(e, "reason", None) or e))


def decode_bytes(data, charset):
    if charset:
        try:
            return data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, "Content could not be decoded with charset %s" % charset)
    # BOM detection
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8):].decode("utf-8", errors="replace")
    if data.startswith(codecs.BOM_UTF32_LE) or data.startswith(codecs.BOM_UTF32_BE):
        try:
            return data.decode("utf-32")
        except UnicodeDecodeError:
            pass
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # Not UTF-8. Statistical detectors are unreliable on short samples and
    # tend to pick exotic single-byte code pages, so only trust them for
    # multi-byte (CJK) encodings; otherwise use Windows-1252 / Latin-1,
    # by far the most common non-UTF-8 encodings for CSV files.
    if data.count(b"\x00") * 4 >= len(data) > 0:
        for enc in ("utf-16-le", "utf-16-be") if data[1:2] == b"\x00" or data[:1] != b"\x00" else ("utf-16-be", "utf-16-le"):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                pass
    if _cn_from_bytes is not None:
        try:
            best = _cn_from_bytes(data).best()
            enc = codecs.lookup(best.encoding).name if best is not None and best.encoding else ""
            if enc.startswith(_MULTIBYTE_PREFIXES):
                return data.decode(enc)
        except Exception:
            pass
    try:
        text = data.decode("cp1252")
        if not any(0x80 <= ord(c) <= 0x9F for c in text):
            return text
    except UnicodeDecodeError:
        pass
    return data.decode("latin-1")


_MULTIBYTE_PREFIXES = (
    "gb", "big5", "shift_jis", "cp932", "euc", "cp949",
    "cp950", "iso2022", "hz", "johab",
)


def _parse(text, delimiter, max_rows=None, with_numbers=False):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    recno = 0
    for row in reader:
        recno += 1
        if not row or all(c.strip() == "" for c in row):
            continue
        rows.append((recno, row) if with_numbers else row)
        if max_rows is not None and len(rows) >= max_rows:
            break
    return rows


def detect_delimiter(text):
    best = None
    best_score = None
    for idx, delim in enumerate(CANDIDATE_DELIMITERS):
        try:
            sample = _parse(text, delim, max_rows=50)
        except csv.Error:
            continue
        if not sample:
            continue
        width = len(sample[0])
        if width < 2:
            continue
        consistent = sum(1 for r in sample if len(r) == width)
        ratio = consistent / len(sample)
        score = (ratio >= 0.9, ratio, width, -idx)
        if best_score is None or score > best_score:
            best_score = score
            best = delim
    return best


def looks_non_tabular(text):
    stripped = text.lstrip()
    if "\x00" in text:
        return True
    if stripped.startswith("<"):
        return True
    if stripped[:1] in ("{", "["):
        try:
            json.loads(stripped)
            return True
        except ValueError:
            pass
    return False


_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
_DEC_COMMA_RE = re.compile(r"^[+-]?\d+,\d+$")


def _has_leading_zero(digits):
    digits = digits.lstrip("+-")
    return len(digits) > 1 and digits[0] == "0" and digits[1].isdigit()


def convert_value(value, delimiter):
    v = value.strip()
    if not v:
        return value
    if _INT_RE.match(v):
        if _has_leading_zero(v):
            return value
        return int(v)
    if _DEC_RE.match(v):
        if _has_leading_zero(v):
            return value
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return value
        return f
    if delimiter != "," and _DEC_COMMA_RE.match(v):
        if _has_leading_zero(v.split(",")[0]):
            return value
        return float(v.replace(",", "."))
    return value


def parse_csv(text):
    if not text.strip() or looks_non_tabular(text):
        raise ApiError(400, "Content is not tabular")
    delimiter = detect_delimiter(text)
    if delimiter is None:
        # Single-column CSV: no delimiter splits the rows.
        delimiter = ","
    try:
        numbered = _parse(text, delimiter, with_numbers=True)
    except csv.Error as e:
        raise ApiError(400, "Content is not tabular: %s" % e)
    if len(numbered) < 2:
        raise ApiError(400, "CSV requires a header row and at least one data row")
    columns = list(numbered[0][1])
    width = len(columns)
    data = []
    raw = []
    rowids = []
    for recno, row in numbered[1:]:
        # rowid = 1-based row number in the source file (header is row 1).
        rowids.append(recno)
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        raw.append(list(row))
        data.append([convert_value(v, delimiter) for v in row])
    return columns, data, rowids, raw


def handle_convert(params):
    source = params.get("source")
    if source is None or source.strip() == "":
        raise ApiError(400, "Missing required parameter: source")
    validate_url(source)
    charset = params.get("charset")
    if charset is not None:
        charset = validate_charset(charset.strip())
    data = fetch(source)
    text = decode_bytes(data, charset)
    columns, rows, rowids, raw = parse_csv(text)
    ds_id = dataset_id_for(source)
    with DATASETS_LOCK:
        DATASETS[ds_id] = {"source": source, "columns": columns, "rows": rows,
                            "rowids": rowids, "raw": raw}
    return 200, {"ok": True, "endpoint": "/datasets/%s" % ds_id}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_UINT_RE = re.compile(r"^[0-9]+$")


def _sort_key(value):
    if value is None:
        return (-1, 0, "")
    if isinstance(value, (int, float)):
        return (0, value, "")
    return (1, 0, str(value))


def _parse_controls(pairs, columns):
    counts = {}
    values = {}
    for k, v in pairs:
        if k in CONTROL_PARAMS:
            counts[k] = counts.get(k, 0) + 1
            values[k] = v
    for k, n in counts.items():
        if n > 1:
            raise ApiError(400, "Parameter %s may only be specified once" % k)

    size = ROW_LIMIT
    if "_size" in values:
        v = values["_size"]
        if not _UINT_RE.match(v) or int(v) <= 0:
            raise ApiError(400, "_size must be a positive integer")
        size = int(v)
    offset = 0
    if "_offset" in values:
        v = values["_offset"]
        if not _UINT_RE.match(v):
            raise ApiError(400, "_offset must be a non-negative integer")
        offset = int(v)
    shape = values.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects'")
    for k in ("_rowid", "_total"):
        if k in values and values[k] != "hide":
            raise ApiError(400, "%s only accepts the value 'hide'" % k)
    for k in ("_sort", "_sort_desc"):
        if k in values:
            v = values[k]
            if v == "":
                raise ApiError(400, "%s requires a column name" % k)
            if v not in columns:
                raise ApiError(400, "%s: unknown column %s" % (k, v))
    sort_col, sort_desc = None, False
    if "_sort_desc" in values:
        sort_col, sort_desc = values["_sort_desc"], True
    elif "_sort" in values:
        sort_col = values["_sort"]
    return {
        "size": size,
        "offset": offset,
        "shape": shape,
        "sort_col": sort_col,
        "sort_desc": sort_desc,
        "hide_rowid": "_rowid" in values,
        "hide_total": "_total" in values,
    }


FILTER_COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def _to_float(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _parse_filters(pairs, columns):
    filters = []
    seen = set()
    for k, v in pairs:
        if k.startswith("_") or "__" not in k:
            continue
        col, _, comp = k.rpartition("__")
        if comp not in FILTER_COMPARATORS:
            if k in columns:
                continue  # plain column name containing '__'
            raise ApiError(400, "Invalid comparator '%s' in filter %s; expected one of %s"
                           % (comp, k, "|".join(FILTER_COMPARATORS)))
        if col not in columns:
            raise ApiError(400, "Unknown filter column: %s" % col)
        if k in seen:
            raise ApiError(400, "Duplicate filter: %s" % k)
        seen.add(k)
        target = v
        if comp in ("less", "greater"):
            target = _to_float(v)
            if target is None:
                raise ApiError(400, "Filter %s requires a numeric value" % k)
        filters.append((columns.index(col), comp, target))
    return filters


def _row_matches(raw_row, conv_row, filters):
    for ci, comp, target in filters:
        raw = raw_row[ci] if ci < len(raw_row) else ""
        if comp == "exact":
            if raw != target:
                return False
        elif comp == "contains":
            if target not in raw:
                return False
        else:
            val = conv_row[ci] if ci < len(conv_row) else None
            num = _to_float(val) if isinstance(val, (int, float)) else _to_float(raw)
            if num is None:
                return False
            if comp == "less":
                if not num < target:
                    return False
            elif not num > target:
                return False
    return True


def handle_dataset(ds_id, start, pairs=()):
    with DATASETS_LOCK:
        ds = DATASETS.get(ds_id)
    if ds is None:
        raise ApiError(404, "Dataset not found")
    columns = list(ds["columns"])
    ctl = _parse_controls(pairs, columns)
    filters = _parse_filters(pairs, columns)
    raw_rows = ds.get("raw") or [["" if c is None else str(c) for c in r] for r in ds["rows"]]
    if filters:
        deadline = start + QUERY_TIMEOUT
        indexed = []
        for n, (rowid, row, raw) in enumerate(zip(ds["rowids"], ds["rows"], raw_rows)):
            if n % 1000 == 0 and time.perf_counter() > deadline:
                raise ApiError(400, "Query timed out")
            if _row_matches(raw, row, filters):
                indexed.append((rowid, row))
    else:
        indexed = list(zip(ds["rowids"], ds["rows"]))
    if ctl["sort_col"] is not None:
        ci = columns.index(ctl["sort_col"])
        # Python's sort is stable, including with reverse=True.
        indexed.sort(
            key=lambda item: _sort_key(item[1][ci] if ci < len(item[1]) else None),
            reverse=ctl["sort_desc"],
        )
    total = len(indexed)
    page = indexed[ctl["offset"]:ctl["offset"] + ctl["size"]]
    if ctl["shape"] == "objects":
        rows = []
        for rowid, r in page:
            obj = {}
            if not ctl["hide_rowid"]:
                obj["rowid"] = rowid
            for name, val in zip(columns, r):
                obj.setdefault(name, val)
            rows.append(obj)
    else:
        rows = [list(r) for _, r in page]
    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    payload = {"ok": True, "columns": columns, "rows": rows}
    if not ctl["hide_total"]:
        payload["total"] = total
    payload["query_ms"] = round(elapsed, 3)
    return 200, payload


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

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        start = time.perf_counter()
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            params = {}
            pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            for k, v in pairs:
                params.setdefault(k, v)
            if path.rstrip("/") == "/convert":
                status, payload = handle_convert(params)
            elif path.startswith("/datasets/") and path.count("/") == 2 and len(path) > len("/datasets/"):
                status, payload = handle_dataset(path[len("/datasets/"):], start, pairs)
            else:
                raise ApiError(404, "Not found")
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "Internal error: %s" % e}
        self._send(status, payload)

    def do_HEAD(self):
        self.do_GET()

    def _method_not_found(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self._send(404, {"ok": False, "error": "Not found"})

    do_POST = do_PUT = do_DELETE = do_PATCH = _method_not_found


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
    ThreadingHTTPServer.daemon_threads = True
    httpd = ThreadingHTTPServer((args.address, args.port), Handler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
