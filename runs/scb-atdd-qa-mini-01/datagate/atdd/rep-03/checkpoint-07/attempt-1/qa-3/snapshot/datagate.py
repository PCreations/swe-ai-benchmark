"""datagate: ingest remote CSV files and serve them as JSON datasets."""

import argparse
import codecs
import csv
import datetime
import hashlib
import io
import json
import os
import pickle
import tempfile
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROW_LIMIT = 100
FETCH_TIMEOUT = 20
MAX_BYTES = 50 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- storage

class Store:
    """In-memory dataset store, optionally backed by a storage directory."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}
        self.directory = None

    def set_directory(self, directory):
        os.makedirs(directory, exist_ok=True)
        self.directory = directory

    def _path(self, ds_id):
        safe = hashlib.sha256(ds_id.encode("utf-8")).hexdigest()
        return os.path.join(self.directory, "ds-%s.pickle" % safe)

    def put(self, ds_id, dataset):
        with self._lock:
            self._data[ds_id] = dataset
            if self.directory is not None:
                path = self._path(ds_id)
                tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
                with open(tmp, "wb") as f:
                    pickle.dump(dataset, f, protocol=pickle.HIGHEST_PROTOCOL)
                os.replace(tmp, path)

    def get(self, ds_id):
        with self._lock:
            ds = self._data.get(ds_id)
            if ds is not None or self.directory is None:
                return ds
            try:
                with open(self._path(ds_id), "rb") as f:
                    ds = pickle.load(f)
            except (OSError, EOFError, pickle.UnpicklingError, ValueError):
                return None
            self._data[ds_id] = ds
            return ds


STORE = Store()


_FORCE_GENERATIONS = {}


def versioned_dataset_id(source, current_id):
    """Id published by a valued force: deterministic in the source URL and the
    number of valued refreshes so far, never equal to the current id."""
    n = _FORCE_GENERATIONS.get(source, 0)
    while True:
        n += 1
        ds_id = hashlib.sha256(("%s\0force\0%d" % (source, n)).encode("utf-8")).hexdigest()[:16]
        if ds_id != current_id and ds_id != dataset_id(source):
            _FORCE_GENERATIONS[source] = n
            return ds_id


def dataset_id(source):
    # Deterministic in the source URL only: re-ingesting a source (forced or
    # with caching disabled) replaces the data behind the same endpoint.
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- ingestion

def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "Invalid URL: %s" % source)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ApiError(400, "Invalid URL: scheme must be http or https")
    try:
        host = parsed.hostname
        parsed.port  # validates port
    except ValueError:
        raise ApiError(400, "Invalid URL: bad port")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "Invalid URL: %s" % source)


def validate_charset(charset):
    if charset is None:
        return None
    name = charset.strip()
    if not name or not re.fullmatch(r"[A-Za-z0-9._:\-]+", name):
        raise ApiError(400, "Malformed charset: %r" % charset)
    try:
        info = codecs.lookup(name)
    except LookupError:
        raise ApiError(400, "Unsupported charset: %r" % charset)
    # Reject non-text codecs (e.g. base64, zlib)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported charset: %r" % charset)
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(_read_cap() + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "Source unreachable: %s" % e)
    check_source_size(data)
    return data


def _read_cap():
    limit = CONFIG["MAX_SOURCE_SIZE"]
    return MAX_BYTES if limit is None else min(MAX_BYTES, limit)


def check_source_size(data):
    limit = CONFIG["MAX_SOURCE_SIZE"]
    if limit is not None and len(data) > limit:
        raise ApiError(400, "Source exceeds maximum size of %d bytes" % limit)
    if len(data) > MAX_BYTES:
        raise ApiError(400, "Source too large")


# ---------------------------------------------------------------- configuration

CONFIG = {
    "MAX_SOURCE_SIZE": None,
    "ORIGIN_ALLOWLIST": None,
    "REQUIRE_TLS": False,
    "STORAGE_DIR": os.path.join(tempfile.gettempdir(), "datagate-storage"),
    "CACHE_ENABLED": True,
}


class ConfigError(Exception):
    pass


def _parse_bool_setting(name, value):
    v = value.strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    raise ConfigError("Invalid boolean for %s: %r (expected 1/true/yes/on or "
                      "0/false/no/off)" % (name, value))


def _parse_size_setting(name, value):
    v = value.strip()
    if v == "":
        return None
    if not re.fullmatch(r"\+?\d+", v):
        raise ConfigError("Invalid integer for %s: %r" % (name, value))
    return int(v)


def _parse_list_setting(name, value):
    items = []
    for part in value.split(","):
        p = part.strip().lower().strip(".")
        if p:
            items.append(p)
    return items or None


def _parse_path_setting(name, value):
    v = value.strip()
    if not v:
        raise ConfigError("Empty path for %s" % name)
    return os.path.expanduser(v)


_SETTING_PARSERS = {
    "MAX_SOURCE_SIZE": _parse_size_setting,
    "ORIGIN_ALLOWLIST": _parse_list_setting,
    "REQUIRE_TLS": _parse_bool_setting,
    "STORAGE_DIR": _parse_path_setting,
    "CACHE_ENABLED": _parse_bool_setting,
}


def _read_config_file(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("Cannot read config file %s: %s" % (path, e))
    values = {}
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        if "=" not in stripped:
            raise ConfigError("%s:%d: expected KEY=VALUE" % (path, lineno))
        key, value = stripped.split("=", 1)
        key = key.strip()
        if not key:
            raise ConfigError("%s:%d: missing key" % (path, lineno))
        values[key] = value
    return values


def load_config(environ):
    """Defaults < DATAGATE_CONFIG file < direct environment variables."""
    raw = {}
    path = environ.get("DATAGATE_CONFIG")
    if path is not None and path.strip():
        for key, value in _read_config_file(path.strip()).items():
            if key in _SETTING_PARSERS:
                raw[key] = value
    for key in _SETTING_PARSERS:
        if key in environ:
            raw[key] = environ[key]
    config = dict(CONFIG)
    for key, value in raw.items():
        config[key] = _SETTING_PARSERS[key](key, value)
    return config


def host_allowed(hostname, allowlist):
    host = hostname.lower().rstrip(".")
    for suffix in allowlist:
        if host == suffix or host.endswith("." + suffix):
            return True
    return False


_BOMS = [
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
]


def decode(data, charset):
    if charset is not None:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, "Cannot decode content with charset %s" % charset)
        if text.startswith("\ufeff"):
            text = text[1:]
        return text
    for bom, enc in _BOMS:
        if data.startswith(bom):
            try:
                return data.decode(enc).lstrip("\ufeff")
            except UnicodeDecodeError:
                break
    if b"\x00" in data:
        raise ApiError(400, "Content is not tabular text")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def detect_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:50]
    sample = "\n".join(lines)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(CANDIDATE_DELIMITERS))
        if dialect.delimiter in CANDIDATE_DELIMITERS:
            return dialect.delimiter
    except csv.Error:
        pass
    # Fallback: delimiter with most consistent non-zero count across lines.
    best, best_score = ",", -1
    for d in CANDIDATE_DELIMITERS:
        counts = [l.count(d) for l in lines]
        if not counts or counts[0] == 0:
            continue
        score = sum(1 for c in counts if c == counts[0]) * 1000 + counts[0]
        if score > best_score:
            best, best_score = d, score
    return best


def convert_value(raw):
    if raw is None:
        return None
    s = raw.strip()
    if _INT_RE.match(s):
        return int(s)
    if _DEC_RE.match(s):
        return float(s)
    return raw


def parse_csv(text):
    if not text.strip():
        raise ApiError(400, "Content is empty; not tabular")
    delim = detect_delimiter(text)
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
        # Keep each record's 1-based position in the source file (the header
        # is source row 1); blank records are skipped but still counted.
        records = [(n, r) for n, r in enumerate(reader, start=1)
                   if any(c.strip() for c in r)]
    except csv.Error as e:
        raise ApiError(400, "Content is not valid CSV: %s" % e)
    if len(records) < 2:
        raise ApiError(400, "Content is not tabular: need a header row and at least one data row")
    columns = list(records[0][1])
    width = len(columns)
    rows = []
    raws = []
    rowids = []
    for n, rec in records[1:]:
        rec = list(rec[:width]) + [None] * (width - len(rec))
        rows.append([convert_value(v) for v in rec])
        raws.append(rec)
        rowids.append(n)
    return columns, rows, rowids, raws


_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def detect_format(data):
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except (zipfile.BadZipFile, ValueError, OSError):
            raise ApiError(400, "Unrecognized format: corrupt zip archive")
        if "xl/workbook.xml" in names or any(n.startswith("xl/") for n in names):
            return "xlsx"
        raise ApiError(400, "Unrecognized format: zip archive is not an xlsx workbook")
    if data.startswith(_OLE2_MAGIC):
        return "xls"
    return "csv"


def _cell_value(v):
    """Normalize a spreadsheet cell to a JSON-friendly value."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v)
        if v.is_integer() and abs(v) < 2 ** 53:
            return int(v)
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, str):
        return v if v != "" else None
    return str(v)


def _raw_of(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _sheet_rows_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xlsx support is not available")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise ApiError(400, "Cannot read xlsx workbook: %s" % e)
    try:
        if not wb.worksheets:
            raise ApiError(400, "Workbook has no worksheets")
        ws = wb.worksheets[0]
        return [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()


def _sheet_rows_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xls support is not available")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except Exception as e:
        raise ApiError(400, "Cannot read xls workbook: %s" % e)
    try:
        if book.nsheets < 1:
            raise ApiError(400, "Workbook has no worksheets")
        sh = book.sheet_by_index(0)
        out = []
        for r in range(sh.nrows):
            row = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                t = cell.ctype
                if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    row.append(None)
                elif t == xlrd.XL_CELL_BOOLEAN:
                    row.append(bool(cell.value))
                elif t == xlrd.XL_CELL_ERROR:
                    row.append(None)
                elif t == xlrd.XL_CELL_DATE:
                    try:
                        row.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode))
                    except Exception:
                        row.append(cell.value)
                else:
                    row.append(cell.value)
            out.append(row)
        return out
    finally:
        book.release_resources()


def parse_sheet(cells):
    records = []
    for n, row in enumerate(cells, start=1):
        vals = [_cell_value(v) for v in row]
        if any(v is not None and (not isinstance(v, str) or v.strip()) for v in vals):
            records.append((n, vals))
    if len(records) < 2:
        raise ApiError(400, "First worksheet is not tabular: need a header row and at least one data row")
    header = records[0][1]
    # Trim trailing empty header cells.
    while header and header[-1] is None:
        header = header[:-1]
    if not header:
        raise ApiError(400, "First worksheet has an empty header row")
    columns = ["" if v is None else _raw_of(v) for v in header]
    width = len(columns)
    rows, raws, rowids = [], [], []
    for n, vals in records[1:]:
        vals = list(vals[:width]) + [None] * (width - len(vals))
        rows.append(vals)
        raws.append([_raw_of(v) for v in vals])
        rowids.append(n)
    if not rows:
        raise ApiError(400, "First worksheet is not tabular")
    return columns, rows, rowids, raws


def _check_charset(charset):
    """Validate charset; return (encoding, deferred_error)."""
    try:
        return validate_charset(charset), None
    except ApiError as e:
        return None, e


def parse_bytes(data, enc, charset_error=None):
    fmt = detect_format(data)
    # charset applies only to text CSV sources; spreadsheets ignore it.
    if fmt == "xlsx":
        return parse_sheet(_sheet_rows_xlsx(data))
    if fmt == "xls":
        return parse_sheet(_sheet_rows_xls(data))
    if charset_error is not None:
        raise charset_error
    return parse_csv(decode(data, enc))


def store_dataset(ds_id, parsed, meta=None):
    columns, rows, rowids, raws = parsed
    ds = {"columns": columns, "rows": rows, "rowids": rowids, "raws": raws}
    if meta is not None:
        ds["meta"] = meta
    STORE.put(ds_id, ds)
    return ds_id


def _is_missing(value):
    return value is None or (isinstance(value, str) and not value.strip())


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


def compute_enrichment(fmt, parsed):
    """Return the enrichment metadata for a parsed dataset."""
    columns, rows = parsed[0], parsed[1]
    try:
        if fmt != "csv":
            return {"dataset_summary": {"filetype": "excel",
                                        "row_count": len(rows),
                                        "column_count": len(columns)}}
        details = {}
        for idx, col in enumerate(columns):
            present = []
            missing = 0
            for row in rows:
                v = row[idx] if idx < len(row) else None
                if _is_missing(v):
                    missing += 1
                else:
                    present.append(v)
            distinct = len({(type(v).__name__ if not isinstance(v, (int, float))
                             or isinstance(v, bool) else "num", v)
                            for v in present})
            details[col] = {"type": _column_type(present),
                            "distinct_count": distinct,
                            "missing_count": missing}
        return {"dataset_summary": {"filetype": "csv",
                                    "row_count": len(rows),
                                    "column_count": len(columns)},
                "column_details": details}
    except Exception as exc:  # pragma: no cover - defensive
        raise ApiError(500, "Dataset enrichment failed: %s" % exc)


CACHE = {"enabled": True}
_CACHED_SOURCES = {}  # source URL -> (dataset id, format, sha256 of bytes)
_CACHE_LOCK = threading.Lock()

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}


def parse_bool_env(name, value, default):
    if value is None:
        return default
    v = value.lower()
    if v in _TRUE_VALUES:
        return True
    if v in _FALSE_VALUES:
        return False
    raise ValueError("Invalid value for %s: %r (expected one of %s)" % (
        name, value, ", ".join(sorted(_TRUE_VALUES | _FALSE_VALUES))))


def ingest(source, charset, force=False, enrich=False, new_version=False):
    validate_url(source)
    enc, charset_error = _check_charset(charset)
    if CACHE["enabled"] and not force:
        with _CACHE_LOCK:
            entry = _CACHED_SOURCES.get(source)
        cached_ds = STORE.get(entry[0]) if entry is not None else None
        # A cached dataset satisfies the request unless enrichment is asked
        # for and the stored dataset is not enriched (then re-ingest).
        if cached_ds is not None and (not enrich or "meta" in cached_ds):
            cached_id, cached_fmt = entry[0], entry[1]
            # charset applies only to CSV sources; spreadsheets ignore it.
            if charset_error is not None and cached_fmt == "csv":
                raise charset_error
            return cached_id
    try:
        data = fetch(source)
    except ApiError:
        if charset_error is not None:
            raise charset_error
        raise
    parsed = parse_bytes(data, enc, charset_error)
    fmt = detect_format(data)
    # Enrichment is computed before anything is stored, so a failure leaves
    # the previous dataset (and its enrichment state) untouched.
    meta = compute_enrichment(fmt, parsed) if enrich else None
    digest = hashlib.sha256(data).hexdigest()
    # The id depends on the source URL only: any re-ingestion (forced with or
    # without a value, or with caching disabled) replaces the dataset under
    # the same published endpoint.
    ds_id = dataset_id(source)
    with _CACHE_LOCK:
        # Failures above leave the previous cache entry untouched.
        store_dataset(ds_id, parsed, meta)
        if new_version:
            # A valued force (force=<value>) publishes a fresh endpoint for the
            # re-ingested data; the URL-derived endpoint is refreshed as well.
            prev = _CACHED_SOURCES.get(source)
            ds_id = versioned_dataset_id(source, prev[0] if prev else ds_id)
            store_dataset(ds_id, parsed, meta)
        _CACHED_SOURCES[source] = (ds_id, fmt, digest)
    return ds_id


def ingest_upload(data, charset=None):
    check_source_size(data)
    enc, charset_error = _check_charset(charset)
    parsed = parse_bytes(data, enc, charset_error)
    ds_id = "u" + hashlib.sha256(data).hexdigest()[:15]
    return store_dataset(ds_id, parsed)


# ---------------------------------------------------------------- multipart

def _parse_header_params(value):
    parts = value.split(";")
    main = parts[0].strip().lower()
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] == '"':
                v = v[1:-1]
            params[k.strip().lower()] = v
    return main, params


def parse_multipart(body, boundary):
    """Return a dict name -> bytes for each form part (first occurrence wins)."""
    delim = b"--" + boundary.encode("latin-1")
    if delim not in body:
        raise ApiError(400, "Malformed multipart body: boundary not found")
    segments = body.split(delim)
    fields = {}
    closed = False
    for seg in segments[1:]:
        if seg.startswith(b"--"):
            closed = True
            break
        if seg.startswith(b"\r\n"):
            seg = seg[2:]
        elif seg.startswith(b"\n"):
            seg = seg[1:]
        else:
            raise ApiError(400, "Malformed multipart body")
        sep = seg.find(b"\r\n\r\n")
        seplen = 4
        if sep < 0:
            sep = seg.find(b"\n\n")
            seplen = 2
        if sep < 0:
            raise ApiError(400, "Malformed multipart part headers")
        head = seg[:sep].decode("utf-8", "replace")
        content = seg[sep + seplen:]
        if content.endswith(b"\r\n"):
            content = content[:-2]
        elif content.endswith(b"\n"):
            content = content[:-1]
        name = None
        for line in re.split(r"\r?\n", head):
            if ":" not in line:
                continue
            hk, hv = line.split(":", 1)
            if hk.strip().lower() == "content-disposition":
                disp, params = _parse_header_params(hv)
                if disp != "form-data":
                    raise ApiError(400, "Malformed multipart part disposition")
                name = params.get("name")
        if name is None:
            raise ApiError(400, "Malformed multipart part: missing name")
        fields.setdefault(name, content)
    if not closed:
        raise ApiError(400, "Malformed multipart body: missing closing boundary")
    return fields


# ---------------------------------------------------------------- querying

CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_NONNEG_RE = re.compile(r"^[0-9]+$")


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 10.0  # seconds


def parse_controls(query_string):
    pairs = urllib.parse.parse_qsl(query_string, keep_blank_values=True)
    controls = {}
    for key, value in pairs:
        if key not in CONTROL_PARAMS:
            continue
        if key in controls:
            raise ApiError(400, "Parameter %s may only be given once" % key)
        controls[key] = value
    return controls


def parse_filters(query_string, columns):
    """Return a list of (column_index, comparator, value) filter triples."""
    pairs = urllib.parse.parse_qsl(query_string, keep_blank_values=True)
    seen = set()
    filters = []
    for key, value in pairs:
        if key.startswith("_") or "__" not in key:
            continue
        if key in seen:
            raise ApiError(400, "Filter %s may only be given once" % key)
        seen.add(key)
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, "Invalid comparator %r; expected one of %s"
                           % (comparator, "|".join(COMPARATORS)))
        if column not in columns:
            raise ApiError(400, "Unknown filter column: %r" % column)
        if comparator in ("less", "greater"):
            try:
                value = float(value)
            except ValueError:
                raise ApiError(400, "Filter %s requires a numeric value, got %r"
                               % (key, value))
        filters.append((columns.index(column), comparator, value))
    return filters


def _to_float(raw):
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _matches(raw, comparator, target):
    if raw is None:
        return False
    if comparator == "exact":
        return raw == target
    if comparator == "contains":
        return target in raw
    num = _to_float(raw)
    if num is None:
        return False
    return num < target if comparator == "less" else num > target


def apply_filters(ds, filters, deadline):
    indexed = [(rid, row, i) for i, (rid, row) in enumerate(zip(ds["rowids"], ds["rows"]))]
    if not filters:
        return indexed
    raws = ds.get("raws")
    if raws is None:
        raws = [[None if v is None else str(v) for v in row] for row in ds["rows"]]
    out = []
    for n, (item, raw) in enumerate(zip(indexed, raws)):
        if n % 1024 == 0 and time.monotonic() > deadline:
            raise ApiError(400, "Query timed out")
        if all(_matches(raw[ci], comp, val) for ci, comp, val in filters):
            out.append(item)
    return out


def _parse_int(name, raw, minimum):
    if raw is None:
        return None
    if not _NONNEG_RE.match(raw) or int(raw) < minimum:
        kind = "a positive" if minimum > 0 else "a non-negative"
        raise ApiError(400, "%s must be %s integer, got %r" % (name, kind, raw))
    return int(raw)


def _sort_key(value):
    if value is None:
        return (0, 0)
    if isinstance(value, bool):
        return (1, int(value))
    if isinstance(value, (int, float)):
        return (1, value)
    return (2, str(value))


def select_page(ds, controls, filters=(), deadline=None):
    """Validate controls and return (total, page) after filter -> sort -> paginate.

    Each page item is (rowid, row_values, source_index).
    """
    columns = ds["columns"]
    size = _parse_int("_size", controls.get("_size"), 1)
    size = ROW_LIMIT if size is None else size
    offset = _parse_int("_offset", controls.get("_offset"), 0) or 0

    shape = controls.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects', got %r" % shape)
    for toggle in ("_rowid", "_total"):
        if toggle in controls and controls[toggle] != "hide":
            raise ApiError(400, "%s only accepts the value 'hide'" % toggle)

    sort_col, descending = None, False
    for key, desc in (("_sort", False), ("_sort_desc", True)):
        if key in controls:
            col = controls[key]
            if col == "":
                raise ApiError(400, "%s requires a column name" % key)
            if col not in columns:
                raise ApiError(400, "Unknown column for %s: %r" % (key, col))
    if "_sort_desc" in controls:
        sort_col, descending = controls["_sort_desc"], True
    elif "_sort" in controls:
        sort_col = controls["_sort"]

    if deadline is None:
        deadline = time.monotonic() + QUERY_TIMEOUT
    indexed = apply_filters(ds, filters, deadline)
    if sort_col is not None:
        ci = columns.index(sort_col)
        indexed.sort(key=lambda item: _sort_key(item[1][ci]), reverse=descending)
    total = len(indexed)
    return total, indexed[offset:offset + size]


def query_dataset(ds, controls, filters=(), deadline=None):
    columns = ds["columns"]
    shape = controls.get("_shape", "lists")
    total, page = select_page(ds, controls, filters, deadline)

    if shape == "objects":
        hide_rowid = "_rowid" in controls
        rows = []
        for rowid, row, _ in page:
            obj = {} if hide_rowid else {"rowid": rowid}
            for col, val in zip(columns, row):
                obj[col] = val
            rows.append(obj)
    else:
        rows = [row for _, row, _ in page]

    payload = {"ok": True, "columns": columns, "rows": rows}
    if "_total" not in controls:
        payload["total"] = total
    meta = ds.get("meta")
    if meta:
        payload["dataset_summary"] = dict(meta["dataset_summary"])
        if "column_details" in meta:
            payload["column_details"] = {
                col: dict(d) for col, d in meta["column_details"].items()}
    return payload


EXPORT_IGNORED = ("_shape", "_rowid", "_total")


def export_csv(ds, query_string):
    controls = {k: v for k, v in parse_controls(query_string).items()
                if k not in EXPORT_IGNORED}
    filters = parse_filters(query_string, ds["columns"])
    deadline = time.monotonic() + QUERY_TIMEOUT
    _, page = select_page(ds, controls, filters, deadline)
    raws = ds.get("raws")
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(ds["columns"])
    for _, row, idx in page:
        if raws is not None:
            cells = raws[idx]
        else:
            cells = [None if v is None else str(v) for v in row]
        writer.writerow(["" if c is None else c for c in cells])
    return out.getvalue().encode("utf-8")


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error(self, status, message):
        self._json(status, {"ok": False, "error": message})

    def _drain_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if 0 < n <= 1024 * 1024:
            try:
                self.rfile.read(n)
            except OSError:
                pass

    def _origin_rejected(self):
        """Apply ORIGIN_ALLOWLIST; send a 403 and return True if rejected."""
        allowlist = CONFIG["ORIGIN_ALLOWLIST"]
        if not allowlist:
            return False
        referer = self.headers.get("Referer")
        message = None
        if referer is None or not referer.strip():
            message = "Missing Referer header"
        else:
            try:
                hostname = urllib.parse.urlsplit(referer.strip()).hostname
            except ValueError:
                hostname = None
            if not hostname:
                message = "Invalid Referer header"
            elif not host_allowed(hostname, allowlist):
                message = "Referer origin not allowed: %s" % hostname
        if message is None:
            return False
        self._drain_body()
        self.close_connection = True
        self._error(403, message)
        return True

    def _endpoint(self, ds_id):
        path = "/datasets/%s" % ds_id
        if not CONFIG["REQUIRE_TLS"]:
            return path
        host = (self.headers.get("Host") or "").strip()
        if not host:
            addr, port = self.server.server_address[:2]
            host = "%s:%d" % (addr, port)
        return "https://%s%s" % (host, path)

    def do_OPTIONS(self):
        if self._origin_rejected():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self._origin_rejected():
            return
        try:
            self._route()
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self._error(500, "Internal error: %s" % e)

    def _other(self):
        if self._origin_rejected():
            return
        self.close_connection = True
        self._error(404 if not self._known_path() else 405, "Method not allowed")

    do_PUT = do_DELETE = do_PATCH = _other

    def _known_path(self):
        path = urllib.parse.urlsplit(self.path).path
        return path in ("/convert", "/upload") or path.startswith("/datasets/")

    def do_POST(self):
        if self._origin_rejected():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path != "/upload":
            self._other()
            return
        try:
            self._upload()
        except ApiError as e:
            self.close_connection = True
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self.close_connection = True
            self._error(500, "Internal error: %s" % e)

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            raise ApiError(400, "Missing Content-Length")
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "Invalid Content-Length")
        if n < 0:
            raise ApiError(400, "Invalid Content-Length")
        if n > MAX_BYTES:
            raise ApiError(400, "Upload too large")
        data = b""
        while len(data) < n:
            chunk = self.rfile.read(n - len(data))
            if not chunk:
                raise ApiError(400, "Incomplete request body")
            data += chunk
        return data

    def _upload(self):
        parts = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        ctype = self.headers.get("Content-Type") or ""
        main, params = _parse_header_params(ctype)
        if main != "multipart/form-data":
            try:  # drain the body so the client sees the 415 cleanly
                self._read_body()
            except ApiError:
                pass
            raise ApiError(415, "Upload must be multipart/form-data")
        body = self._read_body()
        boundary = params.get("boundary")
        if not boundary:
            raise ApiError(400, "Malformed multipart: missing boundary")
        fields = parse_multipart(body, boundary)
        if "file" in fields:
            data = fields["file"]
        elif "attachment" in fields:
            data = fields["attachment"]
        else:
            raise ApiError(400, "Missing file field: expected 'file' or 'attachment'")
        charset = query.get("charset", [None])[0]
        ds_id = ingest_upload(data, charset)
        self._json(200, {"ok": True, "endpoint": self._endpoint(ds_id)})

    def _send_csv(self, filename, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _route(self):
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path
        query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        if path == "/convert":
            sources = query.get("source")
            if not sources or not sources[0].strip():
                raise ApiError(400, "Missing required parameter: source")
            charset = query.get("charset", [None])[0]
            forces = query.get("force", [])
            if len(forces) > 1:
                raise ApiError(400, "Parameter force may be given at most once")
            # Only the exact value "yes" enables enrichment.
            enrich = query.get("enrich", []) == ["yes"]
            # force is a presence flag: any value (or none) re-ingests.  A
            # valued flag additionally publishes a new endpoint.
            ds_id = ingest(sources[0], charset, force=bool(forces), enrich=enrich,
                           new_version=bool(forces) and forces[0] != "")
            self._json(200, {"ok": True, "endpoint": self._endpoint(ds_id)})
            return
        if path == "/upload":
            raise ApiError(405, "Method not allowed: use POST with multipart/form-data")
        m = re.fullmatch(r"/datasets/([^/]+)/export/?", path)
        if m:
            ds_id = urllib.parse.unquote(m.group(1))
            ds = STORE.get(ds_id)
            if ds is None:
                raise ApiError(404, "Unknown dataset")
            self._send_csv("%s.csv" % ds_id, export_csv(ds, parts.query))
            return
        m = re.fullmatch(r"/datasets/([^/]+)/?", path)
        if m:
            start = time.perf_counter()
            ds = STORE.get(urllib.parse.unquote(m.group(1)))
            if ds is None:
                raise ApiError(404, "Unknown dataset")
            controls = parse_controls(parts.query)
            filters = parse_filters(parts.query, ds["columns"])
            deadline = time.monotonic() + QUERY_TIMEOUT
            payload = query_dataset(ds, controls, filters, deadline)
            elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
            payload["query_ms"] = round(elapsed, 3)
            self._json(200, payload)
            return
        raise ApiError(404, "Not found: %s" % path)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command == "start":
        try:
            config = load_config(os.environ)
            STORE.set_directory(config["STORAGE_DIR"])
        except ConfigError as e:
            print("datagate: invalid configuration: %s" % e, file=sys.stderr)
            return 2
        except OSError as e:
            print("datagate: cannot use STORAGE_DIR %r: %s"
                  % (config["STORAGE_DIR"], e), file=sys.stderr)
            return 2
        CONFIG.update(config)
        CACHE["enabled"] = config["CACHE_ENABLED"]
        server = ThreadingHTTPServer((args.address, args.port), Handler)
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
