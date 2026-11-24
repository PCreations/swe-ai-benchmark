"""datagate: fetch remote CSV files and expose them as JSON datasets."""
import argparse
import codecs
import csv
import datetime
import hashlib
import io
import json
import math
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

ROW_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 50 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]
SNIFF_LINES = 50

_INT_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)$")
_DEC_RE = re.compile(r"^[+-]?([0-9]+\.[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?$")
_CHARSET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]*$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ----------------------------------------------------------------- storage

_DATASET_ID_RE = re.compile(r"\A[A-Za-z0-9]{1,64}\Z")


class Store:
    """Datasets kept in memory and, when a directory is given, persisted as
    one JSON file per dataset so they survive restarts."""

    def __init__(self, directory=None):
        self._lock = threading.Lock()
        self._data = {}
        self._meta = {}
        self.directory = directory

    def _path(self, dataset_id):
        if self.directory is None or not _DATASET_ID_RE.match(dataset_id):
            return None
        return os.path.join(self.directory, dataset_id + ".json")

    def put(self, dataset_id, columns, rows, raw_rows, meta=None):
        """Store a dataset; ``meta`` is the enrichment metadata (or None for
        a non-enriched dataset, which also clears any earlier metadata)."""
        entry = (list(columns), [list(r) for r in rows], [list(r) for r in raw_rows])
        with self._lock:
            path = self._path(dataset_id)
            if path is not None:
                doc = {"columns": entry[0], "rows": entry[1], "raw_rows": entry[2]}
                if meta is not None:
                    doc["meta"] = meta
                tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(doc, fh)
                os.replace(tmp, path)
            self._data[dataset_id] = entry
            if meta is None:
                self._meta.pop(dataset_id, None)
            else:
                self._meta[dataset_id] = meta

    def get_meta(self, dataset_id):
        """Return the enrichment metadata of a stored dataset, or None."""
        if self.get(dataset_id) is None:
            return None
        with self._lock:
            return self._meta.get(dataset_id)

    def get(self, dataset_id):
        with self._lock:
            entry = self._data.get(dataset_id)
            if entry is not None:
                return entry
            path = self._path(dataset_id)
            if path is None or not os.path.isfile(path):
                return None
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    doc = json.load(fh)
                entry = (doc["columns"], doc["rows"], doc["raw_rows"])
                meta = doc.get("meta")
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                return None
            self._data[dataset_id] = entry
            if isinstance(meta, dict):
                self._meta[dataset_id] = meta
            return entry


def dataset_id_for(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# ----------------------------------------------------------------- parsing

def validate_source(source):
    if source is None or source.strip() == "":
        raise ApiError(400, "missing required parameter 'source'")
    try:
        parts = urllib.parse.urlsplit(source)
        hostname = parts.hostname
        parts.port  # raises ValueError for bad ports
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parts.scheme.lower() not in ("http", "https") or not hostname:
        raise ApiError(400, "invalid source URL: must be an absolute http(s) URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


def validate_charset(charset):
    if not _CHARSET_RE.match(charset):
        raise ApiError(400, "malformed charset '%s'" % charset)
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "unsupported charset '%s'" % charset)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "unsupported charset '%s'" % charset)
    try:
        b"a".decode(info.name)
    except Exception:
        raise ApiError(400, "unsupported charset '%s'" % charset)
    return info.name


def decode_bytes(data, charset=None):
    if charset is not None:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, "content cannot be decoded as '%s'" % charset)
        if text.startswith("\ufeff"):
            text = text[1:]
        return text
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
                text = data.decode(enc)
            except UnicodeDecodeError:
                break
            return text.lstrip("\ufeff")
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")  # pragma: no cover - latin-1 never fails


def _records(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    out = []
    for rec in reader:
        if not rec or all(f.strip() == "" for f in rec):
            continue
        out.append(rec)
    return out


def sniff_delimiter(text):
    sample_lines = []
    for line in text.splitlines():
        if line.strip():
            sample_lines.append(line)
        if len(sample_lines) >= SNIFF_LINES:
            break
    sample = "\n".join(sample_lines)
    best = None
    best_score = None
    for index, delim in enumerate(CANDIDATE_DELIMITERS):
        try:
            recs = _records(sample, delim)
        except csv.Error:
            continue
        if not recs:
            continue
        width = len(recs[0])
        if width < 2:
            continue
        consistent = sum(1 for r in recs if len(r) == width)
        score = (consistent, width, -index)
        if best_score is None or score > best_score:
            best_score = score
            best = delim
    return best or ","


def infer_value(raw):
    value = raw.strip()
    if value == "":
        return None
    if _INT_RE.match(value):
        return int(value)
    if _DEC_RE.match(value):
        number = float(value)
        if math.isfinite(number):
            return number
    return raw


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "content is not tabular (binary data)")
    if text.strip() == "":
        raise ApiError(400, "content is not tabular (empty)")
    delimiter = sniff_delimiter(text)
    try:
        records = _records(text, delimiter)
    except csv.Error as exc:
        raise ApiError(400, "content is not tabular: %s" % exc)
    if len(records) < 2:
        raise ApiError(400, "content is not tabular: a header row and at least one data row are required")
    # Header cells are kept verbatim (no whitespace trimming).
    columns = list(records[0])
    width = len(columns)
    rows = []
    raw_rows = []
    for rec in records[1:]:
        raw = list(rec[:width])
        if len(raw) < width:
            raw.extend([""] * (width - len(raw)))
        rows.append([infer_value(v) for v in raw])
        raw_rows.append(raw)
    return columns, rows, raw_rows


XLSX_MAGIC = b"PK\x03\x04"
XLS_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _cell_to_values(value):
    """Return (typed value, raw string) for a spreadsheet cell value."""
    if value is None:
        return None, ""
    if isinstance(value, bool):
        return value, "true" if value else "false"
    if isinstance(value, int):
        return value, str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None, ""
        if value.is_integer() and abs(value) < 2 ** 53:
            return int(value), str(int(value))
        return value, repr(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        text = value.isoformat()
        return text, text
    text = str(value)
    if text == "":
        return None, ""
    return text, text


def _table_from_grid(grid):
    """Build (columns, rows, raw_rows) from a list of cell-value lists."""
    converted = []
    for rec in grid:
        cells = [_cell_to_values(v) for v in rec]
        if all(raw.strip() == "" for _, raw in cells):
            continue
        converted.append(cells)
    if len(converted) < 2:
        raise ApiError(400, "first worksheet is not tabular: a header row and "
                            "at least one data row are required")
    header = converted[0]
    while header and header[-1][1] == "":
        header = header[:-1]
    if not header:
        raise ApiError(400, "first worksheet is not tabular: empty header")
    columns = [raw for _, raw in header]
    width = len(columns)
    rows, raw_rows = [], []
    for cells in converted[1:]:
        cells = list(cells[:width])
        cells.extend([(None, "")] * (width - len(cells)))
        rows.append([v for v, _ in cells])
        raw_rows.append([r for _, r in cells])
    return columns, rows, raw_rows


def parse_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xlsx support is not available")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            if not wb.worksheets:
                raise ApiError(400, "workbook has no worksheets")
            ws = wb.worksheets[0]
            grid = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    except ApiError:
        raise
    except Exception as exc:
        raise ApiError(400, "unrecognized or corrupt spreadsheet: %s" % exc)
    return _table_from_grid(grid)


def parse_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xls support is not available")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
        if book.nsheets < 1:
            raise ApiError(400, "workbook has no worksheets")
        sheet = book.sheet_by_index(0)
        grid = []
        for r in range(sheet.nrows):
            rec = []
            for c in range(sheet.ncols):
                cell = sheet.cell(r, c)
                if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK,
                                  xlrd.XL_CELL_ERROR):
                    rec.append(None)
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    rec.append(bool(cell.value))
                elif cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        rec.append(xlrd.xldate.xldate_as_datetime(
                            cell.value, book.datemode))
                    except Exception:
                        rec.append(cell.value)
                else:
                    rec.append(cell.value)
            grid.append(rec)
    except ApiError:
        raise
    except Exception as exc:
        raise ApiError(400, "unrecognized or corrupt spreadsheet: %s" % exc)
    return _table_from_grid(grid)


def is_spreadsheet(data):
    return data.startswith(XLSX_MAGIC) or data.startswith(XLS_MAGIC)


def parse_content(data, charset=None):
    """Detect the format of raw bytes and return (columns, rows, raw_rows)."""
    if data.startswith(XLSX_MAGIC):
        return parse_xlsx(data)
    if data.startswith(XLS_MAGIC):
        return parse_xls(data)
    return parse_csv(decode_bytes(data, charset))


def _column_type(values):
    kinds = set()
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "text"
        kinds.add("integer" if isinstance(value, int) else "float")
    if not kinds:
        return "text"
    if len(kinds) == 1:
        return kinds.pop()
    return "number"


def compute_metadata(columns, rows, spreadsheet):
    """Enrichment metadata for a freshly ingested dataset."""
    summary = {
        "filetype": "excel" if spreadsheet else "csv",
        "row_count": len(rows),
        "column_count": len(columns),
    }
    meta = {"dataset_summary": summary}
    if spreadsheet:
        return meta
    details = {}
    for ci, name in enumerate(columns):
        values = [row[ci] for row in rows if ci < len(row)]
        present = [v for v in values if v is not None]
        distinct = set()
        for v in present:
            distinct.add((type(v).__name__ == "str", v))
        details[name] = {
            "type": _column_type(present),
            "distinct_count": len(distinct),
            "missing_count": len(values) - len(present),
        }
    meta["column_details"] = details
    return meta


def check_size(data, limit):
    if limit is not None and len(data) > limit:
        raise ApiError(400, "source exceeds maximum size of %d bytes" % limit)


def fetch(source, limit=None):
    cap = MAX_BYTES if limit is None else min(MAX_BYTES, limit)
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    host = (urllib.parse.urlsplit(source).hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.startswith("127."):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = urllib.request.build_opener()
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(cap + 1)
    except urllib.error.HTTPError as exc:
        raise ApiError(404, "remote source returned HTTP %d" % exc.code)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    except Exception as exc:
        raise ApiError(404, "source unreachable: %s" % exc)
    check_size(data, limit)
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source too large")
    return data


# ----------------------------------------------------------------- controls

CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_UINT_RE = re.compile(r"\A[0-9]+\Z")


def _parse_uint(name, raw, minimum):
    if not _UINT_RE.match(raw) or int(raw) < minimum:
        kind = "a positive" if minimum > 0 else "a non-negative"
        raise ApiError(400, "'%s' must be %s integer" % (name, kind))
    return int(raw)


def parse_controls(pairs):
    seen = {}
    for key, value in pairs:
        if key in CONTROL_PARAMS:
            if key in seen:
                raise ApiError(400, "parameter '%s' may only be given once" % key)
            seen[key] = value
    controls = {"size": ROW_LIMIT, "offset": 0, "shape": "lists",
                "sort": (None, False), "hide_rowid": False, "hide_total": False}
    if "_size" in seen:
        controls["size"] = _parse_uint("_size", seen["_size"], 1)
    if "_offset" in seen:
        controls["offset"] = _parse_uint("_offset", seen["_offset"], 0)
    if "_shape" in seen:
        if seen["_shape"] not in ("lists", "objects"):
            raise ApiError(400, "'_shape' must be 'lists' or 'objects'")
        controls["shape"] = seen["_shape"]
    for key, flag in (("_rowid", "hide_rowid"), ("_total", "hide_total")):
        if key in seen:
            if seen[key] != "hide":
                raise ApiError(400, "'%s' only accepts the value 'hide'" % key)
            controls[flag] = True
    for key in ("_sort", "_sort_desc"):
        if key in seen and seen[key] == "":
            raise ApiError(400, "'%s' requires a column name" % key)
    if "_sort_desc" in seen:
        controls["sort"] = (seen["_sort_desc"], True)
    elif "_sort" in seen:
        controls["sort"] = (seen["_sort"], False)
    return controls


QUERY_TIMEOUT = 10.0
COMPARATORS = ("exact", "contains", "less", "greater")


def parse_filters(pairs):
    """Return a list of (column, comparator, target) from query pairs.

    Filters look like ``<column>__<comparator>=<value>``; names starting with
    ``_`` are control params and names without ``__`` are ignored.
    """
    filters = []
    seen = set()
    for key, value in pairs:
        if key.startswith("_") or "__" not in key:
            continue
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, "invalid comparator '%s' in filter '%s' "
                           "(expected exact, contains, less or greater)"
                           % (comparator, key))
        if key in seen:
            raise ApiError(400, "filter '%s' may only be given once" % key)
        seen.add(key)
        target = value
        if comparator in ("less", "greater"):
            target = _to_float(value)
            if target is None:
                raise ApiError(400, "filter '%s' requires a numeric value, got '%s'"
                               % (key, value))
        filters.append((column, comparator, target))
    return filters


def _to_float(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def apply_filters(columns, rows, raw_rows, filters, deadline):
    """Return [(rowid, row)] for rows matching every filter (ANDed)."""
    compiled = []
    for column, comparator, target in filters:
        if column not in columns:
            raise ApiError(400, "unknown filter column '%s'" % column)
        compiled.append((columns.index(column), comparator, target))
    out = []
    for n, (row, raw) in enumerate(zip(rows, raw_rows)):
        if n % 1000 == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "query timed out")
        for ci, comparator, target in compiled:
            if comparator == "exact":
                if raw[ci] != target:
                    break
            elif comparator == "contains":
                if target not in raw[ci]:
                    break
            else:
                number = _to_float(row[ci])
                if number is None:
                    break
                if comparator == "less" and not number < target:
                    break
                if comparator == "greater" and not number > target:
                    break
        else:
            out.append((n + 2, row))
    return out


def sort_key(value):
    """Total ordering over mixed cell values: numbers < text < null."""
    if value is None:
        return (2, 0, "")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    return (1, 0, str(value))


# ----------------------------------------------------------------- HTTP

_TRUE_VALUES = ("1", "true", "yes", "on")
_FALSE_VALUES = ("0", "false", "no", "off")


def parse_bool_env(name, value, default):
    """Strict, case-insensitive boolean parsing for environment settings."""
    if value is None:
        return default
    lowered = value.strip().lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    raise ValueError("invalid value for %s: %r (expected one of %s)"
                     % (name, value, ", ".join(_TRUE_VALUES + _FALSE_VALUES)))


CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS",
               "STORAGE_DIR", "CACHE_ENABLED")


class ConfigError(Exception):
    pass


def read_config_file(path):
    """Parse ``KEY=VALUE`` lines; blank lines and ``#`` comments are ignored."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError("cannot read config file %r: %s" % (path, exc))
    values = {}
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            raise ConfigError("%s:%d: expected KEY=VALUE" % (path, number))
        key, value = stripped.split("=", 1)
        key = key.strip()
        if not key:
            raise ConfigError("%s:%d: empty key" % (path, number))
        values[key] = value.strip()
    return values


def _parse_size(value):
    text = value.strip()
    if not re.match(r"\A[0-9]+\Z", text):
        raise ConfigError("invalid value for MAX_SOURCE_SIZE: %r "
                          "(expected a non-negative integer)" % value)
    return int(text)


def _parse_allowlist(value):
    suffixes = []
    for item in value.split(","):
        item = item.strip().lower().strip(".")
        if item:
            suffixes.append(item)
    return suffixes or None


class Config:
    def __init__(self, max_source_size=None, origin_allowlist=None,
                 require_tls=False, storage_dir=None, cache_enabled=True):
        self.max_source_size = max_source_size
        self.origin_allowlist = origin_allowlist
        self.require_tls = require_tls
        self.storage_dir = storage_dir
        self.cache_enabled = cache_enabled

    @classmethod
    def load(cls, environ):
        raw = {}
        path = environ.get("DATAGATE_CONFIG")
        if path is not None and path.strip() != "":
            raw.update(read_config_file(path))
        for key in CONFIG_KEYS:
            if key in environ:
                raw[key] = environ[key]
        cfg = cls()
        try:
            if "MAX_SOURCE_SIZE" in raw:
                cfg.max_source_size = _parse_size(raw["MAX_SOURCE_SIZE"])
            if "ORIGIN_ALLOWLIST" in raw:
                cfg.origin_allowlist = _parse_allowlist(raw["ORIGIN_ALLOWLIST"])
            cfg.require_tls = parse_bool_env("REQUIRE_TLS", raw.get("REQUIRE_TLS"), False)
            cfg.cache_enabled = parse_bool_env("CACHE_ENABLED", raw.get("CACHE_ENABLED"), True)
        except ValueError as exc:
            raise ConfigError(str(exc))
        storage = raw.get("STORAGE_DIR", "").strip()
        cfg.storage_dir = storage or None
        return cfg


def host_allowed(host, suffixes):
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return False
    return any(host == s or host.endswith("." + s) for s in suffixes)


def check_referer(referer, suffixes):
    if not suffixes:
        return
    if referer is None or referer.strip() == "":
        raise ApiError(403, "missing Referer header")
    try:
        host = urllib.parse.urlsplit(referer.strip()).hostname
    except ValueError:
        host = None
    if not host_allowed(host, suffixes):
        raise ApiError(403, "referer origin not allowed")


class App:
    def __init__(self, cache_enabled=True, config=None, store=None):
        if config is None:
            config = Config(cache_enabled=cache_enabled)
        self.config = config
        self.store = store if store is not None else Store()
        self.cache_enabled = config.cache_enabled
        self.max_source_size = config.max_source_size
        self.require_tls = config.require_tls
        # source URL -> (dataset id, is spreadsheet)
        self._cache = {}
        self._cache_lock = threading.Lock()

    def endpoint(self, dataset_id, host=None):
        path = "/datasets/%s" % dataset_id
        if self.require_tls and host:
            return "https://%s%s" % (host, path)
        return path

    def convert(self, params, force=False, host=None, force_value="", enrich=False):
        """``force`` (a presence flag, any value) re-ingests the source.

        A bare/empty ``force`` replaces the cached dataset in place under the
        source's deterministic id.  A valued ``force`` (cache enabled, whether
        or not this instance ingested the source before) publishes the refresh under a new, deterministic endpoint (the
        dataset behind the original endpoint is left untouched); that new response is what later cached requests return."""
        source = params.get("source")
        validate_source(source)
        charset = params.get("charset")
        if self.cache_enabled and not force:
            with self._cache_lock:
                cached = self._cache.get(source)
            if (cached is not None and self.store.get(cached[0]) is not None
                    and (not enrich or self.store.get_meta(cached[0]) is not None)):
                dataset_id, spreadsheet = cached[0], cached[1]
                if charset is not None and not spreadsheet:
                    validate_charset(charset)
                return 200, {"ok": True, "endpoint": self.endpoint(dataset_id, host)}
        charset_error = None
        if charset is not None:
            try:
                charset = validate_charset(charset)
            except ApiError as exc:
                charset_error = exc
        try:
            data = fetch(source, self.max_source_size)
        except ApiError:
            # Without the bytes we cannot know the format; keep reporting an
            # invalid charset first, as before.
            if charset_error is not None:
                raise charset_error
            raise
        spreadsheet = is_spreadsheet(data)
        if spreadsheet:
            # ``charset`` applies only to text CSV sources.
            charset = None
        elif charset_error is not None:
            raise charset_error
        columns, rows, raw_rows = parse_content(data, charset)
        meta = None
        if enrich:
            try:
                meta = compute_metadata(columns, rows, spreadsheet)
            except Exception as exc:
                raise ApiError(500, "dataset enrichment failed: %s" % exc)
        # The id is derived from the source only; a forced refresh replaces
        # the dataset in place under the same endpoint.
        base_id = dataset_id_for(source)
        digest = hashlib.sha256(
            data + b"\x00" + (charset or "").encode("ascii", "replace")).hexdigest()
        dataset_id = base_id
        if self.cache_enabled and force and force_value:
            with self._cache_lock:
                prior = self._cache.get(source)
            if prior is None:
                # Not in the in-memory cache (never ingested by this instance,
                # or persisted before a restart): the dataset it supersedes is
                # the one under the source's deterministic id.
                prior = (base_id,)
            if prior is not None:
                # A valued force always publishes the refresh under a new,
                # deterministic endpoint derived from the source, the
                # re-ingested content and the endpoint it supersedes.
                salt = 0
                while dataset_id in (base_id, prior[0]):
                    dataset_id = dataset_id_for(
                        "%s\x00%s\x00%s\x00%d" % (source, digest, prior[0], salt))
                    salt += 1
        # A valued force publishes the refresh under its new endpoint only;
        # the dataset behind the previously returned endpoint is left as it
        # was published.
        self.store.put(dataset_id, columns, rows, raw_rows, meta)
        if self.cache_enabled:
            with self._cache_lock:
                self._cache[source] = (dataset_id, spreadsheet, digest)
        return 200, {"ok": True, "endpoint": self.endpoint(dataset_id, host)}

    def upload(self, content_type, body, host=None):
        data = extract_upload(content_type, body)
        check_size(data, self.max_source_size)
        columns, rows, raw_rows = parse_content(data)
        dataset_id = "u" + hashlib.sha256(data).hexdigest()[:15]
        self.store.put(dataset_id, columns, rows, raw_rows)
        return 200, {"ok": True, "endpoint": self.endpoint(dataset_id, host)}

    def query(self, dataset_id, pairs, start):
        """Filter -> sort -> paginate; returns (columns, controls, total, page).

        ``page`` is a list of (rowid, typed row, raw row).
        """
        controls = parse_controls(pairs)
        filters = parse_filters(pairs)
        entry = self.store.get(dataset_id)
        if entry is None:
            raise ApiError(404, "dataset '%s' not found" % dataset_id)
        columns, rows, raw_rows = entry
        # rowid is the 1-based source-file row number; the header is row 1,
        # so the first data row is row 2.
        indexed = apply_filters(columns, rows, raw_rows, filters,
                                start + QUERY_TIMEOUT)
        sort_col, descending = controls["sort"]
        if sort_col is not None:
            if sort_col not in columns:
                raise ApiError(400, "unknown sort column '%s'" % sort_col)
            ci = columns.index(sort_col)
            indexed = sorted(indexed, key=lambda item: sort_key(item[1][ci]),
                             reverse=descending)
        total = len(indexed)
        offset, size = controls["offset"], controls["size"]
        page = [(rowid, row, raw_rows[rowid - 2])
                for rowid, row in indexed[offset:offset + size]]
        return columns, controls, total, page

    def dataset(self, dataset_id, pairs=()):
        start = time.perf_counter()
        columns, controls, total, page = self.query(dataset_id, pairs, start)
        if controls["shape"] == "objects":
            out_rows = []
            for rowid, row, _ in page:
                obj = {}
                if not controls["hide_rowid"]:
                    obj["rowid"] = rowid
                for name, value in zip(columns, row):
                    obj[name] = value
                out_rows.append(obj)
        else:
            out_rows = [list(row) for _, row, _ in page]
        payload = {
            "ok": True,
            "columns": list(columns),
            "rows": out_rows,
        }
        if not controls["hide_total"]:
            payload["total"] = total
        meta = self.store.get_meta(dataset_id)
        if meta is not None:
            for key in ("dataset_summary", "column_details"):
                if key in meta:
                    payload[key] = meta[key]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        payload["query_ms"] = round(elapsed, 3)
        return 200, payload

    def export(self, dataset_id, pairs=()):
        columns, _, _, page = self.query(dataset_id, pairs, time.perf_counter())
        buf = io.StringIO(newline="")
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(columns)
        for _, _, raw in page:
            writer.writerow(raw)
        headers = {
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": 'attachment; filename="%s.csv"' % dataset_id,
        }
        return 200, RawBody(buf.getvalue().encode("utf-8"), headers)

    def handle_get(self, raw_path, host=None):
        parts = urllib.parse.urlsplit(raw_path)
        path = parts.path
        pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if path == "/convert":
            params = {}
            for key, value in pairs:
                params.setdefault(key, value)
            force_count = sum(1 for key, _ in pairs if key == "force")
            if force_count > 1:
                raise ApiError(400, "parameter 'force' may only be given once")
            force_value = next((v for k, v in pairs if k == "force"), "")
            # Only a single, exact ``enrich=yes`` enables enrichment; repeated
            # or other values keep it off.
            enrich_values = [v for k, v in pairs if k == "enrich"]
            return self.convert(params, force=force_count == 1, host=host,
                                force_value=force_value.strip(),
                                enrich=enrich_values == ["yes"])
        match = re.match(r"^/datasets/([^/]+)/export/?$", path)
        if match:
            return self.export(urllib.parse.unquote(match.group(1)), pairs)
        match = re.match(r"^/datasets/([^/]+)/?$", path)
        if match:
            return self.dataset(urllib.parse.unquote(match.group(1)), pairs)
        raise ApiError(404, "route not found: %s" % path)


class RawBody:
    def __init__(self, body, headers):
        self.body = body
        self.headers = headers


UPLOAD_FIELDS = ("file", "attachment")


def _header_params(value):
    """Split a header value like 'type; a=b; c="d"' into (type, {a: b})."""
    pieces = value.split(";")
    main = pieces[0].strip().lower()
    params = {}
    for piece in pieces[1:]:
        if "=" not in piece:
            continue
        key, val = piece.split("=", 1)
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] == '"':
            val = val[1:-1].replace('\\"', '"')
        params[key.strip().lower()] = val
    return main, params


def parse_multipart(body, boundary):
    """Return a list of (field name, data bytes) from a multipart body."""
    delim = b"--" + boundary.encode("latin-1")
    if not body.startswith(delim):
        index = body.find(b"\r\n" + delim)
        if index < 0:
            index = body.find(b"\n" + delim)
        if index < 0:
            raise ApiError(400, "malformed multipart body")
        body = body[body.index(delim, index):]
    segments = body.split(delim)
    parts = []
    closed = False
    for segment in segments[1:]:
        if segment.startswith(b"--"):
            closed = True
            break
        if segment.startswith(b"\r\n"):
            segment = segment[2:]
        elif segment.startswith(b"\n"):
            segment = segment[1:]
        else:
            raise ApiError(400, "malformed multipart body")
        sep = segment.find(b"\r\n\r\n")
        sep_len = 4
        if sep < 0:
            sep = segment.find(b"\n\n")
            sep_len = 2
        if sep < 0:
            raise ApiError(400, "malformed multipart part")
        head = segment[:sep].decode("utf-8", "replace")
        data = segment[sep + sep_len:]
        if data.endswith(b"\r\n"):
            data = data[:-2]
        elif data.endswith(b"\n"):
            data = data[:-1]
        name = None
        for line in re.split(r"\r?\n", head):
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            if key.strip().lower() == "content-disposition":
                kind, params = _header_params(value)
                if kind == "form-data":
                    name = params.get("name")
        parts.append((name, data))
    if not closed:
        raise ApiError(400, "malformed multipart body: missing closing boundary")
    return parts


def extract_upload(content_type, body):
    if not content_type:
        raise ApiError(415, "upload must be multipart/form-data")
    kind, params = _header_params(content_type)
    if kind != "multipart/form-data":
        raise ApiError(415, "upload must be multipart/form-data")
    boundary = params.get("boundary")
    if not boundary:
        raise ApiError(400, "malformed multipart request: missing boundary")
    parts = parse_multipart(body, boundary)
    found = {}
    for name, data in parts:
        if name in UPLOAD_FIELDS and name not in found:
            found[name] = data
    for field in UPLOAD_FIELDS:
        if field in found:
            return found[field]
    raise ApiError(400, "missing file field: expected 'file' or 'attachment'")


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "datagate/1.0"

        def log_message(self, *args):
            pass

        def _cors(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.send_header("Access-Control-Max-Age", "86400")

        def _send(self, status, payload):
            if isinstance(payload, RawBody):
                body = payload.body
                headers = dict(payload.headers)
            else:
                body = json.dumps(payload).encode("utf-8")
                headers = {"Content-Type": "application/json; charset=utf-8"}
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _dispatch(self, func):
            try:
                status, payload = func()
            except ApiError as exc:
                status, payload = exc.status, {"ok": False, "error": exc.message}
            except Exception as exc:  # pragma: no cover
                status, payload = 500, {"ok": False, "error": "internal error: %s" % exc}
            self._send(status, payload)

        def _read_body(self):
            length = self.headers.get("Content-Length")
            if length is None:
                if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                    return self._read_chunked()
                return b""
            try:
                length = int(length)
            except ValueError:
                self.close_connection = True
                raise ApiError(400, "invalid Content-Length")
            if length < 0:
                self.close_connection = True
                raise ApiError(400, "invalid Content-Length")
            if length > MAX_BYTES:
                self.close_connection = True
                raise ApiError(413, "upload too large")
            return self.rfile.read(length)

        def _read_chunked(self):
            out = bytearray()
            while True:
                line = self.rfile.readline(65537)
                try:
                    size = int(line.split(b";")[0].strip(), 16)
                except ValueError:
                    self.close_connection = True
                    raise ApiError(400, "malformed chunked body")
                if size == 0:
                    while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                        pass
                    return bytes(out)
                if len(out) + size > MAX_BYTES:
                    self.close_connection = True
                    raise ApiError(413, "upload too large")
                out += self.rfile.read(size)
                self.rfile.readline(65537)

        def _request_host(self):
            host = (self.headers.get("Host") or "").strip()
            if not host:
                addr, port = self.server.server_address[:2]
                host = "%s:%d" % (addr, port)
            return host

        def _origin_denied(self):
            """Return True (after sending 403) when the allowlist rejects
            this request; checked before any routing."""
            try:
                check_referer(self.headers.get("Referer"), app.config.origin_allowlist)
            except ApiError as exc:
                self._send(exc.status, {"ok": False, "error": exc.message})
                return True
            return False

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            if app.config.origin_allowlist:
                try:
                    check_referer(self.headers.get("Referer"), app.config.origin_allowlist)
                except ApiError as exc:
                    try:
                        self._read_body()
                    except ApiError:
                        pass
                    self._send(exc.status, {"ok": False, "error": exc.message})
                    return
            if path != "/upload":
                # Drain the body so keep-alive connections stay in sync.
                try:
                    self._read_body()
                except ApiError:
                    pass
                return self._not_allowed()

            def run():
                body = self._read_body()
                return app.upload(self.headers.get("Content-Type"), body,
                                  host=self._request_host())
            self._dispatch(run)

        def do_GET(self):
            if self._origin_denied():
                return
            try:
                status, payload = app.handle_get(self.path, host=self._request_host())
            except ApiError as exc:
                status, payload = exc.status, {"ok": False, "error": exc.message}
            except Exception as exc:  # pragma: no cover
                status, payload = 500, {"ok": False, "error": "internal error: %s" % exc}
            self._send(status, payload)

        def do_OPTIONS(self):
            if self._origin_denied():
                return
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _not_allowed(self):
            if self._origin_denied():
                return
            self._send(405, {"ok": False, "error": "method not allowed"})

        do_PUT = do_DELETE = do_PATCH = _not_allowed

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    try:
        config = Config.load(os.environ)
    except ConfigError as exc:
        sys.stderr.write("datagate: %s\n" % exc)
        return 2
    if args.command == "start":
        storage_dir = config.storage_dir
        ephemeral = storage_dir is None
        if ephemeral:
            # Implementation-defined default: a fresh private directory that
            # is removed again on shutdown.
            storage_dir = tempfile.mkdtemp(prefix="datagate-")
        try:
            os.makedirs(storage_dir, exist_ok=True)
            if not os.path.isdir(storage_dir) or not os.access(storage_dir, os.W_OK):
                raise OSError("not a writable directory")
        except OSError as exc:
            sys.stderr.write("datagate: invalid STORAGE_DIR %r: %s\n" % (storage_dir, exc))
            return 2
        config.storage_dir = storage_dir
        app = App(config=config, store=Store(storage_dir))
        server = ThreadingHTTPServer((args.address, args.port), make_handler(app))
        server.daemon_threads = True
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            if ephemeral:
                shutil.rmtree(storage_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
