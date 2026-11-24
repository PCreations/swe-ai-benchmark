#!/usr/bin/env python3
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
import dg_sheets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROW_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 64 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

DATASETS = {}
LOCK = threading.Lock()

# /convert result cache: source URL -> {"charset": ..., "response": {...}}
CACHE_ENABLED = True
CACHE = {}

_TRUE_VALUES = ("1", "true", "yes", "on")
_FALSE_VALUES = ("0", "false", "no", "off")


# Runtime configuration (populated by load_config() at startup).
MAX_SOURCE_SIZE = None      # int bytes or None (no limit)
ORIGIN_ALLOWLIST = None     # list of lowercase domain suffixes or None
REQUIRE_TLS = False
STORAGE_DIR = None          # directory for persisted datasets (None: memory only)
DEFAULT_STORAGE_DIR = "datagate_storage"
CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS", "STORAGE_DIR",
               "CACHE_ENABLED")


def parse_bool_env(name, raw, default):
    if raw is None:
        return default
    v = raw.strip().lower()
    if v in _TRUE_VALUES:
        return True
    if v in _FALSE_VALUES:
        return False
    raise ValueError("Invalid value for %s: %r (expected one of: %s)"
                     % (name, raw, ", ".join(_TRUE_VALUES + _FALSE_VALUES)))


class ConfigError(Exception):
    pass


_DOMAIN_RE = re.compile(r"[a-z0-9_](?:[a-z0-9_\-]*[a-z0-9_])?(?:\.[a-z0-9_](?:[a-z0-9_\-]*[a-z0-9_])?)*")


def parse_size(raw):
    v = raw.strip()
    if v == "":
        return None
    if not re.fullmatch(r"\+?[0-9]+", v):
        raise ConfigError("Invalid value for MAX_SOURCE_SIZE: %r (expected a non-negative "
                          "integer number of bytes)" % raw)
    return int(v)


def parse_allowlist(raw):
    entries = []
    for item in raw.split(","):
        d = item.strip().lower()
        if not d:
            continue
        if d.startswith("*."):
            d = d[2:]
        d = d.strip(".")
        if not d or not _DOMAIN_RE.fullmatch(d):
            raise ConfigError("Invalid value for ORIGIN_ALLOWLIST: %r is not a domain" % item.strip())
        entries.append(d)
    return entries or None


def read_config_file(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("Cannot read config file %s: %s" % (path, e))
    values = {}
    for n, line in enumerate(lines, start=1):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith(";"):
            continue
        if s.lower().startswith("export "):
            s = s[7:].lstrip()
        key, sep, value = s.partition("=")
        key = key.strip()
        if not sep or not key:
            raise ConfigError("Invalid config file %s line %d: expected KEY=VALUE" % (path, n))
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.upper()] = value
    return values


def load_config(environ=None):
    """Resolve configuration: defaults < DATAGATE_CONFIG file < environment."""
    environ = os.environ if environ is None else environ
    raw = {}
    cfg_path = environ.get("DATAGATE_CONFIG")
    if cfg_path is not None and cfg_path.strip():
        raw.update(read_config_file(cfg_path.strip()))
    for key in CONFIG_KEYS:
        if key in environ:
            raw[key] = environ[key]
    cfg = {"MAX_SOURCE_SIZE": None, "ORIGIN_ALLOWLIST": None, "REQUIRE_TLS": False,
           "STORAGE_DIR": DEFAULT_STORAGE_DIR, "CACHE_ENABLED": True}
    try:
        if "MAX_SOURCE_SIZE" in raw:
            cfg["MAX_SOURCE_SIZE"] = parse_size(raw["MAX_SOURCE_SIZE"])
        if "ORIGIN_ALLOWLIST" in raw:
            cfg["ORIGIN_ALLOWLIST"] = parse_allowlist(raw["ORIGIN_ALLOWLIST"])
        for key in ("REQUIRE_TLS", "CACHE_ENABLED"):
            if key in raw:
                cfg[key] = parse_bool_env(key, raw[key], cfg[key])
    except ValueError as e:
        raise ConfigError(str(e))
    if "STORAGE_DIR" in raw and raw["STORAGE_DIR"].strip():
        cfg["STORAGE_DIR"] = raw["STORAGE_DIR"].strip()
    return cfg


def apply_config(cfg):
    global MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST, REQUIRE_TLS, STORAGE_DIR, CACHE_ENABLED, MAX_BYTES
    MAX_SOURCE_SIZE = cfg["MAX_SOURCE_SIZE"]
    ORIGIN_ALLOWLIST = cfg["ORIGIN_ALLOWLIST"]
    REQUIRE_TLS = cfg["REQUIRE_TLS"]
    CACHE_ENABLED = cfg["CACHE_ENABLED"]
    if MAX_SOURCE_SIZE is not None:
        # Make sure the transport cap never rejects files within the configured limit.
        MAX_BYTES = max(MAX_BYTES, MAX_SOURCE_SIZE + 1024 * 1024)
    path = os.path.abspath(os.path.expanduser(cfg["STORAGE_DIR"]))
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        raise ConfigError("Cannot create STORAGE_DIR %s: %s" % (path, e))
    if not os.path.isdir(path) or not os.access(path, os.W_OK):
        raise ConfigError("STORAGE_DIR %s is not a writable directory" % path)
    STORAGE_DIR = path


def origin_allowed(referer):
    """Return None if allowed, else an error message."""
    if ORIGIN_ALLOWLIST is None:
        return None
    if referer is None or not referer.strip():
        return "Missing Referer header"
    try:
        host = urllib.parse.urlsplit(referer.strip()).hostname
    except ValueError:
        host = None
    if not host:
        return "Invalid Referer header"
    host = host.lower().rstrip(".")
    for suffix in ORIGIN_ALLOWLIST:
        if host == suffix or host.endswith("." + suffix):
            return None
    return "Origin not allowed: %s" % host


def size_exceeded(n):
    return MAX_SOURCE_SIZE is not None and n > MAX_SOURCE_SIZE


def size_error():
    return ApiError(400, "Source file too large: exceeds maximum size of %d bytes" % MAX_SOURCE_SIZE)


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

_ID_RE = re.compile(r"[0-9a-f]{16}")


def _ds_path(ds_id):
    if STORAGE_DIR is None or not _ID_RE.fullmatch(ds_id or ""):
        return None
    return os.path.join(STORAGE_DIR, ds_id + ".json")


def persist_dataset(ds_id, ds):
    path = _ds_path(ds_id)
    if path is None:
        return
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(ds, f, ensure_ascii=False)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        try:
            os.unlink(tmp)
        except OSError:
            pass


def load_dataset(ds_id):
    """Look up a dataset in memory, falling back to the storage directory."""
    with LOCK:
        ds = DATASETS.get(ds_id)
    if ds is not None:
        return ds
    path = _ds_path(ds_id)
    if path is None or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            ds = json.load(f)
        if not isinstance(ds, dict) or "columns" not in ds or "rows" not in ds:
            return None
        ds.setdefault("rowids", list(range(2, len(ds["rows"]) + 2)))
    except (OSError, ValueError):
        return None
    with LOCK:
        DATASETS.setdefault(ds_id, ds)
        return DATASETS[ds_id]


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "Invalid URL: %s" % source)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(400, "Invalid URL: %s" % source)
    try:
        host = parsed.hostname
        parsed.port  # may raise ValueError on bad port
    except ValueError:
        raise ApiError(400, "Invalid URL: %s" % source)
    if not host or re.search(r"\s", source):
        raise ApiError(400, "Invalid URL: %s" % source)


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            if MAX_SOURCE_SIZE is not None:
                clen = resp.headers.get("Content-Length")
                if clen and clen.strip().isdigit() and size_exceeded(int(clen)):
                    raise size_error()
                data = resp.read(MAX_SOURCE_SIZE + 1)
            else:
                data = resp.read(MAX_BYTES + 1)
    except ApiError:
        raise
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "Source unreachable: %s" % getattr(e, "reason", e))
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, "Source unreachable: %s" % e)
    if size_exceeded(len(data)):
        raise size_error()
    if len(data) > MAX_BYTES:
        raise ApiError(400, "Source file too large")
    return data


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

def resolve_charset(charset):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:\-]*", charset or ""):
        raise ApiError(400, "Malformed charset: %r" % charset)
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "Unsupported charset: %s" % charset)
    # Only allow real text encodings (not e.g. 'base64', 'rot13', 'zlib').
    try:
        "a,b".encode(info.name)
        if not getattr(info, "_is_text_encoding", True):
            raise LookupError
    except Exception:
        raise ApiError(400, "Unsupported charset: %s" % charset)
    return info.name


def decode_with(data, charset):
    try:
        text = data.decode(charset)
    except (UnicodeDecodeError, LookupError):
        raise ApiError(400, "Could not decode content using charset %s" % charset)
    if text.startswith("﻿"):
        text = text[1:]
    return text


def detect_and_decode(data):
    boms = [
        (codecs.BOM_UTF32_LE, "utf-32-le"),
        (codecs.BOM_UTF32_BE, "utf-32-be"),
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ]
    for bom, enc in boms:
        if data.startswith(bom):
            try:
                return data[len(bom):].decode(enc)
            except UnicodeDecodeError:
                break
    # UTF-16 without BOM: lots of NUL bytes in alternating positions.
    if len(data) >= 4 and data.count(b"\x00") * 3 >= len(data):
        even_nuls = data[0::2].count(b"\x00")
        odd_nuls = data[1::2].count(b"\x00")
        enc = "utf-16-be" if even_nuls > odd_nuls else "utf-16-le"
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


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def count_outside_quotes(line, delim):
    count = 0
    in_q = False
    for ch in line:
        if ch == '"':
            in_q = not in_q
        elif ch == delim and not in_q:
            count += 1
    return count


def infer_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:50]
    best = None
    best_score = None
    for d in CANDIDATE_DELIMITERS:
        counts = [count_outside_quotes(l, d) for l in lines]
        if not counts or counts[0] == 0:
            continue
        header_count = counts[0]
        consistent = sum(1 for c in counts if c == header_count)
        score = (consistent / len(counts), header_count)
        if best_score is None or score > best_score:
            best, best_score = d, score
    return best


def looks_non_tabular(text):
    stripped = text.lstrip()
    lower = stripped[:200].lower()
    if lower.startswith("<!doctype") or lower.startswith("<html") or lower.startswith("<?xml"):
        return True
    if stripped[:1] in ("{", "["):
        try:
            json.loads(stripped)
            return True
        except ValueError:
            pass
    if "\x00" in text:
        return True
    ctrl = sum(1 for ch in text[:10000] if ord(ch) < 32 and ch not in "\r\n\t\f\v")
    if ctrl > 0:
        return True
    return False


def parse_csv(text):
    if looks_non_tabular(text):
        raise ApiError(400, "Content is not tabular")
    delim = infer_delimiter(text)
    # No delimiter in the header line: treat as a single-column file.
    parse_delim = delim if delim is not None else "\x1f"
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=parse_delim, quotechar='"',
                            skipinitialspace=False, strict=False)
        # Keep each record's 1-based position in the source file (header = 1).
        rows = [(n, r) for n, r in enumerate(reader, start=1) if r and any(c.strip() for c in r)]
    except csv.Error as e:
        raise ApiError(400, "Content is not tabular: %s" % e)
    if len(rows) < 2:
        raise ApiError(400, "Content is not tabular: need a header row and at least one data row")
    header = list(rows[0][1])
    width = len(header)
    body = []
    rowids = []
    for n, r in rows[1:]:
        rowids.append(n)
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width]
        body.append(r)
    return header, body, rowids, (delim if delim is not None else ",")


INT_RE = re.compile(r"[+-]?(?:0|[1-9]\d*)")
DEC_RE = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|[+-]?\d+[eE][+-]?\d+")
DEC_COMMA_RE = re.compile(r"[+-]?(?:0|[1-9]\d*),\d+")


def convert_value(value, delim):
    v = value.strip()
    if not v:
        return value
    if INT_RE.fullmatch(v):
        return int(v)
    if DEC_RE.fullmatch(v):
        if re.match(r"[+-]?0\d", v):  # leading zeros like 007.5 -> keep text
            return value
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return value
        return f
    if delim != "," and DEC_COMMA_RE.fullmatch(v):
        return float(v.replace(",", "."))
    return value


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def _cell_text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        return repr(v)
    return str(v)


def parse_sheet(sheet_rows):
    """Turn [(rownum, {col: value})] into header/body/rowids/typed rows."""
    nonempty = []
    for rnum, cells in sheet_rows:
        cells = {c: v for c, v in cells.items() if not (isinstance(v, str) and not v.strip())}
        if cells:
            nonempty.append((rnum, cells))
    if len(nonempty) < 2:
        raise ApiError(400, "Content is not tabular: need a header row and at least one data row")
    hdr_cells = nonempty[0][1]
    first_col = min(hdr_cells)
    last_col = max(hdr_cells)
    cols = range(first_col, last_col + 1)
    header = [_cell_text(hdr_cells.get(c)) for c in cols]
    raw, typed, rowids = [], [], []
    for rnum, cells in nonempty[1:]:
        if not any(c in cells for c in cols):
            continue
        rowids.append(rnum)
        typed.append([cells.get(c, "") for c in cols])
        raw.append([_cell_text(cells.get(c)) for c in cols])
    if not raw:
        raise ApiError(400, "Content is not tabular: need a header row and at least one data row")
    return header, raw, rowids, typed


def _column_type(values):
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


def compute_enrichment(filetype, columns, rows, raw):
    """Build enrichment metadata; raises ApiError on failure."""
    try:
        summary = {"filetype": filetype, "row_count": len(rows), "column_count": len(columns)}
        meta = {"dataset_summary": summary}
        if filetype == "csv":
            details = {}
            for ci, name in enumerate(columns):
                if name in details:
                    continue
                present = []
                distinct = set()
                missing = 0
                for conv_row, raw_row in zip(rows, raw):
                    rv = raw_row[ci] if ci < len(raw_row) else ""
                    if rv is None or not str(rv).strip():
                        missing += 1
                        continue
                    present.append(conv_row[ci] if ci < len(conv_row) else rv)
                    distinct.add(rv)
                details[name] = {"type": _column_type(present),
                                 "distinct_count": len(distinct),
                                 "missing_count": missing}
            meta["column_details"] = details
        return meta
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(500, "Enrichment failed: %s" % e)


def ingest(data, charset_param, ds_id, source, enrich=False):
    """Parse raw bytes (CSV, xls or xlsx) and register the dataset."""
    kind = dg_sheets.sniff(data)
    filetype = "excel" if kind in ("xlsx", "xls") else "csv"
    if kind in ("xlsx", "xls"):
        try:
            sheet_rows = dg_sheets.read_xlsx(data) if kind == "xlsx" else dg_sheets.read_xls(data)
        except dg_sheets.SheetError as e:
            raise ApiError(400, "Could not read spreadsheet: %s" % e)
        except Exception as e:
            raise ApiError(400, "Could not read spreadsheet: %s" % e)
        header, body, rowids, rows = parse_sheet(sheet_rows)
    elif kind is not None:
        raise ApiError(400, "Unsupported file format")
    else:
        if data[:5] == b"%PDF-" or data[:4] in (b"\x89PNG", b"GIF8") or data[:3] == b"\xff\xd8\xff" \
                or data[:2] == b"\x1f\x8b":
            raise ApiError(400, "Unsupported file format")
        charset = resolve_charset(charset_param.strip()) if charset_param is not None else None
        if charset:
            text = decode_with(data, charset)
        else:
            text = detect_and_decode(data)
        try:
            header, body, rowids, delim = parse_csv(text)
        except ApiError as e:
            if looks_non_tabular(text) and not text.lstrip()[:1] in ("<", "{", "["):
                raise ApiError(400, "Unsupported file format")
            raise
        rows = [[convert_value(v, delim) for v in r] for r in body]
    ds = {"columns": header, "rows": rows, "raw": body, "rowids": rowids, "source": source}
    if enrich:
        ds["enrichment"] = compute_enrichment(filetype, header, rows, body)
    with LOCK:
        DATASETS[ds_id] = ds
    persist_dataset(ds_id, ds)
    return {"ok": True, "endpoint": "/datasets/%s" % ds_id}


def convert(params):
    sources = params.get("source")
    if not sources or not sources[0].strip():
        raise ApiError(400, "Missing required parameter: source")
    source = sources[0]
    validate_url(source)
    force_values = params.get("force")
    if force_values is not None and len(force_values) > 1:
        raise ApiError(400, "Parameter force may only be specified once")
    if force_values is not None and force_values[0] != "":
        raise ApiError(400, "Parameter force is a flag and must not have a value")
    force = force_values is not None
    charset = params["charset"][0] if "charset" in params else None
    enrich_values = params.get("enrich")
    enrich = enrich_values is not None and len(enrich_values) == 1 and enrich_values[0] == "yes"
    ds_id = dataset_id(source)
    if CACHE_ENABLED and not force:
        with LOCK:
            entry = CACHE.get(source)
            ds = DATASETS.get(ds_id)
            if entry is not None and entry["charset"] == charset and ds is not None \
                    and not size_exceeded(entry.get("size", 0)) \
                    and (not enrich or "enrichment" in ds):
                return dict(entry["response"])
    try:
        data = fetch(source)
    except ApiError:
        # Preserve earlier behaviour: an invalid charset is reported even when
        # the fetch fails. Otherwise charset is only validated for text sources
        # (spreadsheets ignore it entirely), which ingest() takes care of.
        if charset is not None:
            resolve_charset(charset.strip())
        raise
    result = ingest(data, charset, ds_id, source, enrich=enrich)
    with LOCK:
        if CACHE_ENABLED:
            CACHE[source] = {"charset": charset, "response": dict(result), "size": len(data)}
        else:
            CACHE.pop(source, None)
    return result


def parse_multipart(content_type, body):
    """Return {field_name: (filename, bytes)} for a multipart/form-data body."""
    ctype, _, rest = content_type.partition(";")
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', rest, re.I)
    if not m:
        raise ApiError(400, "Malformed multipart request: missing boundary")
    boundary = (m.group(1) or m.group(2)).encode("latin-1", "replace")
    delim = b"--" + boundary
    if delim not in body:
        raise ApiError(400, "Malformed multipart request")
    pieces = body.split(delim)
    fields = {}
    closed = False
    for piece in pieces[1:]:
        if piece.startswith(b"--"):
            closed = True
            break
        if piece.startswith(b"\r\n"):
            piece = piece[2:]
        elif piece.startswith(b"\n"):
            piece = piece[1:]
        else:
            raise ApiError(400, "Malformed multipart request")
        sep = piece.find(b"\r\n\r\n")
        sep_len = 4
        if sep < 0:
            sep = piece.find(b"\n\n")
            sep_len = 2
        if sep < 0:
            raise ApiError(400, "Malformed multipart request: bad part headers")
        head = piece[:sep].decode("utf-8", "replace")
        content = piece[sep + sep_len:]
        if content.endswith(b"\r\n"):
            content = content[:-2]
        elif content.endswith(b"\n"):
            content = content[:-1]
        disp = None
        for line in re.split(r"\r?\n", head):
            k, _, v = line.partition(":")
            if k.strip().lower() == "content-disposition":
                disp = v
        if disp is None or "form-data" not in disp.lower():
            raise ApiError(400, "Malformed multipart request: missing Content-Disposition")
        nm = re.search(r'(?:^|;)\s*name="([^"]*)"|(?:^|;)\s*name=([^;\s]+)', disp, re.I)
        if not nm:
            raise ApiError(400, "Malformed multipart request: part without name")
        name = nm.group(1) if nm.group(1) is not None else nm.group(2)
        fn = re.search(r'filename="([^"]*)"', disp, re.I)
        if name not in fields:
            fields[name] = (fn.group(1) if fn else None, content)
    if not closed:
        raise ApiError(400, "Malformed multipart request: missing closing boundary")
    return fields


def upload(content_type, body, params):
    if not content_type or content_type.split(";")[0].strip().lower() not in (
            "multipart/form-data", "multipart/mixed"):
        raise ApiError(415, "Upload requires multipart/form-data")
    fields = parse_multipart(content_type, body)
    part = fields.get("file") or fields.get("attachment")
    if part is None:
        raise ApiError(400, "Missing file field: expected 'file' or 'attachment'")
    data = part[1]
    if size_exceeded(len(data)):
        raise size_error()
    if not data:
        raise ApiError(400, "Uploaded file is empty")
    charset = None
    if "charset" in fields:
        charset = fields["charset"][1].decode("utf-8", "replace")
    elif params.get("charset"):
        charset = params["charset"][0]
    ds_id = hashlib.sha256(b"upload:" + data).hexdigest()[:16]
    return ingest(data, charset, ds_id, "upload:%s" % (part[0] or ""))


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
NONNEG_RE = re.compile(r"[0-9]+")


def _single(params, name):
    values = params.get(name)
    if values is None:
        return None
    if len(values) > 1:
        raise ApiError(400, "Parameter %s may only be specified once" % name)
    return values[0]


def _sort_key(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    return (1, 0, str(value))


def parse_controls(params):
    params = params or {}
    for name in CONTROL_PARAMS:
        _single(params, name)

    size = _single(params, "_size")
    if size is None:
        size = ROW_LIMIT
    else:
        if not NONNEG_RE.fullmatch(size) or int(size) <= 0:
            raise ApiError(400, "_size must be a positive integer: %r" % size)
        size = int(size)

    offset = _single(params, "_offset")
    if offset is None:
        offset = 0
    else:
        if not NONNEG_RE.fullmatch(offset):
            raise ApiError(400, "_offset must be a non-negative integer: %r" % offset)
        offset = int(offset)

    shape = _single(params, "_shape")
    if shape is None:
        shape = "lists"
    elif shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects': %r" % shape)

    toggles = {}
    for name in ("_rowid", "_total"):
        v = _single(params, name)
        if v is not None and v != "hide":
            raise ApiError(400, "%s only accepts the value 'hide': %r" % (name, v))
        toggles[name] = v == "hide"

    sort_asc = _single(params, "_sort")
    sort_desc = _single(params, "_sort_desc")
    for name, v in (("_sort", sort_asc), ("_sort_desc", sort_desc)):
        if v is not None and v == "":
            raise ApiError(400, "%s requires a column name" % name)
    sort_col, desc = None, False
    if sort_desc is not None:
        sort_col, desc = sort_desc, True
    elif sort_asc is not None:
        sort_col = sort_asc

    return {"size": size, "offset": offset, "shape": shape, "sort": sort_col,
            "desc": desc, "hide_rowid": toggles["_rowid"], "hide_total": toggles["_total"]}


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def parse_filters(params, columns):
    """Return a list of (column_index, comparator, value) filters."""
    filters = []
    for key in sorted((params or {}).keys()):
        if key.startswith("_") or "__" not in key:
            continue
        values = params[key]
        if len(values) > 1:
            raise ApiError(400, "Duplicate filter key: %s" % key)
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, "Invalid comparator %r for filter %s (expected one of: %s)"
                           % (comparator, key, ", ".join(COMPARATORS)))
        if column not in columns:
            raise ApiError(400, "Unknown filter column: %s" % column)
        value = values[0]
        if comparator in ("less", "greater"):
            try:
                value = float(value.strip())
            except (ValueError, OverflowError):
                value = None
            if value is None or value != value:
                raise ApiError(400, "Filter %s requires a numeric value: %r" % (key, values[0]))
        filters.append((columns.index(column), comparator, value))
    return filters


def _as_number(converted, raw):
    if isinstance(converted, (int, float)) and not isinstance(converted, bool):
        return float(converted)
    try:
        f = float(str(raw).strip())
    except (ValueError, OverflowError):
        return None
    return None if f != f else f


def _matches(filters, converted, raw):
    for ci, comp, val in filters:
        if comp == "exact":
            if raw[ci] != val:
                return False
        elif comp == "contains":
            if val not in raw[ci]:
                return False
        else:
            n = _as_number(converted[ci], raw[ci])
            if n is None:
                return False
            if comp == "less" and not n < val:
                return False
            if comp == "greater" and not n > val:
                return False
    return True


def _raw_rows(ds):
    raw = ds.get("raw")
    if raw is not None:
        return raw
    return [["" if v is None else str(v) for v in r] for r in ds["rows"]]


def query_dataset(ds_id, params, start):
    """Apply filter -> sort -> paginate; return (columns, controls, total, page).

    `page` is a list of (rowid, typed_row, raw_row) tuples."""
    controls = parse_controls(params)
    ds = load_dataset(ds_id)
    if ds is None:
        raise ApiError(404, "Dataset not found: %s" % ds_id)
    columns = list(ds["columns"])
    controls["enrichment"] = ds.get("enrichment")
    filters = parse_filters(params, columns)
    if filters:
        deadline = start + QUERY_TIMEOUT
        indexed = []
        for i, (rowid, conv, raw) in enumerate(zip(ds["rowids"], ds["rows"], _raw_rows(ds))):
            if i % 1024 == 0 and time.perf_counter() > deadline:
                raise ApiError(400, "Query timed out")
            if _matches(filters, conv, raw):
                indexed.append((rowid, conv, raw))
    else:
        indexed = list(zip(ds["rowids"], ds["rows"], _raw_rows(ds)))
    if controls["sort"] is not None:
        if controls["sort"] not in columns:
            raise ApiError(400, "Unknown sort column: %s" % controls["sort"])
        ci = columns.index(controls["sort"])
        # Python's sort is stable, including with reverse=True.
        indexed.sort(key=lambda p: _sort_key(p[1][ci]), reverse=controls["desc"])
    total = len(indexed)
    off, size = controls["offset"], controls["size"]
    page = indexed[off:off + size]
    return columns, controls, total, page


def export_csv(ds_id, params=None):
    columns, _controls, _total, page = query_dataset(ds_id, params, time.perf_counter())
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    for _rowid, _conv, raw in page:
        writer.writerow(raw)
    return buf.getvalue().encode("utf-8")


def get_dataset(ds_id, params=None):
    start = time.perf_counter()
    columns, controls, total, page = query_dataset(ds_id, params, start)
    if controls["shape"] == "objects":
        rows = []
        for rowid, r, _raw in page:
            obj = {}
            if not controls["hide_rowid"]:
                obj["rowid"] = rowid
            seen = set()
            for c, v in zip(columns, r):
                if c not in seen:
                    obj[c] = v
                    seen.add(c)
            rows.append(obj)
    else:
        rows = [list(r) for _, r, _raw in page]
    result = {"ok": True, "columns": columns, "rows": rows}
    if not controls["hide_total"]:
        result["total"] = total
    meta = controls.get("enrichment")
    if isinstance(meta, dict):
        for key in ("dataset_summary", "column_details"):
            if isinstance(meta.get(key), dict):
                result[key] = meta[key]
    result["query_ms"] = max(0.0, round((time.perf_counter() - start) * 1000.0, 3))
    return result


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

    def _check_origin(self):
        """Return True if the request may proceed; otherwise send 403."""
        msg = origin_allowed(self.headers.get("Referer"))
        if msg is None:
            return True
        self._discard_body()
        self._error(403, msg)
        return False

    def _discard_body(self):
        if self.command in ("GET", "HEAD", "OPTIONS"):
            return
        length = self.headers.get("Content-Length")
        try:
            n = int(length) if length else 0
        except ValueError:
            n = -1
        if 0 <= n <= 1024 * 1024 and "chunked" not in (self.headers.get("Transfer-Encoding") or "").lower():
            if n:
                self.rfile.read(n)
        else:
            self.close_connection = True

    def _endpoint_result(self, result):
        if REQUIRE_TLS and isinstance(result.get("endpoint"), str) and result["endpoint"].startswith("/"):
            host = (self.headers.get("Host") or "").strip()
            if not host or re.search(r"[\s/\\@?#]", host):
                h, p = self.server.server_address[:2]
                host = "%s:%d" % (h, p)
            result = dict(result)
            result["endpoint"] = "https://%s%s" % (host, result["endpoint"])
        return result

    def do_OPTIONS(self):
        if not self._check_origin():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._check_origin():
            return
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if len(path) > 1 and path.endswith("/"):
                path = path.rstrip("/")
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if path == "/convert":
                self._send(200, self._endpoint_result(convert(params)))
                return
            m = re.fullmatch(r"/datasets/([^/]+)/export", path)
            if m:
                ds_id = urllib.parse.unquote(m.group(1))
                body = export_csv(ds_id, params)
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Disposition", 'attachment; filename="%s.csv"' % ds_id)
                self.send_header("Content-Length", str(len(body)))
                self._cors()
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
                return
            if path == "/upload":
                raise ApiError(405, "Method not allowed")
            m = re.fullmatch(r"/datasets/([^/]+)", path)
            if m:
                self._send(200, get_dataset(urllib.parse.unquote(m.group(1)), params))
                return
            raise ApiError(404, "Not found: %s" % path)
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:
            self._error(500, "Internal server error: %s" % e)

    def do_HEAD(self):
        self.do_GET()

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            total = 0
            while True:
                line = self.rfile.readline(65537)
                if not line:
                    raise ApiError(400, "Malformed chunked body")
                try:
                    n = int(line.split(b";")[0].strip(), 16)
                except ValueError:
                    raise ApiError(400, "Malformed chunked body")
                if n == 0:
                    while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                        pass
                    break
                total += n
                if total > MAX_BYTES:
                    raise ApiError(413, "Upload too large")
                chunks.append(self.rfile.read(n))
                self.rfile.readline(65537)
            return b"".join(chunks)
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "Invalid Content-Length")
        if n < 0:
            raise ApiError(400, "Invalid Content-Length")
        if n > MAX_BYTES:
            raise ApiError(413, "Upload too large")
        return self.rfile.read(n)

    def do_POST(self):
        if not self._check_origin():
            return
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            if path != "/upload":
                self._not_allowed()
                return
            ctype = self.headers.get("Content-Type", "")
            is_multipart = ctype.split(";")[0].strip().lower().startswith("multipart/")
            try:
                body = self._read_body()
            except ApiError:
                if not is_multipart:
                    self.close_connection = True
                    raise ApiError(415, "Upload requires multipart/form-data")
                raise
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            self._send(200, self._endpoint_result(upload(ctype, body, params)))
        except ApiError as e:
            if e.status == 413:
                self.close_connection = True
            self._error(e.status, e.message)
        except Exception as e:
            self._error(500, "Internal server error: %s" % e)

    def _not_allowed(self):
        if not self._check_origin():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path in ("/convert", "/upload") or re.fullmatch(r"/datasets/[^/]+(/export)?", path):
            self._error(405, "Method not allowed")
        else:
            self._error(404, "Not found: %s" % path)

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
        apply_config(load_config())
    except ConfigError as e:
        print("datagate: configuration error: %s" % e, file=sys.stderr, flush=True)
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
