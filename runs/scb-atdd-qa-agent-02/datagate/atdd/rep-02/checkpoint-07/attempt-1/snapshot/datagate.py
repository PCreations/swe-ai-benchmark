"""datagate: fetch remote CSV files and expose them as JSON datasets."""

import argparse
import codecs
import csv
import hashlib
import io
import json
import math
import os
import re
import tempfile
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.parser import BytesParser
from email import policy as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sheets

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
    raw = []
    for row in rows[1:]:
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        raw.append(list(row))
        data.append([convert_value(c) for c in row])
    return header, data, raw


def _cell_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer() and abs(value) < 1e16:
            return str(int(value))
        return repr(value)
    return str(value)


def _cell_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return _cell_text(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return _cell_text(value)
        if value.is_integer() and abs(value) < 1e16:
            return int(value)
        return value
    if isinstance(value, int):
        return value
    return str(value)


def parse_sheet(data):
    try:
        grid = sheets.read_first_sheet(data)
    except sheets.SheetError as exc:
        raise ApiError(400, f"unrecognized or unreadable spreadsheet: {exc}")
    rows = [row for row in grid
            if any(cell is not None and _cell_text(cell).strip() != "" for cell in row)]
    if len(rows) < 2:
        raise ApiError(400, "first worksheet is not tabular: a header row and at least "
                            "one data row are required")
    header_cells = rows[0]
    width = 0
    for i, cell in enumerate(header_cells):
        if cell is not None and _cell_text(cell) != "":
            width = i + 1
    header = [_cell_text(c) for c in header_cells[:width]]
    data_rows, raw = [], []
    for row in rows[1:]:
        row = list(row[:width]) + [None] * max(0, width - len(row))
        raw.append([_cell_text(c) for c in row])
        data_rows.append([_cell_value(c) for c in row])
    return header, data_rows, raw


def ingest(data, charset):
    """Parse raw source bytes (CSV, .xls or .xlsx) into (columns, rows, raw)."""
    if sheets.sniff(data) is not None:
        return parse_sheet(data)
    # `charset` applies only to text CSV sources; spreadsheets ignore it.
    text = decode_bytes(data, validate_charset(charset))
    return parse_csv(text)


# --------------------------------------------------------------------- enrichment

def _column_type(values):
    kinds = set()
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return "text"
        kinds.add("integer" if isinstance(v, int) else "float")
    if not kinds:
        return "text"
    if len(kinds) == 1:
        return kinds.pop()
    return "number"


def compute_enrichment(columns, rows, raw, is_sheet):
    """Metadata describing a freshly ingested dataset."""
    summary = {
        "filetype": "excel" if is_sheet else "csv",
        "row_count": len(rows),
        "column_count": len(columns),
    }
    if is_sheet:
        return {"dataset_summary": summary}
    details = {}
    for i, name in enumerate(columns):
        present = []
        missing = 0
        for row, raw_row in zip(rows, raw):
            if raw_row[i].strip() == "":
                missing += 1
            else:
                present.append(row[i])
        distinct = {(type(v).__name__ == "str", v) for v in present}
        details[name] = {
            "type": _column_type(present),
            "distinct_count": len(distinct),
            "missing_count": missing,
        }
    return {"dataset_summary": summary, "column_details": details}


# --------------------------------------------------------------------- fetching

def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            limit = CONFIG["max_source_size"]
            cap = MAX_BYTES if limit is None else min(MAX_BYTES, limit)
            data = resp.read(cap + 1)
    except urllib.error.HTTPError as exc:
        raise ApiError(404, f"remote server returned HTTP {exc.code}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ApiError(404, f"source unreachable: {reason}")
    check_size(len(data))
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source too large")
    return data


# --------------------------------------------------------------------- storage

_DS_ID_RE = re.compile(r"^[0-9a-f]{16}$")


class Store:
    """In-memory dataset store, mirrored to files in a storage directory."""

    def __init__(self):
        self._lock = threading.Lock()
        self._datasets = {}
        self.directory = None

    def set_directory(self, path):
        os.makedirs(path, exist_ok=True)
        self.directory = path

    def _path(self, ds_id):
        return os.path.join(self.directory, f"{ds_id}.dataset")

    def _save(self, ds_id, entry):
        if self.directory is None:
            return
        final = self._path(ds_id)
        tmp = f"{final}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(entry, fh, ensure_ascii=False)
        os.replace(tmp, final)

    def _load(self, ds_id):
        if self.directory is None or not _DS_ID_RE.match(ds_id):
            return None
        try:
            with open(self._path(ds_id), "r", encoding="utf-8") as fh:
                entry = json.load(fh)
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(entry, dict) or not {"columns", "rows", "raw"} <= entry.keys():
            return None
        return entry

    @staticmethod
    def dataset_id(source):
        return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def upload_id(data):
        return hashlib.sha256(b"upload\x00" + data).hexdigest()[:16]

    def put(self, source, columns, rows, raw, ds_id=None, enrichment=None):
        if ds_id is None:
            ds_id = self.dataset_id(source)
        entry = {"source": source, "columns": columns, "rows": rows, "raw": raw}
        if enrichment is not None:
            entry["enrichment"] = enrichment
        with self._lock:
            self._datasets[ds_id] = entry
            self._save(ds_id, entry)
        return ds_id

    def get(self, ds_id):
        with self._lock:
            entry = self._datasets.get(ds_id)
            if entry is None:
                entry = self._load(ds_id)
                if entry is not None:
                    self._datasets[ds_id] = entry
            return entry


STORE = Store()


class ConvertCache:
    """Maps a source URL to the dataset produced by its last successful ingest."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries = {}

    def get(self, source):
        with self._lock:
            return self._entries.get(source)

    def put(self, source, entry):
        with self._lock:
            self._entries[source] = entry


CACHE = ConvertCache()
DEFAULT_STORAGE_DIR = os.path.join(
    tempfile.gettempdir(),
    f"datagate-storage-{os.getuid() if hasattr(os, 'getuid') else 'user'}")

CONFIG = {
    "cache_enabled": True,
    "max_source_size": None,
    "origin_allowlist": None,
    "require_tls": False,
    "storage_dir": DEFAULT_STORAGE_DIR,
}

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}
_CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS",
                "STORAGE_DIR", "CACHE_ENABLED")


class ConfigError(ValueError):
    pass


def parse_bool_env(name, value, default):
    if value is None:
        return default
    lowered = value.strip().lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    raise ConfigError(f"invalid value for {name}: {value!r} "
                      "(expected one of 1/true/yes/on or 0/false/no/off)")


def read_config_file(path):
    """Parse KEY=VALUE lines; blank lines and '#' comments are ignored."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read config file {path!r}: {exc}")
    values = {}
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            raise ConfigError(f"{path}:{lineno}: expected KEY=VALUE")
        key, value = stripped.split("=", 1)
        key = key.strip()
        if not key:
            raise ConfigError(f"{path}:{lineno}: missing key")
        values[key] = value.strip()
    return values


def _parse_size(value):
    text = value.strip()
    if text == "":
        return None
    if not re.fullmatch(r"[0-9]+", text):
        raise ConfigError(f"invalid value for MAX_SOURCE_SIZE: {value!r} "
                          "(expected a non-negative integer number of bytes)")
    return int(text)


def _parse_allowlist(value):
    items = []
    for part in value.split(","):
        item = part.strip().lower().strip(".")
        if item:
            items.append(item)
    return items or None


def load_config(environ):
    raw = {}
    cfg_path = environ.get("DATAGATE_CONFIG")
    if cfg_path is not None and cfg_path.strip() != "":
        raw.update(read_config_file(cfg_path))
    for key in _CONFIG_KEYS:
        if key in environ:
            raw[key] = environ[key]
    config = {
        "cache_enabled": True,
        "max_source_size": None,
        "origin_allowlist": None,
        "require_tls": False,
        "storage_dir": DEFAULT_STORAGE_DIR,
    }
    if "CACHE_ENABLED" in raw:
        config["cache_enabled"] = parse_bool_env("CACHE_ENABLED", raw["CACHE_ENABLED"], True)
    if "REQUIRE_TLS" in raw:
        config["require_tls"] = parse_bool_env("REQUIRE_TLS", raw["REQUIRE_TLS"], False)
    if "MAX_SOURCE_SIZE" in raw:
        config["max_source_size"] = _parse_size(raw["MAX_SOURCE_SIZE"])
    if "ORIGIN_ALLOWLIST" in raw:
        config["origin_allowlist"] = _parse_allowlist(raw["ORIGIN_ALLOWLIST"])
    if "STORAGE_DIR" in raw and raw["STORAGE_DIR"].strip():
        config["storage_dir"] = os.path.expanduser(raw["STORAGE_DIR"].strip())
    return config


def check_size(n):
    limit = CONFIG["max_source_size"]
    if limit is not None and n > limit:
        raise ApiError(400, f"source exceeds the maximum size of {limit} bytes")


def referer_allowed(referer):
    allow = CONFIG["origin_allowlist"]
    if not allow:
        return True, None
    if referer is None or not referer.strip():
        return False, "missing Referer header"
    try:
        host = urllib.parse.urlsplit(referer.strip()).hostname
    except ValueError:
        host = None
    if not host:
        return False, "invalid Referer header"
    host = host.lower().rstrip(".")
    for suffix in allow:
        if host == suffix or host.endswith("." + suffix):
            return True, None
    return False, f"origin not allowed: {host}"


# --------------------------------------------------------------------- query controls

CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_UINT_RE = re.compile(r"^[0-9]+$")


def _single(params, name):
    values = params.get(name)
    if values is None:
        return None
    if len(values) != 1:
        raise ApiError(400, f"parameter {name!r} may only be given once")
    return values[0]


def parse_controls(params, columns):
    for name in CONTROL_PARAMS:
        _single(params, name)

    size = DEFAULT_LIMIT
    raw = _single(params, "_size")
    if raw is not None:
        if not _UINT_RE.match(raw) or int(raw) <= 0:
            raise ApiError(400, f"_size must be a positive integer, got {raw!r}")
        size = int(raw)

    offset = 0
    raw = _single(params, "_offset")
    if raw is not None:
        if not _UINT_RE.match(raw):
            raise ApiError(400, f"_offset must be a non-negative integer, got {raw!r}")
        offset = int(raw)

    shape = _single(params, "_shape")
    if shape is None:
        shape = "lists"
    elif shape not in ("lists", "objects"):
        raise ApiError(400, f"_shape must be 'lists' or 'objects', got {shape!r}")

    sort = None
    for name, desc in (("_sort", False), ("_sort_desc", True)):
        value = _single(params, name)
        if value is None:
            continue
        if value == "":
            raise ApiError(400, f"{name} requires a column name")
        if value not in columns:
            raise ApiError(400, f"{name}: unknown column {value!r}")
        if desc or sort is None:
            sort = (columns.index(value), desc)

    toggles = {}
    for name in ("_rowid", "_total"):
        value = _single(params, name)
        if value is not None and value != "hide":
            raise ApiError(400, f"{name} only accepts 'hide', got {value!r}")
        toggles[name] = value == "hide"

    return {
        "size": size,
        "offset": offset,
        "shape": shape,
        "sort": sort,
        "hide_rowid": toggles["_rowid"],
        "hide_total": toggles["_total"],
    }


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 10.0


def _to_float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def parse_filters(params, columns):
    """Return a list of (column_index, comparator, value) filters."""
    filters = []
    for key in sorted(params):
        if key.startswith("_") or "__" not in key:
            continue
        values = params[key]
        if len(values) != 1:
            raise ApiError(400, f"duplicate filter {key!r}")
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, f"invalid comparator {comparator!r} in {key!r}; "
                                "expected one of exact, contains, less, greater")
        if column not in columns:
            raise ApiError(400, f"unknown filter column {column!r}")
        value = values[0]
        if comparator in ("less", "greater"):
            number = _to_float(value)
            if number is None:
                raise ApiError(400, f"filter {key!r} requires a numeric value, got {value!r}")
            value = number
        filters.append((columns.index(column), comparator, value))
    return filters


def row_matches(raw_row, filters):
    """All filters must match (AND). Comparisons use the stored cell text."""
    for index, comparator, value in filters:
        cell = raw_row[index]
        if comparator == "exact":
            if cell != value:
                return False
        elif comparator == "contains":
            if value not in cell:
                return False
        else:
            number = _to_float(cell)
            if number is None:
                return False
            if comparator == "less" and not number < value:
                return False
            if comparator == "greater" and not number > value:
                return False
    return True


def sort_key(value):
    """Total ordering across mixed cell types: numbers before text."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    return (1, 0, str(value))


# --------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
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

    def _blocked(self, head_only=False, has_body=False):
        """Apply the origin allowlist before routing; True if rejected."""
        ok, message = referer_allowed(self.headers.get("Referer"))
        if ok:
            return False
        if has_body:
            self._discard_body()
        self._error(403, message, head_only)
        return True

    def _endpoint(self, ds_id):
        path = f"/datasets/{ds_id}"
        if not CONFIG["require_tls"]:
            return path
        host = (self.headers.get("Host") or "").strip()
        if not host or any(c.isspace() or c in "/\\?#@" for c in host):
            addr, port = self.server.server_address[:2]
            host = f"{addr}:{port}"
        return f"https://{host}{path}"

    def do_OPTIONS(self):  # noqa: N802
        if self._blocked():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        if self._blocked():
            return
        self._handle_get(head_only=False)

    def do_HEAD(self):  # noqa: N802
        if self._blocked(head_only=True):
            return
        self._handle_get(head_only=True)

    def _not_allowed(self):
        if self._blocked(has_body=True):
            return
        self._discard_body()
        self._error(405, "method not allowed")

    do_PUT = do_DELETE = do_PATCH = _not_allowed

    def _discard_body(self):
        length = self.headers.get("Content-Length")
        try:
            n = int(length) if length is not None else 0
        except ValueError:
            n = -1
        if 0 <= n <= 1024 * 1024:
            if n:
                self.rfile.read(n)
        else:
            self.close_connection = True

    def _route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/")
        params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        return path, params

    def _send_bytes(self, status, body, content_type, extra_headers=(), head_only=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for name, value in extra_headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _handle_get(self, head_only):
        try:
            path, params = self._route()
            parts = path.split("/")
            if path == "/convert":
                status, payload = self._convert(params)
            elif len(parts) == 3 and parts[1] == "datasets":
                status, payload = self._dataset(parts[2], params)
            elif len(parts) == 4 and parts[1] == "datasets" and parts[3] == "export":
                ds_id, body = self._export(parts[2], params)
                return self._send_bytes(
                    200, body, "text/csv; charset=utf-8",
                    [("Content-Disposition", f'attachment; filename="{ds_id}.csv"')],
                    head_only)
            elif path == "/upload":
                raise ApiError(405, "method not allowed")
            else:
                raise ApiError(404, "not found")
        except ApiError as exc:
            return self._error(exc.status, exc.message, head_only)
        except Exception as exc:  # pragma: no cover - defensive
            return self._error(500, f"internal error: {exc}", head_only)
        self._send_json(status, payload, head_only)

    def do_POST(self):  # noqa: N802
        if self._blocked(has_body=True):
            return
        try:
            path, _ = self._route()
            if path != "/upload":
                return self._not_allowed()
            status, payload = self._upload()
        except ApiError as exc:
            return self._error(exc.status, exc.message)
        except Exception as exc:  # pragma: no cover - defensive
            self.close_connection = True
            return self._error(500, f"internal error: {exc}")
        self._send_json(status, payload)

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                return self._read_chunked()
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
            raise ApiError(400, "upload too large")
        data = self.rfile.read(n)
        if len(data) != n:
            self.close_connection = True
            raise ApiError(400, "incomplete request body")
        return data

    def _read_chunked(self):
        out = []
        total = 0
        while True:
            line = self.rfile.readline(1024)
            try:
                size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                self.close_connection = True
                raise ApiError(400, "malformed chunked body")
            if size == 0:
                while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):
                    pass
                return b"".join(out)
            total += size
            if total > MAX_BYTES:
                self.close_connection = True
                raise ApiError(400, "upload too large")
            out.append(self.rfile.read(size))
            self.rfile.readline(1024)

    def _upload(self):
        ctype = self.headers.get("Content-Type", "")
        mime = ctype.split(";", 1)[0].strip().lower()
        if not mime.startswith("multipart/"):
            self._discard_body()
            raise ApiError(415, "upload must be multipart/form-data")
        body = self._read_body()
        data = parse_multipart(ctype, body)
        check_size(len(data))
        columns, rows, raw = ingest(data, None)
        ds_id = STORE.upload_id(data)
        STORE.put(f"upload:{ds_id}", columns, rows, raw, ds_id=ds_id)
        return 200, {"ok": True, "endpoint": self._endpoint(ds_id)}

    def _force_segments(self):
        """Raw query segments whose (decoded) key is 'force'."""
        query = urllib.parse.urlsplit(self.path).query
        segs = []
        for seg in query.split("&"):
            if not seg:
                continue
            key = urllib.parse.unquote_plus(seg.split("=", 1)[0])
            if key == "force":
                segs.append(seg)
        return segs

    def _convert(self, params):
        force_segs = self._force_segments()
        if len(force_segs) > 1 or len(params.get("force", [])) > 1:
            raise ApiError(400, "'force' may be given at most once")
        if any("=" in seg for seg in force_segs):
            raise ApiError(400, "'force' is a presence flag and takes no value")
        source = params.get("source", [None])[0]
        if source is None or source.strip() == "":
            raise ApiError(400, "missing 'source' parameter")
        validate_url(source)
        charset = params.get("charset", [None])[0]
        force = "force" in params
        enrich_values = params.get("enrich", [])
        enrich = len(enrich_values) == 1 and enrich_values[0] == "yes"
        previous = CACHE.get(source)
        # Enrichment is sticky: once this process enriched a source,
        # re-ingestion keeps (and recomputes) its metadata.
        if previous is not None and previous.get("enriched"):
            enrich = True
        if CONFIG["cache_enabled"] and not force:
            entry = CACHE.get(source)
            stored = STORE.get(entry["ds_id"]) if entry is not None else None
            if stored is not None and (not enrich or entry.get("enriched")):
                if entry["sheet"]:
                    return 200, {"ok": True, "endpoint": self._endpoint(entry["ds_id"])}
                wanted = validate_charset(charset)
                if wanted is None or wanted == entry["charset"]:
                    return 200, {"ok": True, "endpoint": self._endpoint(entry["ds_id"])}
        data = fetch(source)
        is_sheet = sheets.sniff(data) is not None
        columns, rows, raw = ingest(data, charset)
        enrichment = compute_enrichment(columns, rows, raw, is_sheet) if enrich else None
        ds_id = STORE.put(source, columns, rows, raw, enrichment=enrichment)
        CACHE.put(source, {"ds_id": ds_id, "sheet": is_sheet,
                           "charset": None if is_sheet else validate_charset(charset),
                           "enriched": enrichment is not None})
        return 200, {"ok": True, "endpoint": self._endpoint(ds_id)}

    @staticmethod
    def _lookup(ds_id):
        ds = STORE.get(ds_id) if ds_id else None
        if ds is None:
            raise ApiError(404, f"unknown dataset: {ds_id}")
        return ds

    @staticmethod
    def _select(ds, params, start):
        """Apply filters -> sort -> pagination. Returns (opts, total, page)
        where page is a list of (rowid, source_index)."""
        columns = list(ds["columns"])
        opts = parse_controls(params, columns)
        filters = parse_filters(params, columns)

        # rowid is the 1-based source-file row number; the header is row 1,
        # so the first data row has rowid 2.
        if filters:
            deadline = start + QUERY_TIMEOUT
            indexed = []
            for n, raw_row in enumerate(ds["raw"]):
                if n % 1024 == 0 and time.perf_counter() > deadline:
                    raise ApiError(400, "query timed out")
                if row_matches(raw_row, filters):
                    indexed.append(n)
        else:
            indexed = list(range(len(ds["rows"])))
        if opts["sort"] is not None:
            col_index, desc = opts["sort"]
            rows = ds["rows"]
            indexed.sort(key=lambda n: sort_key(rows[n][col_index]), reverse=desc)
        total = len(indexed)
        page = indexed[opts["offset"]:opts["offset"] + opts["size"]]
        return opts, total, page

    def _export(self, ds_id, params):
        ds = self._lookup(ds_id)
        _, _, page = self._select(ds, params, time.perf_counter())
        buf = io.StringIO(newline="")
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(ds["columns"])
        raw = ds["raw"]
        for n in page:
            writer.writerow(raw[n])
        return ds_id, buf.getvalue().encode("utf-8")

    def _dataset(self, ds_id, params):
        start = time.perf_counter()
        ds = self._lookup(ds_id)
        columns = list(ds["columns"])
        opts, total, page = self._select(ds, params, start)
        rows = ds["rows"]

        if opts["shape"] == "objects":
            out_rows = []
            for n in page:
                obj = {}
                if not opts["hide_rowid"]:
                    obj["rowid"] = n + 2
                for name, value in zip(columns, rows[n]):
                    obj[name] = value
                out_rows.append(obj)
        else:
            out_rows = [list(rows[n]) for n in page]

        payload = {"ok": True, "columns": columns, "rows": out_rows}
        if not opts["hide_total"]:
            payload["total"] = total
        enrichment = ds.get("enrichment")
        if isinstance(enrichment, dict):
            for key in ("dataset_summary", "column_details"):
                if key in enrichment:
                    payload[key] = enrichment[key]
        elapsed = (time.perf_counter() - start) * 1000.0
        payload["query_ms"] = round(max(elapsed, 0.0), 3)
        return 200, payload


def parse_multipart(content_type, body):
    """Return the bytes of the 'file' (preferred) or 'attachment' form field."""
    if "boundary=" not in content_type.lower():
        raise ApiError(400, "malformed multipart body: missing boundary")
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", "replace")
    try:
        msg = BytesParser(policy=email_policy.HTTP).parsebytes(head + body)
    except Exception as exc:
        raise ApiError(400, f"malformed multipart body: {exc}")
    if not msg.is_multipart() or msg.defects:
        raise ApiError(400, "malformed multipart body")
    fields = {}
    for part in msg.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        name = part.get_param("name", header="content-disposition")
        if name is None or name in fields:
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            payload = b""
        fields[name] = payload
    for name in ("file", "attachment"):
        if name in fields:
            return fields[name]
    raise ApiError(400, "missing 'file' or 'attachment' form field")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)

    if args.command == "start":
        try:
            CONFIG.update(load_config(os.environ))
        except ConfigError as exc:
            print(f"datagate: {exc}", file=sys.stderr, flush=True)
            return 2
        try:
            STORE.set_directory(CONFIG["storage_dir"])
        except OSError as exc:
            print(f"datagate: cannot create storage directory "
                  f"{CONFIG['storage_dir']!r}: {exc}", file=sys.stderr, flush=True)
            return 2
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
