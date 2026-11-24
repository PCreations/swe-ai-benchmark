"""datagate: ingest remote CSV files and serve them as JSON datasets."""

import argparse
import codecs
import csv
import hashlib
import io
import ipaddress
import json
import os
import re
import shutil
import signal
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
FETCH_TIMEOUT = 20
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
FLOAT_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- helpers

def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def validate_url(source):
    try:
        parts = urllib.parse.urlsplit(source)
        parts.port  # raises ValueError on malformed port
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ApiError(400, "invalid source URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")
    return parts


def validate_charset(charset):
    if not charset or not re.fullmatch(r"[A-Za-z0-9._:\-]+", charset):
        raise ApiError(400, "unsupported or malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, f"unsupported charset: {charset}")
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, f"unsupported charset: {charset}")
    return info.name


def _is_loopback(host):
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def fetch(source, parts, limit=None):
    handlers = []
    if _is_loopback(parts.hostname or ""):
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            if limit is None:
                return resp.read()
            data = resp.read(limit + 1)
            if len(data) > limit:
                raise ApiError(400, f"source exceeds maximum size of {limit} bytes")
            return data
    except ApiError:
        raise
    except urllib.error.HTTPError as e:
        raise ApiError(404, f"remote server returned HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, f"source unreachable: {e}")
    except Exception as e:  # http.client errors etc.
        raise ApiError(404, f"source unreachable: {e}")


def decode(data, charset):
    if charset:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, f"content cannot be decoded as {charset}")
        if text.startswith("﻿"):
            text = text[1:]
        return text
    for bom, enc in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                     (codecs.BOM_UTF8, "utf-8-sig"),
                     (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(bom):
            try:
                return data.decode(enc)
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


def _parse_numbered(text, delimiter):
    """Return (source_row_number, row) pairs, 1-based, skipping blank rows.

    Blank rows are dropped from the data but still count toward the
    source-file row numbering, so numbers always match the file.
    """
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    return [(num, row) for num, row in enumerate(reader, start=1)
            if row and any(cell.strip() for cell in row)]


def _parse(text, delimiter):
    return [row for _, row in _parse_numbered(text, delimiter)]


def infer_delimiter(text):
    sample_lines = text.splitlines()[:50]
    sample = "\n".join(sample_lines)
    best, best_score = ",", None
    for delim in CANDIDATE_DELIMITERS:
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
        score = (consistent / len(rows), width)
        if best_score is None or score > best_score:
            best, best_score = delim, score
    return best


def convert_value(value):
    v = value.strip()
    if INT_RE.match(v):
        return int(v)
    if FLOAT_RE.match(v) and not (re.match(r"^[+-]?0\d", v)):
        try:
            return float(v)
        except ValueError:
            return value
    return value


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "content is not tabular")
    delimiter = infer_delimiter(text)
    try:
        numbered = _parse_numbered(text, delimiter)
    except csv.Error as e:
        raise ApiError(400, f"content is not tabular: {e}")
    if len(numbered) < 2:
        raise ApiError(400, "content is not tabular: need a header row and at least one data row")
    # Headers are returned exactly as they appear in the source (never trimmed).
    columns = list(numbered[0][1])
    width = len(columns)
    out = []
    rowids = []
    raws = []
    for num, row in numbered[1:]:
        rowids.append(num)
        raw = list(row[:width])
        if len(raw) < width:
            raw.extend([None] * (width - len(raw)))
        raws.append(raw)
        values = [convert_value(c) for c in row[:width]]
        if len(values) < width:
            values.extend([None] * (width - len(values)))
        out.append(values)
    return columns, out, rowids, raws


def _cell_text(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        return repr(value)
    return str(value)


def _blank(value):
    return value is None or (isinstance(value, str) and value.strip() == "")


def table_from_cells(cells):
    """Build (columns, rows, rowids, raws) from {(r, c): value} sheet cells."""
    by_row = {}
    for (r, c), v in cells.items():
        by_row.setdefault(r, {})[c] = v
    numbered = [(r, by_row[r]) for r in sorted(by_row)
                if any(not _blank(v) for v in by_row[r].values())]
    if len(numbered) < 2:
        raise ApiError(400, "first worksheet is not tabular: need a header row "
                            "and at least one data row")
    header = numbered[0][1]
    width = max(header) + 1
    columns = [_cell_text(header.get(c)) or "" for c in range(width)]
    rows, rowids, raws = [], [], []
    for r, row in numbered[1:]:
        rowids.append(r + 1)
        values = [row.get(c) for c in range(width)]
        rows.append(values)
        raws.append([_cell_text(v) for v in values])
    return columns, rows, rowids, raws


def ingest(data, charset=None):
    """Parse raw bytes (CSV, .xls or .xlsx) into a dataset table.

    ``charset`` is the raw, unvalidated value supplied by the client (str or
    bytes) or None.  It applies only to text CSV content, so it is validated
    only once the content is known not to be a spreadsheet; for .xls/.xlsx it
    is ignored entirely, even when invalid.
    """
    kind = spreadsheets.detect(data)
    if kind is not None:
        try:
            cells = (spreadsheets.read_xlsx(data) if kind == "xlsx"
                     else spreadsheets.read_xls(data))
        except spreadsheets.SheetError as e:
            raise ApiError(400, f"unsupported or unreadable format: {e}")
        return table_from_cells(cells)
    if charset is not None:
        if isinstance(charset, bytes):
            try:
                charset = charset.decode("utf-8")
            except UnicodeDecodeError:
                raise ApiError(400, "unsupported or malformed charset")
        charset = validate_charset(charset.strip())
    text = decode(data, charset)
    return parse_csv(text)


# ---------------------------------------------------------------- enrichment

def _is_missing(value):
    return value is None or (isinstance(value, str) and value.strip() == "")


def _column_type(values):
    kinds = set()
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return "text"
        kinds.add("integer" if isinstance(v, int) else "float")
    if kinds == {"integer"}:
        return "integer"
    if kinds == {"float"}:
        return "float"
    if kinds:
        return "number"
    return "text"


def enrich_metadata(kind, columns, rows):
    """Compute enrichment metadata for a freshly ingested table."""
    summary = {
        "filetype": "excel" if kind is not None else "csv",
        "row_count": len(rows),
        "column_count": len(columns),
    }
    meta = {"dataset_summary": summary}
    if kind is None:
        details = {}
        for idx, name in enumerate(columns):
            if name in details:
                continue  # duplicate header: first occurrence wins
            present = [r[idx] for r in rows if not _is_missing(r[idx])]
            distinct = {(type(v).__name__ if not isinstance(v, (int, float)) else "n", v)
                        for v in present}
            details[name] = {
                "type": _column_type(present),
                "distinct_count": len(distinct),
                "missing_count": len(rows) - len(present),
            }
        meta["column_details"] = details
    return meta


# ---------------------------------------------------------------- storage

class Store:
    """Dataset store: in-memory, backed by JSON files in a storage directory."""

    ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}
        self._meta = {}
        self.directory = None

    def _path(self, ds_id):
        if self.directory is None or not self.ID_RE.fullmatch(ds_id):
            return None
        return os.path.join(self.directory, ds_id + ".json")

    def put(self, ds_id, columns, rows, rowids, raws, meta=None):
        entry = (columns, rows, rowids, raws)
        with self._lock:
            self._data[ds_id] = entry
            if meta is None:
                self._meta.pop(ds_id, None)
            else:
                self._meta[ds_id] = meta
            path = self._path(ds_id)
            if path is not None:
                obj = {"columns": columns, "rows": rows,
                       "rowids": rowids, "raws": raws}
                if meta is not None:
                    obj["meta"] = meta
                payload = json.dumps(obj, ensure_ascii=False)
                tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                os.replace(tmp, path)

    def get(self, ds_id):
        with self._lock:
            entry = self._data.get(ds_id)
            if entry is not None:
                return entry
            path = self._path(ds_id)
            if path is None or not os.path.isfile(path):
                return None
            try:
                with open(path, encoding="utf-8") as fh:
                    obj = json.load(fh)
                entry = (obj["columns"], obj["rows"], obj["rowids"], obj["raws"])
                meta = obj.get("meta")
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                return None
            self._data[ds_id] = entry
            if isinstance(meta, dict):
                self._meta[ds_id] = meta
            return entry

    def meta(self, ds_id):
        """Enrichment metadata for a dataset, or None if not enriched."""
        if self.get(ds_id) is None:
            return None
        with self._lock:
            return self._meta.get(ds_id)


STORE = Store()

TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"0", "false", "no", "off"}


def parse_bool(name, raw):
    value = raw.strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    raise ValueError(f"invalid boolean value for {name}: {raw!r}")


def parse_bool_env(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return parse_bool(name, raw)


class ConfigError(Exception):
    pass


SETTING_NAMES = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS",
                 "STORAGE_DIR", "CACHE_ENABLED")


class Config:
    def __init__(self):
        self.max_source_size = None
        self.origin_allowlist = None
        self.require_tls = False
        self.storage_dir = None
        self.cache_enabled = True


CONFIG = Config()


def read_config_file(path):
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read config file {path!r}: {e}")
    values = {}
    for num, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ConfigError(f"{path}:{num}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            raise ConfigError(f"{path}:{num}: empty key")
        values[key] = value.strip()
    return values


def _apply_setting(cfg, key, raw):
    value = raw.strip()
    if key == "MAX_SOURCE_SIZE":
        if value == "":
            cfg.max_source_size = None
        elif DIGITS_RE.fullmatch(value):
            cfg.max_source_size = int(value)
        else:
            raise ConfigError(f"invalid value for MAX_SOURCE_SIZE: {raw!r}")
    elif key == "ORIGIN_ALLOWLIST":
        items = [i.strip().lower().strip(".") for i in value.split(",")]
        items = [i for i in items if i]
        cfg.origin_allowlist = items or None
    elif key == "REQUIRE_TLS":
        try:
            cfg.require_tls = parse_bool(key, raw)
        except ValueError as e:
            raise ConfigError(str(e))
    elif key == "CACHE_ENABLED":
        try:
            cfg.cache_enabled = parse_bool(key, raw)
        except ValueError as e:
            raise ConfigError(str(e))
    elif key == "STORAGE_DIR":
        if value == "":
            raise ConfigError("STORAGE_DIR must not be empty")
        cfg.storage_dir = value


def load_config(environ=None):
    environ = os.environ if environ is None else environ
    cfg = Config()
    path = environ.get("DATAGATE_CONFIG")
    if path is not None and path.strip() != "":
        for key, value in read_config_file(path).items():
            if key in SETTING_NAMES:
                _apply_setting(cfg, key, value)
    for key in SETTING_NAMES:
        if key in environ:
            _apply_setting(cfg, key, environ[key])
    return cfg


def origin_allowed(referer, allowlist):
    if not referer:
        return False
    try:
        host = urllib.parse.urlsplit(referer.strip()).hostname
    except ValueError:
        return False
    if not host:
        return False
    host = host.lower().rstrip(".")
    return any(host == s or host.endswith("." + s) for s in allowlist)


class ConvertCache:
    """Maps a source URL to the charset used for its last successful ingestion."""

    def __init__(self):
        self.enabled = True
        self._lock = threading.Lock()
        self._entries = {}

    def lookup(self, source, charset):
        with self._lock:
            entry = self._entries.get(source)
        if entry is None or entry[0] != charset:
            return None
        return entry[1]

    def remember(self, source, charset, ds_id):
        with self._lock:
            self._entries[source] = (charset, ds_id)


CACHE = ConvertCache()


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
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def _error(self, status, message):
        self._send(status, {"ok": False, "error": message})

    def _origin_rejected(self):
        """Return True (after sending 403) if the allowlist rejects this request."""
        allow = CONFIG.origin_allowlist
        if not allow:
            return False
        referer = self.headers.get("Referer")
        if referer is None or referer.strip() == "":
            message = "missing Referer header"
        elif origin_allowed(referer, allow):
            return False
        else:
            message = "origin not allowed"
        self.close_connection = True
        self._error(403, message)
        return True

    def _endpoint(self, ds_id):
        path = f"/datasets/{ds_id}"
        if not CONFIG.require_tls:
            return path
        host = (self.headers.get("Host") or "").strip()
        if not host:
            addr, port = self.server.server_address[:2]
            host = f"{addr}:{port}"
        return f"https://{host}{path}"

    def do_OPTIONS(self):
        if self._origin_rejected():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_csv(self, filename, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        if self._origin_rejected():
            return
        try:
            parts = urllib.parse.urlsplit(self.path)
            path = parts.path
            segs = path.split("/")
            if path == "/convert":
                self._send(200, self.handle_convert(parts.query))
            elif len(segs) == 3 and segs[1] == "datasets" and segs[2]:
                self._send(200, self.handle_dataset(urllib.parse.unquote(segs[2]), parts.query))
            elif len(segs) == 4 and segs[1] == "datasets" and segs[2] and segs[3] == "export":
                ds_id = urllib.parse.unquote(segs[2])
                self._send_csv(f"{ds_id}.csv", self.handle_export(ds_id, parts.query))
            else:
                raise ApiError(404, "not found")
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self._error(500, f"internal error: {e}")

    do_HEAD = do_GET

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "invalid Content-Length")
        if n < 0:
            raise ApiError(400, "invalid Content-Length")
        if n > MAX_UPLOAD:
            self.close_connection = True
            raise ApiError(413, "upload too large")
        return self.rfile.read(n)

    def do_POST(self):
        if self._origin_rejected():
            return
        try:
            body = self._read_body()
            path = urllib.parse.urlsplit(self.path).path
            if path != "/upload":
                raise ApiError(404, "not found")
            self._send(200, self.handle_upload(body))
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self._error(500, f"internal error: {e}")

    def _other(self):
        if self._origin_rejected():
            return
        try:
            self._read_body()
        except ApiError:
            pass
        self._error(404, "not found")

    do_PUT = do_DELETE = do_PATCH = _other

    def handle_convert(self, query):
        params = urllib.parse.parse_qs(query, keep_blank_values=True)
        source = params.get("source", [None])[0]
        if source is None or source.strip() == "":
            raise ApiError(400, "missing required parameter: source")
        url_parts = validate_url(source)
        charset = params["charset"][0] if "charset" in params else None
        force_values = params.get("force", [])
        if len(force_values) > 1:
            raise ApiError(400, "parameter 'force' may be given at most once")
        if force_values and force_values[0] != "":
            raise ApiError(400, "parameter 'force' is a presence flag and takes no value")
        force = len(force_values) == 1
        enrich = params.get("enrich") == ["yes"]
        if CACHE.enabled and not force:
            cached = CACHE.lookup(source, charset)
            if (cached is not None and STORE.get(cached) is not None
                    and (not enrich or STORE.meta(cached) is not None)):
                return {"ok": True, "endpoint": self._endpoint(cached)}
        ds_id = dataset_id(source)
        # Enrichment is sticky: re-ingesting an enriched dataset recomputes
        # its metadata rather than downgrading it.
        enrich = enrich or STORE.meta(ds_id) is not None
        data = fetch(source, url_parts, CONFIG.max_source_size)
        columns, rows, rowids, raws = ingest(data, charset)
        meta = (enrich_metadata(spreadsheets.detect(data), columns, rows)
                if enrich else None)
        STORE.put(ds_id, columns, rows, rowids, raws, meta)
        if CACHE.enabled:
            CACHE.remember(source, charset, ds_id)
        return {"ok": True, "endpoint": self._endpoint(ds_id)}

    def handle_upload(self, body):
        ctype = self.headers.get("Content-Type", "") or ""
        mime, params = parse_header_params(ctype)
        if mime != "multipart/form-data":
            raise ApiError(415, "upload must be multipart/form-data")
        boundary = params.get("boundary")
        if not boundary:
            raise ApiError(400, "malformed multipart request: missing boundary")
        fields = parse_multipart(body, boundary)
        content = None
        for name in ("file", "attachment"):
            if name in fields:
                content = fields[name]
                break
        if content is None:
            raise ApiError(400, "missing file field: expected 'file' or 'attachment'")
        limit = CONFIG.max_source_size
        if limit is not None and len(content) > limit:
            raise ApiError(400, f"file exceeds maximum size of {limit} bytes")
        charset = fields.get("charset")
        columns, rows, rowids, raws = ingest(content, charset)
        ds_id = "u" + hashlib.sha256(content).hexdigest()[:16]
        STORE.put(ds_id, columns, rows, rowids, raws)
        return {"ok": True, "endpoint": self._endpoint(ds_id)}

    def handle_dataset(self, ds_id, query=""):
        start = time.perf_counter()
        columns, page, total, controls = select(ds_id, query)
        body = render_rows(columns, page, total, controls)
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        body["query_ms"] = round(elapsed, 3)
        meta = STORE.meta(ds_id)
        if meta is not None:
            body.update(meta)
        return body

    def handle_export(self, ds_id, query=""):
        columns, page, _, _ = select(ds_id, query)
        out = io.StringIO(newline="")
        writer = csv.writer(out, lineterminator="\r\n")
        writer.writerow(columns)
        for _, _, raw in page:
            writer.writerow(["" if v is None else v for v in raw])
        return out.getvalue().encode("utf-8")


MAX_UPLOAD = 200 * 1024 * 1024


def parse_header_params(value):
    """Split 'type/sub; k=v; k2="v2"' into (lowercased type, {k: v})."""
    parts = _split_params(value)
    mime = parts[0].strip().lower() if parts else ""
    params = {}
    for item in parts[1:]:
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        k, v = k.strip().lower(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] == '"':
            v = v[1:-1].replace('\\"', '"')
        params[k] = v
    return mime, params


def _split_params(value):
    parts, cur, quoted = [], [], False
    for ch in value:
        if ch == '"':
            quoted = not quoted
        if ch == ";" and not quoted:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def parse_multipart(body, boundary):
    """Return {field name: bytes} (first occurrence wins). Raises 400 if malformed."""
    delim = b"--" + boundary.encode("latin-1", "replace")
    if not body.startswith(delim):
        idx = body.find(b"\r\n" + delim)
        if idx < 0:
            raise ApiError(400, "malformed multipart body")
        body = body[idx + 2:]
    chunks = body.split(b"\r\n" + delim)
    first = chunks[0][len(delim):]
    chunks = [first] + chunks[1:]
    fields = {}
    closed = False
    for chunk in chunks:
        if chunk.startswith(b"--"):
            closed = True
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        elif chunk.startswith(b"\n"):
            chunk = chunk[1:]
        else:
            raise ApiError(400, "malformed multipart body")
        sep = chunk.find(b"\r\n\r\n")
        if sep < 0:
            if chunk.startswith(b"\r\n"):
                head, content = b"", chunk[2:]
            else:
                raise ApiError(400, "malformed multipart part")
        else:
            head, content = chunk[:sep], chunk[sep + 4:]
        name = None
        for line in head.split(b"\r\n"):
            key, _, val = line.decode("utf-8", "replace").partition(":")
            if key.strip().lower() == "content-disposition":
                disp, params = parse_header_params(val)
                if disp != "form-data":
                    raise ApiError(400, "malformed multipart part")
                name = params.get("name")
        if name is None:
            raise ApiError(400, "malformed multipart part: missing field name")
        fields.setdefault(name, content)
    if not closed:
        raise ApiError(400, "malformed multipart body: missing closing boundary")
    return fields


# ---------------------------------------------------------------- query controls

CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
DIGITS_RE = re.compile(r"[0-9]+")


def _parse_int(name, value, minimum):
    if not DIGITS_RE.fullmatch(value) or int(value) < minimum:
        kind = "a positive integer" if minimum > 0 else "a non-negative integer"
        raise ApiError(400, f"{name} must be {kind}")
    return int(value)


def parse_controls(query, columns):
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    seen = {}
    for key, value in pairs:
        if key in CONTROL_PARAMS:
            if key in seen:
                raise ApiError(400, f"parameter {key} may only be given once")
            seen[key] = value
    controls = {"size": ROW_LIMIT, "offset": 0, "shape": "lists", "sort": None,
                "desc": False, "rowid": True, "total": True}
    if "_size" in seen:
        controls["size"] = _parse_int("_size", seen["_size"], 1)
    if "_offset" in seen:
        controls["offset"] = _parse_int("_offset", seen["_offset"], 0)
    if "_shape" in seen:
        if seen["_shape"] not in ("lists", "objects"):
            raise ApiError(400, "_shape must be 'lists' or 'objects'")
        controls["shape"] = seen["_shape"]
    for key in ("_sort", "_sort_desc"):
        if key in seen:
            col = seen[key]
            if col == "":
                raise ApiError(400, f"{key} requires a column name")
            if col not in columns:
                raise ApiError(400, f"{key}: unknown column: {col}")
    if "_sort_desc" in seen:
        controls["sort"], controls["desc"] = seen["_sort_desc"], True
    elif "_sort" in seen:
        controls["sort"] = seen["_sort"]
    for key in ("_rowid", "_total"):
        if key in seen:
            if seen[key] != "hide":
                raise ApiError(400, f"{key} only accepts the value 'hide'")
            controls[key[1:]] = False
    return controls


# ---------------------------------------------------------------- filters

COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 10.0  # seconds


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_filters(query, columns):
    """Return a list of (column_index, comparator, value) from the query.

    Filter params look like <column>__<comparator>=<value>. Names starting
    with '_' are control params; names without '__' are ignored.
    """
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    seen = set()
    filters = []
    for key, value in pairs:
        if key.startswith("_") or "__" not in key:
            continue
        if key in seen:
            raise ApiError(400, f"filter {key} may only be given once")
        seen.add(key)
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, f"invalid comparator: {comparator!r} "
                                f"(expected one of {', '.join(COMPARATORS)})")
        if column not in columns:
            raise ApiError(400, f"unknown filter column: {column}")
        if comparator in ("less", "greater"):
            target = _to_float(value)
            if target is None or target != target:  # reject non-numbers and NaN
                raise ApiError(400, f"{key}: filter value must be numeric")
            value = target
        filters.append((columns.index(column), comparator, value))
    return filters


def _matches(cell, comparator, target):
    if comparator == "exact":
        return cell is not None and cell == target
    if comparator == "contains":
        return cell is not None and target in cell
    num = _to_float(cell)
    if num is None or num != num:
        return False
    return num < target if comparator == "less" else num > target


def apply_filters(filters, raws, deadline):
    """Return indexes of rows matching all filters, or None if no filters."""
    if not filters:
        return None
    keep = []
    for i, raw in enumerate(raws):
        if i % 256 == 0 and time.monotonic() > deadline:
            raise ApiError(400, "query timed out")
        if all(_matches(raw[idx], comp, target) for idx, comp, target in filters):
            keep.append(i)
    return keep


def _sort_key(value):
    # Numbers before text; empty cells (None) sort after everything.
    if value is None:
        return (2, 0)
    if isinstance(value, (int, float)):
        return (0, value)
    return (1, value)


def select(ds_id, query):
    """Apply filter -> sort -> paginate; return (columns, page, total, controls).

    page is a list of (rowid, values, raw) tuples.
    """
    entry = STORE.get(ds_id)
    if entry is None:
        raise ApiError(404, f"unknown dataset: {ds_id}")
    columns, rows, rowids, raws = entry
    controls = parse_controls(query, columns)
    filters = parse_filters(query, columns)
    keep = apply_filters(filters, raws, time.monotonic() + QUERY_TIMEOUT)
    if keep is None:
        keep = range(len(rows))
    # rowid = 1-based source row number (header is row 1); fixed at parse time.
    indexed = [(rowids[i], rows[i], raws[i]) for i in keep]
    if controls["sort"] is not None:
        idx = columns.index(controls["sort"])
        # Python's sort is stable for reverse=True too: ties keep source order.
        indexed.sort(key=lambda item: _sort_key(item[1][idx]), reverse=controls["desc"])
    total = len(indexed)
    off, size = controls["offset"], controls["size"]
    return columns, indexed[off:off + size], total, controls


def render_rows(columns, page, total, controls):
    if controls["shape"] == "objects":
        out = []
        for rowid, values, _ in page:
            obj = {"rowid": rowid} if controls["rowid"] else {}
            for col, val in zip(columns, values):
                obj.setdefault(col, val)
            out.append(obj)
    else:
        out = [list(values) for _, values, _ in page]
    body = {"ok": True, "columns": list(columns), "rows": out}
    if controls["total"]:
        body["total"] = total
    return body


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command == "start":
        global CONFIG
        temp_storage = None
        try:
            cfg = load_config()
            if cfg.storage_dir is None:
                temp_storage = tempfile.mkdtemp(prefix="datagate-")
                cfg.storage_dir = temp_storage
            try:
                os.makedirs(cfg.storage_dir, exist_ok=True)
            except OSError as e:
                raise ConfigError(f"cannot create STORAGE_DIR {cfg.storage_dir!r}: {e}")
            if not os.path.isdir(cfg.storage_dir):
                raise ConfigError(f"STORAGE_DIR is not a directory: {cfg.storage_dir!r}")
        except ConfigError as e:
            print(f"datagate: {e}", file=sys.stderr)
            return 2
        CONFIG = cfg
        CACHE.enabled = cfg.cache_enabled
        STORE.directory = cfg.storage_dir

        def _terminate(signum, frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, _terminate)
        try:
            server = ThreadingHTTPServer((args.address, args.port), Handler)
            server.daemon_threads = True
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
        finally:
            if temp_storage is not None:
                shutil.rmtree(temp_storage, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
