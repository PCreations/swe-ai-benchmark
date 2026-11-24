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

DEFAULT_LIMIT = 100
FETCH_TIMEOUT = 15
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- storage

DS_ID_RE = re.compile(r"^[0-9a-f]{16}$")


class Store:
    """In-memory dataset store, persisted to a directory when one is set."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}
        self.directory = None

    def set_directory(self, directory):
        os.makedirs(directory, exist_ok=True)
        if not os.path.isdir(directory):
            raise OSError("not a directory: %s" % directory)
        self.directory = directory

    def _path(self, ds_id):
        return os.path.join(self.directory, ds_id + ".json")

    def _persist(self, ds_id, dataset):
        if self.directory is None or not DS_ID_RE.match(ds_id):
            return
        path = self._path(ds_id)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(dataset, f, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def _load(self, ds_id):
        if self.directory is None or not DS_ID_RE.match(ds_id):
            return None
        try:
            with open(self._path(ds_id), "r", encoding="utf-8") as f:
                dataset = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(dataset, dict) or not all(k in dataset for k in ("columns", "rows", "raw")):
            return None
        return dataset

    def put(self, ds_id, dataset):
        with self._lock:
            self._data[ds_id] = dataset
        self._persist(ds_id, dataset)

    def get(self, ds_id):
        with self._lock:
            dataset = self._data.get(ds_id)
        if dataset is not None:
            return dataset
        dataset = self._load(ds_id)
        if dataset is None:
            return None
        with self._lock:
            # keep the first object loaded so identity checks stay stable
            return self._data.setdefault(ds_id, dataset)


STORE = Store()


def dataset_id(source):
    """Deterministic id for the dataset converted from the URL `source`.

    The id depends only on the source URL: re-ingesting a URL (forced refresh
    or cache disabled) replaces the dataset behind the same endpoint, and any
    process assigns the same endpoint to the same URL.
    """
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def upload_id(data):
    return hashlib.sha256(b"upload\0" + data).hexdigest()[:16]


# ---------------------------------------------------------------- configuration

BOOL_TRUE = ("1", "true", "yes", "on")
BOOL_FALSE = ("0", "false", "no", "off")
CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")
DEFAULT_STORAGE_DIR = os.path.join(tempfile.gettempdir(), "datagate-storage")

CONFIG = {
    "max_source_size": None,
    "origin_allowlist": None,
    "require_tls": False,
}


class ConfigError(Exception):
    pass


def parse_bool(name, value):
    v = value.strip().lower()
    if v in BOOL_TRUE:
        return True
    if v in BOOL_FALSE:
        return False
    raise ConfigError("invalid %s value %r: expected one of %s"
                      % (name, value, ", ".join(BOOL_TRUE + BOOL_FALSE)))


def read_config_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("cannot read config file %r: %s" % (path, e))
    values = {}
    for number, line in enumerate(lines, 1):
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


def load_config(environ):
    """Merge defaults < DATAGATE_CONFIG file < environment; return settings dict."""
    raw = {}
    path = environ.get("DATAGATE_CONFIG")
    if path is not None and path.strip():
        raw.update(read_config_file(path.strip()))
    for key in CONFIG_KEYS:
        if key in environ:
            raw[key] = environ[key]
    cfg = {"max_source_size": None, "origin_allowlist": None, "require_tls": False,
           "storage_dir": DEFAULT_STORAGE_DIR, "cache_enabled": True}
    if "MAX_SOURCE_SIZE" in raw:
        v = raw["MAX_SOURCE_SIZE"].strip()
        if not UINT_RE.match(v):
            raise ConfigError("invalid MAX_SOURCE_SIZE %r: expected a non-negative integer"
                              % raw["MAX_SOURCE_SIZE"])
        cfg["max_source_size"] = int(v)
    if "ORIGIN_ALLOWLIST" in raw:
        items = [p.strip().lower().strip(".") for p in raw["ORIGIN_ALLOWLIST"].split(",")]
        items = [p for p in items if p]
        cfg["origin_allowlist"] = items or None
    if "REQUIRE_TLS" in raw:
        cfg["require_tls"] = parse_bool("REQUIRE_TLS", raw["REQUIRE_TLS"])
    if "CACHE_ENABLED" in raw:
        cfg["cache_enabled"] = parse_bool("CACHE_ENABLED", raw["CACHE_ENABLED"])
    if "STORAGE_DIR" in raw and raw["STORAGE_DIR"].strip():
        cfg["storage_dir"] = os.path.expanduser(raw["STORAGE_DIR"].strip())
    return cfg


def check_size(size):
    limit = CONFIG["max_source_size"]
    if limit is not None and size > limit:
        raise ApiError(400, "source file too large: %d bytes exceeds the limit of %d bytes"
                       % (size, limit))


def referer_allowed(referer):
    allow = CONFIG["origin_allowlist"]
    if not allow:
        return None
    if referer is None or not referer.strip():
        return "missing Referer header"
    try:
        host = urllib.parse.urlsplit(referer.strip()).hostname
    except ValueError:
        host = None
    if not host:
        return "Referer is not a valid URL"
    host = host.lower().rstrip(".")
    for suffix in allow:
        if host == suffix or host.endswith("." + suffix):
            return None
    return "origin not allowed: %s" % host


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
    limit = CONFIG["max_source_size"]
    try:
        with _OPENER.open(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read() if limit is None else resp.read(limit + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, "remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "source unreachable: %s" % getattr(e, "reason", e))
    check_size(len(data))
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


def enrichment(dataset, filetype):
    """Metadata for an enriched dataset, computed from its parsed content."""
    columns = dataset["columns"]
    meta = {"dataset_summary": {"filetype": filetype,
                                "row_count": len(dataset["rows"]),
                                "column_count": len(columns)}}
    if filetype == "csv":
        details = {}
        for i, name in enumerate(columns):
            present, distinct, missing = [], set(), 0
            for row, raw_row in zip(dataset["rows"], dataset["raw"]):
                if raw_row[i].strip() == "":
                    missing += 1
                    continue
                present.append(row[i])
                distinct.add(raw_row[i].strip())
            details[name] = {"type": _column_type(present),
                             "distinct_count": len(distinct),
                             "missing_count": missing}
        meta["column_details"] = details
    return meta


def ingest(data, charset, enrich=False):
    kind = spreadsheets.sniff(data)
    if kind is not None:
        try:
            grid = spreadsheets.read_xls(data) if kind == "xls" else spreadsheets.read_xlsx(data)
        except spreadsheets.SpreadsheetError as e:
            raise ApiError(400, "unsupported or unreadable file format: %s" % e)
        dataset = table_from_grid(grid)
        filetype = "excel"
    else:
        dataset = parse_csv(decode(data, charset))
        filetype = "csv"
    if enrich:
        try:
            dataset["meta"] = enrichment(dataset, filetype)
        except Exception as e:  # never store a half-enriched dataset
            raise ApiError(500, "enrichment failed: %s" % e)
    return dataset


# ---------------------------------------------------------------- handlers

CACHE_TRUE = ("1", "true", "yes", "on")
CACHE_FALSE = ("0", "false", "no", "off")
CACHE = {"enabled": True}
_CACHE_LOCK = threading.Lock()
_CACHE_ENTRIES = {}  # (source, charset) -> (dataset id, dataset object)
_CACHE_DIGESTS = {}  # (source, charset) -> sha256 of the source bytes cached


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


def handle_convert(params, pairs=()):
    force_count = sum(1 for k, _v in pairs if k == "force")
    if force_count > 1:
        raise ApiError(400, "parameter force may only be given once")
    force = force_count == 1
    # a refresh forced with a non-empty value answers with its own snapshot
    # endpoint when the source content changed (bare / empty force keeps the
    # URL endpoint and replaces the dataset behind it)
    valued_force = force and any(k == "force" and v != "" for k, v in pairs)
    # only a single, exact `enrich=yes` enables enrichment; any other state
    # (missing, another value, or the parameter repeated) keeps it off
    enrich_values = [v for k, v in pairs if k == "enrich"]
    enrich = enrich_values == ["yes"]
    source = params.get("source")
    if source is None or source.strip() == "":
        raise ApiError(400, "missing required parameter: source")
    charset = params.get("charset")
    validate_url(source)
    key = (source, charset)
    cached = None
    if CACHE["enabled"]:
        with _CACHE_LOCK:
            entry = _CACHE_ENTRIES.get(key)
        # A hit is valid only while the stored dataset is the one this
        # (source, charset) produced; a different charset may have replaced it.
        if entry is not None and STORE.get(entry[0]) is entry[1]:
            cached = entry
        # a cached non-enriched dataset is re-ingested when enrichment is asked
        if cached is not None and not force and (not enrich or "meta" in cached[1]):
            return 200, {"ok": True, "endpoint": "/datasets/%s" % cached[0]}
    # charset applies only to text CSV sources, so it is validated once the
    # fetched content is known not to be a spreadsheet (see ingest/decode).
    try:
        data = fetch(source)
    except ApiError:
        if charset is not None:
            resolve_charset(charset)
        raise
    dataset = ingest(data, charset, enrich)
    # `force` is a presence flag: whatever its value, a forced refresh
    # replaces the dataset behind the URL's endpoint in place.
    ds_id = dataset_id(source)
    if CACHE["enabled"]:
        digest = hashlib.sha256(data).hexdigest()
        with _CACHE_LOCK:
            if valued_force and cached is not None and key in _CACHE_DIGESTS:
                if _CACHE_DIGESTS[key] != digest:
                    # deterministic snapshot id for this source and content
                    ds_id = hashlib.sha256(
                        ("snapshot\0%s\0%s" % (source, digest)).encode("utf-8")).hexdigest()[:16]
                else:
                    # unchanged content: keep answering with the cached endpoint
                    ds_id = cached[0]
            # A (forced) re-ingestion replaces the cached dataset for this source.
            STORE.put(ds_id, dataset)
            _CACHE_ENTRIES[key] = (ds_id, dataset)
            _CACHE_DIGESTS[key] = digest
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
    meta = dataset.get("meta")
    if isinstance(meta, dict):
        for k in ("dataset_summary", "column_details"):
            if k in meta:
                payload[k] = meta[k]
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
    check_size(len(data))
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

    def _absolutize(self, status, payload):
        if (CONFIG["require_tls"] and isinstance(payload, dict) and payload.get("ok")
                and isinstance(payload.get("endpoint"), str)
                and payload["endpoint"].startswith("/")):
            host = (self.headers.get("Host") or "").strip()
            if not host:
                addr = self.server.server_address
                host = "%s:%d" % (addr[0], addr[1])
            payload = dict(payload, endpoint="https://%s%s" % (host, payload["endpoint"]))
        return status, payload

    def _access_denied(self):
        reason = referer_allowed(self.headers.get("Referer"))
        if reason is None:
            return False
        self.close_connection = True
        self._send(403, {"ok": False, "error": reason})
        return True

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
            return self._absolutize(*handle_convert(params, pairs))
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
        if self._access_denied():
            return
        try:
            status, payload = self._route()
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "internal error: %s" % e}
        self._send(status, payload)

    do_HEAD = do_GET

    def do_OPTIONS(self):
        if self._access_denied():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _not_allowed(self):
        if self._access_denied():
            return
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
        return self.rfile.read(n)

    def do_POST(self):
        if self._access_denied():
            return
        path = urllib.parse.urlsplit(self.path).path
        if len(path) > 1:
            path = path.rstrip("/")
        if path != "/upload":
            return self._not_allowed()
        try:
            body = self._read_body()
            status, payload = self._absolutize(
                *handle_upload(self.headers.get("Content-Type", ""), body))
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
        cfg = load_config(os.environ)
        STORE.set_directory(cfg["storage_dir"])
    except ConfigError as e:
        print("datagate: invalid configuration: %s" % e, file=sys.stderr)
        return 2
    except OSError as e:
        print("datagate: cannot use STORAGE_DIR %r: %s" % (cfg["storage_dir"], e), file=sys.stderr)
        return 2
    CACHE["enabled"] = cfg["cache_enabled"]
    CONFIG["max_source_size"] = cfg["max_source_size"]
    CONFIG["origin_allowlist"] = cfg["origin_allowlist"]
    CONFIG["require_tls"] = cfg["require_tls"]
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
