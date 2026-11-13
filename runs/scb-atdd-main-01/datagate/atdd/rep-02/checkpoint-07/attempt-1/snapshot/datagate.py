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
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import spreadsheets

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
CACHE_ENABLED = True

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}


def parse_bool_env(name, value, default):
    """Strict case-insensitive boolean parsing for environment settings."""
    if value is None:
        return default
    v = value.strip().lower()
    if v in _TRUE_VALUES:
        return True
    if v in _FALSE_VALUES:
        return False
    raise ValueError(f"invalid {name} value: {value!r} "
                     f"(expected one of 1/true/yes/on or 0/false/no/off)")


# ------------------------------------------------------------------ config

MAX_SOURCE_SIZE = None   # bytes; None = no limit
ORIGIN_ALLOWLIST = None  # list of lower-case domain suffixes; None = no check
REQUIRE_TLS = False
STORAGE_DIR = None

SETTING_NAMES = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS",
                 "STORAGE_DIR", "CACHE_ENABLED")


def read_config_file(path):
    """Parse KEY=VALUE lines; raise ValueError on read failure or bad syntax."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise ValueError(f"cannot read config file {path!r}: {e}")
    values = {}
    for n, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = stripped.partition("=")
        key = key.strip()
        if not sep or not key:
            raise ValueError(f"config file {path!r} line {n}: expected KEY=VALUE")
        values[key] = value.strip()
    return values


def parse_size(value):
    v = value.strip()
    if not v:
        return None
    if not re.fullmatch(r"[0-9]+", v):
        raise ValueError(f"invalid MAX_SOURCE_SIZE value: {value!r} "
                         "(expected a non-negative integer number of bytes)")
    return int(v)


def parse_allowlist(value):
    items = []
    for item in value.split(","):
        item = item.strip().strip(".").lower()
        if not item:
            continue
        if any(c.isspace() or c in "/:@" for c in item):
            raise ValueError(f"invalid ORIGIN_ALLOWLIST entry: {item!r}")
        items.append(item)
    return items or None


def load_config(environ):
    """Merge defaults, DATAGATE_CONFIG file and environment; return dict."""
    raw = {}
    cfg_path = environ.get("DATAGATE_CONFIG")
    if cfg_path is not None and cfg_path.strip():
        raw.update(read_config_file(cfg_path))
    for name in SETTING_NAMES:
        if name in environ:
            raw[name] = environ[name]
    conf = {
        "MAX_SOURCE_SIZE": parse_size(raw["MAX_SOURCE_SIZE"]) if "MAX_SOURCE_SIZE" in raw else None,
        "ORIGIN_ALLOWLIST": parse_allowlist(raw["ORIGIN_ALLOWLIST"]) if "ORIGIN_ALLOWLIST" in raw else None,
        "REQUIRE_TLS": parse_bool_env("REQUIRE_TLS", raw.get("REQUIRE_TLS"), False),
        "CACHE_ENABLED": parse_bool_env("CACHE_ENABLED", raw.get("CACHE_ENABLED"), True),
        "STORAGE_DIR": (raw.get("STORAGE_DIR") or "").strip() or None,
    }
    return conf


def host_allowed(hostname):
    h = hostname.lower().rstrip(".")
    return any(h == s or h.endswith("." + s) for s in ORIGIN_ALLOWLIST)


def check_origin(headers):
    if ORIGIN_ALLOWLIST is None:
        return
    referer = headers.get("Referer")
    if not referer or not referer.strip():
        raise ApiError(403, "missing Referer header")
    try:
        hostname = urllib.parse.urlsplit(referer.strip()).hostname
    except ValueError:
        hostname = None
    if not hostname or not host_allowed(hostname):
        raise ApiError(403, "referer origin not allowed")


def check_size(n):
    if MAX_SOURCE_SIZE is not None and n > MAX_SOURCE_SIZE:
        raise ApiError(400, f"source file too large: {n} bytes exceeds limit of {MAX_SOURCE_SIZE} bytes")


# ------------------------------------------------------------------ persistence

_ID_RE = re.compile(r"[0-9a-z]{1,64}")


def _ds_path(ds_id):
    return os.path.join(STORAGE_DIR, ds_id + ".json")


def store_get(ds_id):
    with _store_lock:
        ds = _store.get(ds_id)
    if ds is not None or STORAGE_DIR is None or not _ID_RE.fullmatch(ds_id):
        return ds
    try:
        with open(_ds_path(ds_id), "r", encoding="utf-8") as f:
            data = json.load(f)
        ds = {"columns": data["columns"], "rows": data["rows"], "raw": data["raw"]}
        meta = data.get("meta")
        if isinstance(meta, dict):
            ds["meta"] = meta
    except (OSError, ValueError, KeyError, TypeError):
        return None
    with _store_lock:
        return _store.setdefault(ds_id, ds)


def store_put(ds_id, ds):
    with _store_lock:
        _store[ds_id] = ds
    if STORAGE_DIR is None:
        return
    path = _ds_path(ds_id)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(ds, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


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
            cap = MAX_BYTES if MAX_SOURCE_SIZE is None else min(MAX_BYTES, MAX_SOURCE_SIZE)
            data = resp.read(cap + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, f"remote server returned HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, f"source unreachable: {getattr(e, 'reason', e)}")
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, f"source unreachable: {e}")
    check_size(len(data))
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


def _raw_text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        return repr(v)
    return str(v)


def table_from_cells(cells):
    """Build (columns, rows, raw) from spreadsheet cell rows (typed values)."""
    cells = [r for r in cells if any(_raw_text(v).strip() for v in r)]
    if len(cells) < 2:
        raise ApiError(400, "content is not tabular: need a header row and at least one data row")
    columns = [_raw_text(v).strip() for v in cells[0]]
    width = len(columns)
    rows, raw = [], []
    for r in cells[1:]:
        r = (list(r) + [None] * width)[:width]
        raw_row = [_raw_text(v) for v in r]
        raw.append(raw_row)
        rows.append([convert_value(t) if isinstance(v, str) else ("" if v is None else v)
                     for v, t in zip(r, raw_row)])
    return columns, rows, raw


def ingest(data, charset=None, enrich=False):
    """Parse source bytes (CSV, .xls or .xlsx) into a dataset dict
    (columns, rows, raw and, when enrich is set, meta)."""
    kind = spreadsheets.sniff(data)
    if kind is not None:
        reader = spreadsheets.read_xlsx if kind == "xlsx" else spreadsheets.read_xls
        try:
            cells = reader(data)
        except spreadsheets.SpreadsheetError as e:
            raise ApiError(400, f"unsupported or invalid spreadsheet: {e}")
        columns, rows, raw = table_from_cells(cells)
        filetype = "excel"
    else:
        text = decode(data, charset)
        columns, rows, raw = parse_csv(text)
        filetype = "csv"
    ds = {"columns": columns, "rows": rows, "raw": raw}
    if enrich:
        ds["meta"] = compute_metadata(filetype, columns, rows, raw)
    return ds


def _column_type(values):
    """Classify the typed non-missing values of a column."""
    has_int = has_float = False
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return "text"
        if isinstance(v, int):
            has_int = True
        else:
            has_float = True
    if has_int and has_float:
        return "number"
    if has_float:
        return "float"
    if has_int:
        return "integer"
    return "text"


def compute_metadata(filetype, columns, rows, raw):
    summary = {"filetype": filetype, "row_count": len(rows),
               "column_count": len(columns)}
    meta = {"dataset_summary": summary}
    if filetype == "excel":
        return meta
    details = {}
    for idx, col in enumerate(columns):
        if col in details:
            continue
        present = [i for i, r in enumerate(raw) if r[idx].strip()]
        distinct = {raw[i][idx].strip() for i in present}
        details[col] = {
            "type": _column_type(rows[i][idx] for i in present),
            "distinct_count": len(distinct),
            "missing_count": len(raw) - len(present),
        }
    meta["column_details"] = details
    return meta


_BINARY_CTRL = set(range(0, 9)) | {11, 12} | set(range(14, 32))


def check_text_like(data):
    sample = data[:4096]
    if sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return
    if not sample:
        return
    ctrl = sum(1 for b in sample if b in _BINARY_CTRL)
    if b"\x00" in sample or ctrl * 10 > len(sample):
        raise ApiError(400, "unrecognized file format")


# ------------------------------------------------------------------ multipart

def parse_multipart(body, boundary):
    """Return list of (name, filename, content) parts; raise ApiError(400) if malformed."""
    delim = b"--" + boundary
    if not body.startswith(delim):
        idx = body.find(b"\r\n" + delim)
        if idx < 0:
            raise ApiError(400, "malformed multipart body")
        body = body[idx + 2:]
    sep = b"\r\n" + delim
    pos = len(delim)
    parts = []
    while True:
        if body[pos:pos + 2] == b"--":
            break  # closing delimiter
        # skip transport padding then CRLF
        eol = body.find(b"\r\n", pos)
        if eol < 0 or body[pos:eol].strip(b" \t"):
            raise ApiError(400, "malformed multipart body")
        start = eol + 2
        end = body.find(sep, start)
        if end < 0:
            raise ApiError(400, "malformed multipart body: missing closing boundary")
        part = body[start:end]
        hdr_end = part.find(b"\r\n\r\n")
        if hdr_end < 0:
            if part.startswith(b"\r\n"):
                headers_raw, content = b"", part[2:]
            else:
                raise ApiError(400, "malformed multipart part")
        else:
            headers_raw, content = part[:hdr_end], part[hdr_end + 4:]
        name = filename = None
        for line in headers_raw.split(b"\r\n"):
            if not line.strip():
                continue
            k, _, v = line.decode("latin-1").partition(":")
            if k.strip().lower() == "content-disposition":
                params = _header_params(v)
                name = params.get("name")
                filename = params.get("filename")
        if name is None:
            raise ApiError(400, "malformed multipart part: missing field name")
        parts.append((name, filename, content))
        pos = end + len(sep)
    return parts


def _header_params(value):
    params = {}
    for m in re.finditer(r';\s*([A-Za-z0-9_*-]+)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)', ";" + value.split(";", 1)[-1] if ";" in value else ""):
        k, v = m.group(1).lower(), m.group(2).strip()
        if v.startswith('"') and v.endswith('"') and len(v) >= 2:
            v = re.sub(r'\\(.)', r'\1', v[1:-1])
        params.setdefault(k, v)
    return params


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
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def _error(self, status, message):
        self._send(status, {"ok": False, "error": message})

    def _origin_ok(self):
        """Apply the Referer allowlist; send 403 and return False if rejected."""
        try:
            check_origin(self.headers)
            return True
        except ApiError as e:
            self._discard_body()
            self._error(e.status, e.message)
            return False

    def _endpoint(self, ds_id):
        path = f"/datasets/{ds_id}"
        if not REQUIRE_TLS:
            return path
        host = (self.headers.get("Host") or "").strip()
        if not host:
            addr, port = self.server.server_address[:2]
            host = f"{addr}:{port}"
        return f"https://{host}{path}"

    def do_OPTIONS(self):
        if not self._origin_ok():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._origin_ok():
            return
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if path in ("/convert", "/convert/"):
                self._convert(params)
            elif path.startswith("/datasets/"):
                rest = path[len("/datasets/"):].strip("/")
                if rest.endswith("/export"):
                    self._export(rest[:-len("/export")].strip("/"), params)
                else:
                    self._dataset(rest, params)
            else:
                raise ApiError(404, "not found")
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, f"internal error: {e}")

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        if not self._origin_ok():
            return
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path not in ("/upload", "/upload/"):
                self._discard_body()
                self._other()
                return
            self._upload()
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, f"internal error: {e}")

    def _discard_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
        elif 0 < n <= MAX_BYTES:
            self.rfile.read(n)
        elif n:
            self.close_connection = True

    def _read_body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            self.close_connection = True
            raise ApiError(400, "chunked request bodies are not supported")
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            self.close_connection = True
            raise ApiError(400, "invalid Content-Length")
        if n < 0:
            self.close_connection = True
            raise ApiError(400, "invalid Content-Length")
        if n > MAX_BYTES:
            self.close_connection = True
            raise ApiError(400, "uploaded file too large")
        return self.rfile.read(n)

    def _upload(self):
        body = self._read_body()
        ctype = self.headers.get("Content-Type") or ""
        mime = ctype.split(";", 1)[0].strip().lower()
        if mime != "multipart/form-data":
            raise ApiError(415, "upload must be multipart/form-data")
        boundary = _header_params(ctype).get("boundary")
        if not boundary or len(boundary) > 200:
            raise ApiError(400, "malformed multipart: missing boundary")
        parts = parse_multipart(body, boundary.encode("latin-1"))
        content = None
        for name, _filename, data in parts:
            if name in ("file", "attachment"):
                content = data
                break
        if content is None:
            raise ApiError(400, "missing file field: expected 'file' or 'attachment'")
        check_size(len(content))
        ds_id = "u" + hashlib.sha256(content).hexdigest()[:23]
        existing = store_get(ds_id)
        if existing is None:
            if spreadsheets.sniff(content) is None:
                check_text_like(content)
            store_put(ds_id, ingest(content))
        self._send(200, {"ok": True, "endpoint": self._endpoint(ds_id)})

    def _other(self):
        if not self._origin_ok():
            return
        self._error(405 if self.path.split("?")[0] in ("/convert",) else 404,
                    "method not allowed" if self.path.split("?")[0] == "/convert" else "not found")

    do_PUT = do_DELETE = do_PATCH = _other

    def _convert(self, params):
        sources = params.get("source")
        if not sources or not sources[0].strip():
            raise ApiError(400, "missing required parameter: source")
        source = sources[0]
        force_values = params.get("force", [])
        if len(force_values) > 1:
            raise ApiError(400, "parameter 'force' may be given at most once")
        force = len(force_values) == 1
        charset = params.get("charset", [None])[0]
        if charset is not None:
            if not charset.strip():
                raise ApiError(400, "malformed charset")
            validate_charset(charset.strip())
            charset = charset.strip()
        # Only the exact value "yes" (given once) enables enrichment.
        enrich = params.get("enrich", []) == ["yes"]
        validate_url(source)
        ds_id = dataset_id(source)
        existing = None
        if CACHE_ENABLED and not force:
            existing = store_get(ds_id)
            if existing is not None and enrich and "meta" not in existing:
                existing = None  # upgrade: re-ingest with enrichment
        if existing is None:
            # Any failure below raises before the store is touched, so a
            # previously stored dataset stays queryable.
            data = fetch(source)
            if spreadsheets.sniff(data) is None:
                check_text_like(data)
            store_put(ds_id, ingest(data, charset, enrich))
        self._send(200, {"ok": True, "endpoint": self._endpoint(ds_id)})

    def _query(self, ds_id, params, start):
        """filter -> sort -> paginate. Returns (ds, ctl, page, total);
        page items are (rowid, typed_row); rowid is the 1-based source index."""
        ds = store_get(ds_id)
        if ds is None:
            raise ApiError(404, "dataset not found")
        ctl = parse_controls(params, ds["columns"])
        filters = parse_filters(params, ds["columns"])
        indexed = apply_filters(ds, filters, start + QUERY_TIMEOUT)
        if ctl["sort"] is not None:
            col, desc = ctl["sort"]
            idx = ds["columns"].index(col)
            # list.sort is stable, including with reverse=True
            indexed.sort(key=lambda item: sort_key(item[1][idx]), reverse=desc)
        total = len(indexed)
        page = indexed[ctl["offset"]:ctl["offset"] + ctl["size"]]
        return ds, ctl, page, total

    def _export(self, ds_id, params):
        ds, _ctl, page, _total = self._query(ds_id, params or {}, time.perf_counter())
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(ds["columns"])
        raw = ds["raw"]
        for rowid, _ in page:
            writer.writerow(raw[rowid - 1])
        body = buf.getvalue().encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{ds_id}.csv"')
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _dataset(self, ds_id, params=None):
        start = time.perf_counter()
        ds, ctl, page, total = self._query(ds_id, params or {}, start)
        columns = list(ds["columns"])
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
        meta = ds.get("meta")
        if meta:
            for key in ("dataset_summary", "column_details"):
                if key in meta:
                    payload[key] = meta[key]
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
        global CACHE_ENABLED, MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST, REQUIRE_TLS, STORAGE_DIR
        try:
            conf = load_config(os.environ)
            storage = conf["STORAGE_DIR"]
            if storage is None:
                # Implementation-defined default: a fresh private directory.
                storage = tempfile.mkdtemp(prefix="datagate-storage-")
            storage = os.path.abspath(os.path.expanduser(storage))
            try:
                os.makedirs(storage, exist_ok=True)
            except OSError as e:
                raise ValueError(f"cannot create STORAGE_DIR {storage!r}: {e}")
            if not os.path.isdir(storage) or not os.access(storage, os.W_OK):
                raise ValueError(f"STORAGE_DIR {storage!r} is not a writable directory")
        except ValueError as e:
            print(f"datagate: {e}", file=sys.stderr)
            return 2
        CACHE_ENABLED = conf["CACHE_ENABLED"]
        MAX_SOURCE_SIZE = conf["MAX_SOURCE_SIZE"]
        ORIGIN_ALLOWLIST = conf["ORIGIN_ALLOWLIST"]
        REQUIRE_TLS = conf["REQUIRE_TLS"]
        STORAGE_DIR = storage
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
