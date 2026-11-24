"""datagate: fetch remote CSV files and expose them as JSON datasets."""
import argparse
import codecs
import csv
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import spreadsheets

DEFAULT_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 50 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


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

    def put(self, ds_id, dataset):
        with self._lock:
            self._data[ds_id] = dataset

    def get(self, ds_id):
        with self._lock:
            return self._data.get(ds_id)


STORE = Store()


def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def upload_id(data):
    return hashlib.sha256(b"upload\0" + data).hexdigest()[:16]


# ---------------------------------------------------------------- fetching

def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme.lower() not in ("http", "https"):
        raise ApiError(400, "invalid source URL: scheme must be http or https")
    try:
        host = parsed.hostname
        parsed.port  # raises ValueError for bad ports
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with _OPENER.open(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, "remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "source unreachable: %s" % getattr(e, "reason", e))
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source file too large")
    return data


# ---------------------------------------------------------------- decoding

def resolve_charset(charset):
    name = charset.strip()
    if not name:
        raise ApiError(400, "unsupported charset: %r" % charset)
    try:
        info = codecs.lookup(name)
    except LookupError:
        raise ApiError(400, "unsupported charset: %r" % charset)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "unsupported charset: %r" % charset)
    return info.name


BOMS = [
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
]


def detect_and_decode(data):
    for bom, enc in BOMS:
        if data.startswith(bom):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                break
    if b"\x00" in data:
        raise ApiError(400, "content is not tabular text")
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def decode(data, charset):
    if charset is None:
        return detect_and_decode(data)
    enc = resolve_charset(charset)
    if enc == "utf-8" and data.startswith(codecs.BOM_UTF8):
        enc = "utf-8-sig"
    try:
        text = data.decode(enc)
    except (UnicodeDecodeError, ValueError) as e:
        raise ApiError(400, "cannot decode content with charset %r: %s" % (charset, e))
    if "\x00" in text:
        raise ApiError(400, "content is not tabular text")
    return text


# ---------------------------------------------------------------- parsing

def _parse(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    return [row for row in reader if any(cell.strip() for cell in row)]


def infer_delimiter(text):
    sample_lines = text.splitlines()[:50]
    sample = "\n".join(sample_lines)
    best = None
    for index, delim in enumerate(CANDIDATE_DELIMITERS):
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
        if best is None or score > best[0]:
            best = (score, delim)
    return best[1] if best else ","


def coerce(value):
    v = value.strip()
    if INT_RE.match(v):
        return int(v)
    if DEC_RE.match(v) and not (v.lstrip("+-")[:1] == "0" and len(v.lstrip("+-")) > 1
                                and v.lstrip("+-")[1:2].isdigit()):
        f = float(v)
        if f == f and f not in (float("inf"), float("-inf")):
            return f
    return value


def parse_csv(text):
    if text.startswith("﻿"):
        text = text[1:]
    if not text.strip():
        raise ApiError(400, "content is empty")
    lowered = text.lstrip()[:100].lower()
    if lowered.startswith("<!doctype") or lowered.startswith("<html"):
        raise ApiError(400, "content is not tabular (HTML)")
    delim = infer_delimiter(text)
    try:
        rows = _parse(text, delim)
    except csv.Error as e:
        raise ApiError(400, "malformed CSV: %s" % e)
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular: needs a header row and at least one data row")
    columns = list(rows[0])
    width = len(columns)
    out = []
    raw = []
    for row in rows[1:]:
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        raw.append(list(row))
        out.append([coerce(cell) for cell in row])
    return {"columns": columns, "rows": out, "raw": raw}


def _cell_text(value):
    if value is None:
        return ""
    if isinstance(value, float):
        return repr(value)
    return str(value)


def table_from_grid(grid):
    grid = [row for row in grid if any(_cell_text(c).strip() for c in row)]
    if len(grid) < 2:
        raise ApiError(400, "content is not tabular: needs a header row and at least one data row")
    header = [_cell_text(c) for c in grid[0]]
    while header and header[-1].strip() == "":
        header.pop()
    if not header:
        raise ApiError(400, "content is not tabular: empty header row")
    width = len(header)
    rows, raw = [], []
    for row in grid[1:]:
        row = list(row[:width]) + [None] * (width - len(row))
        raw_row = [_cell_text(c) for c in row]
        raw.append(raw_row)
        rows.append([coerce(c) if isinstance(c, str) else ("" if c is None else c) for c in row])
    return {"columns": header, "rows": rows, "raw": raw}


def ingest(data, charset):
    kind = spreadsheets.sniff(data)
    if kind is not None:
        try:
            grid = spreadsheets.read_xls(data) if kind == "xls" else spreadsheets.read_xlsx(data)
        except spreadsheets.SpreadsheetError as e:
            raise ApiError(400, "unsupported or unreadable file format: %s" % e)
        return table_from_grid(grid)
    text = decode(data, charset)
    return parse_csv(text)


# ---------------------------------------------------------------- handlers

CACHE_TRUE = ("1", "true", "yes", "on")
CACHE_FALSE = ("0", "false", "no", "off")
CACHE = {"enabled": True}
_CACHE_LOCK = threading.Lock()
_CACHE_ENTRIES = {}  # (source, charset) -> (dataset id, dataset object)
_REFRESH_GEN = {}  # source -> number of forced refreshes so far


def parse_cache_enabled(value):
    """Return the boolean for a CACHE_ENABLED value (None means default: on)."""
    if value is None:
        return True
    v = value.lower()
    if v in CACHE_TRUE:
        return True
    if v in CACHE_FALSE:
        return False
    raise ValueError("invalid CACHE_ENABLED value %r: expected one of %s"
                     % (value, ", ".join(CACHE_TRUE + CACHE_FALSE)))


def _refresh_id(source, generation):
    """Dataset id for the n-th forced refresh of a source (n >= 1)."""
    raw = "%s\0refresh\0%d" % (source, generation)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def handle_convert(params, pairs=()):
    force_count = sum(1 for k, _v in pairs if k == "force")
    if force_count > 1:
        raise ApiError(400, "parameter force may only be given once")
    force = force_count == 1
    source = params.get("source")
    if source is None or source.strip() == "":
        raise ApiError(400, "missing required parameter: source")
    charset = params.get("charset")
    validate_url(source)
    ds_id = dataset_id(source)
    key = (source, charset)
    cached = None
    if CACHE["enabled"]:
        with _CACHE_LOCK:
            entry = _CACHE_ENTRIES.get(key)
        # A hit is valid only while the stored dataset is the one this
        # (source, charset) produced; a different charset may have replaced it.
        if entry is not None and STORE.get(entry[0]) is entry[1]:
            cached = entry
        if cached is not None and not force:
            return 200, {"ok": True, "endpoint": "/datasets/%s" % cached[0]}
    # charset applies only to text CSV sources, so it is validated once the
    # fetched content is known not to be a spreadsheet (see ingest/decode).
    try:
        data = fetch(source)
    except ApiError:
        if charset is not None:
            resolve_charset(charset)
        raise
    dataset = ingest(data, charset)
    if CACHE["enabled"]:
        with _CACHE_LOCK:
            if force and cached is not None:
                # A forced refresh publishes the re-ingested data under a new
                # dataset id and replaces the cached dataset with it; the
                # previously cached endpoint is updated to the new data too.
                generation = _REFRESH_GEN.get(source, 0) + 1
                _REFRESH_GEN[source] = generation
                STORE.put(cached[0], dataset)
                ds_id = _refresh_id(source, generation)
            STORE.put(ds_id, dataset)
            _CACHE_ENTRIES[key] = (ds_id, dataset)
    else:
        STORE.put(ds_id, dataset)
    return 200, {"ok": True, "endpoint": "/datasets/%s" % ds_id}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
UINT_RE = re.compile(r"^[0-9]+$")


def _int_param(raw, name, minimum):
    if not UINT_RE.match(raw) or int(raw) < minimum:
        kind = "a positive integer" if minimum > 0 else "a non-negative integer"
        raise ApiError(400, "%s must be %s, got %r" % (name, kind, raw))
    return int(raw)


def _sort_key(index):
    def key(item):
        v = item[1][index]
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return (0, v, "")
        return (1, 0, str(v))
    return key


def parse_controls(pairs, columns):
    seen = {}
    for k, v in pairs:
        if k in CONTROL_PARAMS:
            if k in seen:
                raise ApiError(400, "parameter %s may only be given once" % k)
            seen[k] = v
    size = DEFAULT_LIMIT
    offset = 0
    if "_size" in seen:
        size = _int_param(seen["_size"], "_size", 1)
    if "_offset" in seen:
        offset = _int_param(seen["_offset"], "_offset", 0)
    shape = seen.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects', got %r" % shape)
    for toggle in ("_rowid", "_total"):
        if toggle in seen and seen[toggle] != "hide":
            raise ApiError(400, "%s only accepts the value 'hide', got %r" % (toggle, seen[toggle]))
    sort = None
    for name, desc in (("_sort", False), ("_sort_desc", True)):
        if name in seen:
            col = seen[name]
            if col == "" or col not in columns:
                raise ApiError(400, "%s: unknown column %r" % (name, col))
            sort = (columns.index(col), desc)
    return {
        "size": size, "offset": offset, "shape": shape, "sort": sort,
        "hide_rowid": "_rowid" in seen, "hide_total": "_total" in seen,
    }


QUERY_TIMEOUT = 10.0
COMPARATORS = ("exact", "contains", "less", "greater")


def _to_float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def parse_filters(pairs, columns):
    """Parse <column>__<comparator>=<value> params into (index, comparator, value) tuples."""
    seen = set()
    filters = []
    for k, v in pairs:
        if k.startswith("_") or "__" not in k:
            continue
        if k in seen:
            raise ApiError(400, "filter %s may only be given once" % k)
        seen.add(k)
        col, comp = k.rsplit("__", 1)
        if comp not in COMPARATORS:
            raise ApiError(400, "invalid comparator %r in %r: must be one of %s"
                           % (comp, k, "|".join(COMPARATORS)))
        if col not in columns:
            raise ApiError(400, "unknown filter column %r" % col)
        value = v
        if comp in ("less", "greater"):
            value = _to_float(v)
            if value is None:
                raise ApiError(400, "%s: filter value must be numeric, got %r" % (k, v))
        filters.append((columns.index(col), comp, value))
    return filters


def _matches(raw_row, filters):
    for index, comp, value in filters:
        cell = raw_row[index]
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


def query_dataset(ds_id, pairs, start):
    dataset = STORE.get(ds_id)
    if dataset is None:
        raise ApiError(404, "unknown dataset: %s" % ds_id)
    columns = list(dataset["columns"])
    ctl = parse_controls(pairs, columns)
    filters = parse_filters(pairs, columns)
    # rowid is the 1-based source-file row number; the header is row 1.
    items = list(enumerate(dataset["rows"], start=2))
    if filters:
        deadline = start + QUERY_TIMEOUT
        kept = []
        for i, (item, raw_row) in enumerate(zip(items, dataset["raw"])):
            if i % 1024 == 0 and time.perf_counter() > deadline:
                raise ApiError(400, "query timed out after %.0f seconds" % QUERY_TIMEOUT)
            if _matches(raw_row, filters):
                kept.append(item)
        items = kept
    if ctl["sort"] is not None:
        index, desc = ctl["sort"]
        items = sorted(items, key=_sort_key(index), reverse=desc)
    total = len(items)
    page = items[ctl["offset"]:ctl["offset"] + ctl["size"]]
    return dataset, columns, ctl, total, page


def handle_export(ds_id, pairs=()):
    dataset, columns, _ctl, _total, page = query_dataset(ds_id, pairs, time.perf_counter())
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    raw = dataset["raw"]
    for rowid, _row in page:
        writer.writerow(raw[rowid - 2])
    return buf.getvalue().encode("utf-8")


def handle_dataset(ds_id, pairs=()):
    start = time.perf_counter()
    dataset, columns, ctl, total, page = query_dataset(ds_id, pairs, start)
    if ctl["shape"] == "objects":
        rows = []
        for rowid, row in page:
            obj = dict(zip(columns, row))
            if not ctl["hide_rowid"]:
                obj["rowid"] = rowid
            rows.append(obj)
    else:
        rows = [list(row) for _, row in page]
    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    payload = {"ok": True, "columns": columns, "rows": rows}
    if not ctl["hide_total"]:
        payload["total"] = total
    payload["query_ms"] = round(elapsed, 3)
    return 200, payload


class RawBody:
    def __init__(self, body, content_type, disposition):
        self.body = body
        self.content_type = content_type
        self.disposition = disposition


def _header_params(value):
    """Split 'type; k=v; k2="v2"' into (type, {k: v})."""
    parts = []
    cur, quoted, i = "", False, 0
    while i < len(value):
        ch = value[i]
        if ch == '"':
            quoted = not quoted
        elif ch == "\\" and quoted and i + 1 < len(value):
            cur += ch + value[i + 1]
            i += 2
            continue
        if ch == ";" and not quoted:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
        i += 1
    parts.append(cur)
    main = parts[0].strip().lower()
    params = {}
    for p in parts[1:]:
        if "=" not in p:
            continue
        k, v = p.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = re.sub(r"\\(.)", r"\1", v[1:-1])
        params[k.strip().lower()] = v
    return main, params


def parse_multipart(body, boundary):
    """Return list of (name, filename, data). Raises ApiError(400) when malformed."""
    delim = b"--" + boundary.encode("latin-1")
    if not body.startswith(delim):
        idx = body.find(b"\r\n" + delim)
        if idx < 0:
            raise ApiError(400, "malformed multipart body: boundary not found")
        body = body[idx + 2:]
    chunks = body.split(b"\r\n" + delim)
    first = chunks[0][len(delim):]
    chunks = [first] + chunks[1:]
    parts = []
    closed = False
    for chunk in chunks:
        if chunk.startswith(b"--"):
            closed = True
            break
        if not chunk.startswith(b"\r\n"):
            # allow transport padding (whitespace) after the boundary
            stripped = chunk.lstrip(b" \t")
            if not stripped.startswith(b"\r\n"):
                raise ApiError(400, "malformed multipart body")
            chunk = stripped
        chunk = chunk[2:]
        head, sep, data = chunk.partition(b"\r\n\r\n")
        if not sep:
            if chunk.startswith(b"\r\n"):
                head, data = b"", chunk[2:]
            else:
                raise ApiError(400, "malformed multipart part: missing header terminator")
        name = filename = None
        for line in head.decode("utf-8", "replace").split("\r\n"):
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            if k.strip().lower() == "content-disposition":
                disp, params = _header_params(v)
                if disp != "form-data":
                    continue
                name = params.get("name")
                filename = params.get("filename")
        parts.append((name, filename, data))
    if not closed:
        raise ApiError(400, "malformed multipart body: missing closing boundary")
    return parts


def handle_upload(content_type, body):
    ctype, params = _header_params(content_type or "")
    if ctype != "multipart/form-data":
        raise ApiError(415, "upload must be multipart/form-data, got %r" % (ctype or "none"))
    boundary = params.get("boundary")
    if not boundary or len(boundary) > 200:
        raise ApiError(400, "malformed multipart request: missing boundary")
    parts = parse_multipart(body, boundary)
    data = None
    for wanted in ("file", "attachment"):
        for name, _filename, part in parts:
            if name == wanted:
                data = part
                break
        if data is not None:
            break
    if data is None:
        raise ApiError(400, "missing upload field: expected 'file' or 'attachment'")
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source file too large")
    dataset = ingest(data, None)
    ds_id = upload_id(data)
    STORE.put(ds_id, dataset)
    return 200, {"ok": True, "endpoint": "/datasets/%s" % ds_id}


class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send(self, status, payload):
        if isinstance(payload, RawBody):
            body = payload.body
            self.send_response(status)
            self.send_header("Content-Type", payload.content_type)
            self.send_header("Content-Disposition", payload.disposition)
        else:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/")
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        params = {}
        for k, v in pairs:
            params.setdefault(k, v)
        if path == "/convert":
            return handle_convert(params, pairs)
        m = re.match(r"^/datasets/([^/]+)/export$", path)
        if m:
            ds_id = urllib.parse.unquote(m.group(1))
            body = handle_export(ds_id, pairs)
            return 200, RawBody(body, "text/csv; charset=utf-8",
                                'attachment; filename="%s.csv"' % ds_id)
        m = re.match(r"^/datasets/([^/]+)$", path)
        if m:
            return handle_dataset(urllib.parse.unquote(m.group(1)), pairs)
        raise ApiError(404, "not found: %s" % path)

    def do_GET(self):
        try:
            status, payload = self._route()
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "internal error: %s" % e}
        self._send(status, payload)

    do_HEAD = do_GET

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _not_allowed(self):
        self._send(405, {"ok": False, "error": "method not allowed"})

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                raise ApiError(411, "chunked uploads are not supported; send Content-Length")
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "invalid Content-Length")
        if n < 0:
            raise ApiError(400, "invalid Content-Length")
        if n > MAX_BYTES:
            self.close_connection = True
            raise ApiError(413, "upload too large")
        return self.rfile.read(n)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if len(path) > 1:
            path = path.rstrip("/")
        if path != "/upload":
            return self._not_allowed()
        try:
            body = self._read_body()
            status, payload = handle_upload(self.headers.get("Content-Type", ""), body)
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "internal error: %s" % e}
        self._send(status, payload)

    do_PUT = do_DELETE = do_PATCH = _not_allowed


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
    try:
        CACHE["enabled"] = parse_cache_enabled(os.environ.get("CACHE_ENABLED"))
    except ValueError as e:
        print("datagate: %s" % e, file=sys.stderr)
        return 2
    httpd = ThreadingHTTPServer((args.address, args.port), Handler)
    httpd.daemon_threads = True
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
