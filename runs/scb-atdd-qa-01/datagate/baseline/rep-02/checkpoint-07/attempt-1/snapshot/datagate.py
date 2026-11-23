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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROW_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 50 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]
SINGLE_COLUMN_DELIMITER = "\x1f"

DATASETS = {}
DATASETS_LOCK = threading.Lock()

CACHE_ENABLED = True
MAX_SOURCE_SIZE = None      # configured maximum source size in bytes (None = unset)
ORIGIN_ALLOWLIST = None     # list of lowercase domain suffixes (None = unset)
REQUIRE_TLS = False
STORAGE_DIR = None
# source URL -> {"ds_id", "charset", "format"} for datasets created by /convert
CONVERT_CACHE = {}

TRUE_VALUES = ("1", "true", "yes", "on")
FALSE_VALUES = ("0", "false", "no", "off")


def parse_bool_env(name, value, default):
    if value is None:
        return default
    v = value.lower()
    if v in TRUE_VALUES:
        return True
    if v in FALSE_VALUES:
        return False
    raise ValueError("invalid value for %s: %r (expected one of %s)"
                     % (name, value, ", ".join(TRUE_VALUES + FALSE_VALUES)))


class ConfigError(Exception):
    pass


CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS", "STORAGE_DIR",
               "CACHE_ENABLED")
HOST_LABEL_RE = re.compile(r"^[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?$")


def _parse_bool(name, value):
    v = value.strip().lower()
    if v in TRUE_VALUES:
        return True
    if v in FALSE_VALUES:
        return False
    raise ConfigError("invalid value for %s: %r (expected one of %s)"
                      % (name, value, ", ".join(TRUE_VALUES + FALSE_VALUES)))


def _parse_size(value):
    v = value.strip()
    if v == "":
        return None
    if not re.match(r"^[0-9]+$", v):
        raise ConfigError("invalid value for MAX_SOURCE_SIZE: %r (expected a "
                          "non-negative integer number of bytes)" % value)
    return int(v)


def _parse_allowlist(value):
    items = [i.strip() for i in value.split(",")]
    items = [i for i in items if i]
    if not items:
        return None
    out = []
    for item in items:
        suffix = item.lower().strip(".")
        labels = suffix.split(".")
        if not suffix or not all(HOST_LABEL_RE.match(l) for l in labels):
            raise ConfigError("invalid domain suffix in ORIGIN_ALLOWLIST: %r" % item)
        out.append(suffix)
    return out


def referer_hostname(referer):
    try:
        parsed = urllib.parse.urlsplit(referer)
        host = parsed.hostname
    except ValueError:
        return None
    if not parsed.scheme or not host:
        return None
    return host.lower().rstrip(".") or None


def host_allowed(host, allowlist):
    host = host.lower().rstrip(".")
    for suffix in allowlist:
        if host == suffix or host.endswith("." + suffix):
            return True
    return False


def read_config_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    values = {}
    for lineno, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        if "=" not in stripped:
            raise ConfigError("%s:%d: invalid line (expected KEY=VALUE)" % (path, lineno))
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            raise ConfigError("%s:%d: invalid key %r" % (path, lineno, key))
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.upper()] = value
    return values


def load_config(environ):
    """Return a dict of settings: defaults < DATAGATE_CONFIG file < environment."""
    raw = {}
    cfg_path = environ.get("DATAGATE_CONFIG")
    if cfg_path is not None and cfg_path.strip():
        raw.update({k: v for k, v in read_config_file(cfg_path.strip()).items()
                    if k in CONFIG_KEYS})
    for key in CONFIG_KEYS:
        if key in environ:
            raw[key] = environ[key]
    cfg = {"MAX_SOURCE_SIZE": None, "ORIGIN_ALLOWLIST": None, "REQUIRE_TLS": False,
           "STORAGE_DIR": None, "CACHE_ENABLED": True}
    if "MAX_SOURCE_SIZE" in raw:
        cfg["MAX_SOURCE_SIZE"] = _parse_size(raw["MAX_SOURCE_SIZE"])
    if "ORIGIN_ALLOWLIST" in raw:
        cfg["ORIGIN_ALLOWLIST"] = _parse_allowlist(raw["ORIGIN_ALLOWLIST"])
    for key in ("REQUIRE_TLS", "CACHE_ENABLED"):
        if key in raw:
            cfg[key] = _parse_bool(key, raw[key])
    if "STORAGE_DIR" in raw and raw["STORAGE_DIR"].strip():
        cfg["STORAGE_DIR"] = raw["STORAGE_DIR"].strip()
    return cfg


def init_storage(path):
    if path is None:
        import tempfile
        return tempfile.mkdtemp(prefix="datagate-")
    path = os.path.abspath(os.path.expanduser(path))
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        raise ConfigError("cannot create STORAGE_DIR %s: %s" % (path, e))
    if not os.path.isdir(path) or not os.access(path, os.W_OK | os.X_OK):
        raise ConfigError("STORAGE_DIR %s is not a writable directory" % path)
    return path


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# URL handling / fetching
# --------------------------------------------------------------------------

def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme.lower() not in ("http", "https"):
        raise ApiError(400, "invalid source URL: scheme must be http or https")
    try:
        host = parsed.hostname
        parsed.port  # may raise ValueError on bad port
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


def effective_limit():
    if MAX_SOURCE_SIZE is not None:
        return MAX_SOURCE_SIZE
    return MAX_BYTES


def check_size(n):
    limit = effective_limit()
    if n > limit:
        raise ApiError(400, "source file too large: %d bytes exceeds maximum of %d bytes"
                       % (n, limit))


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(effective_limit() + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "source unreachable: %s" % getattr(e, "reason", e))
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, "source unreachable: %s" % e)
    check_size(len(data))
    return data, ctype


# --------------------------------------------------------------------------
# Decoding
# --------------------------------------------------------------------------

def normalize_charset(charset):
    charset = charset.strip()
    if not charset or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._:\-]*$", charset):
        raise ApiError(400, "malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "unsupported charset: %s" % charset)
    # Only allow text encodings (not e.g. base64/zlib codecs).
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "unsupported charset: %s" % charset)
    return info.name


def decode_with(data, charset):
    try:
        text = data.decode(charset)
    except (UnicodeDecodeError, LookupError):
        raise ApiError(400, "content cannot be decoded with charset %s" % charset)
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
    if len(data) >= 4 and b"\x00" in data:
        even_nul = data[0::2].count(0)
        odd_nul = data[1::2].count(0)
        half = len(data) / 2.0
        try:
            if odd_nul > 0.4 * half and even_nul < 0.1 * half:
                return data.decode("utf-16-le")
            if even_nul > 0.4 * half and odd_nul < 0.1 * half:
                return data.decode("utf-16-be")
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


# --------------------------------------------------------------------------
# CSV parsing
# --------------------------------------------------------------------------

def _parse(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    try:
        for recno, row in enumerate(reader, 1):
            if not row or all(not c.strip() for c in row):
                continue
            rows.append((recno, row))
    except csv.Error:
        return None
    return rows


def infer_delimiter(text):
    sample_lines = [l for l in text.splitlines() if l.strip()][:50]
    sample = "\n".join(sample_lines)
    best = None
    best_score = None
    for idx, delim in enumerate(CANDIDATE_DELIMITERS):
        rows = _parse(sample, delim)
        if not rows:
            continue
        header_width = len(rows[0][1])
        if header_width < 2:
            continue
        consistent = sum(1 for _, r in rows if len(r) == header_width)
        ratio = consistent / float(len(rows))
        score = (ratio, header_width, -idx)
        if best_score is None or score > best_score:
            best_score = score
            best = delim
    return best


def looks_non_tabular(text):
    head = text.lstrip()[:512].lower()
    if head.startswith("<!doctype") or head.startswith("<html") or head.startswith("<?xml"):
        return True
    if "\x00" in text:
        return True
    stripped = text.strip()
    if stripped[:1] in ("{", "["):
        try:
            json.loads(stripped)
            return True
        except ValueError:
            pass
    return False


def parse_csv(text):
    if looks_non_tabular(text):
        raise ApiError(400, "content is not tabular")
    delimiter = infer_delimiter(text)
    if delimiter is None:
        # Single-column CSV: parse with a delimiter that never occurs in text.
        delimiter = SINGLE_COLUMN_DELIMITER
    rows = _parse(text, delimiter)
    if rows is None:
        raise ApiError(400, "content is not tabular: malformed CSV")
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular: requires a header and at least one data row")
    header = list(rows[0][1])
    width = len(header)
    data_rows = []
    raw_rows = []
    rowids = []
    for recno, row in rows[1:]:
        rowids.append(recno)
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        raw_rows.append(list(row))
        data_rows.append([convert_value(v) for v in row])
    return header, data_rows, rowids, raw_rows


INT_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)$")
DEC_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)?\.[0-9]+$|^[+-]?(0|[1-9][0-9]*)\.[0-9]*$")
EXP_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)(\.[0-9]+)?[eE][+-]?[0-9]+$")


def convert_value(value):
    s = value.strip()
    if INT_RE.match(s):
        return int(s)
    if DEC_RE.match(s) or EXP_RE.match(s):
        try:
            f = float(s)
        except ValueError:
            return value
        if f != f or f in (float("inf"), float("-inf")):
            return value
        return f
    return value


# --------------------------------------------------------------------------
# Datasets
# --------------------------------------------------------------------------

def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def convert(params):
    sources = params.get("source")
    if not sources or not sources[0].strip():
        raise ApiError(400, "missing required parameter: source")
    source = sources[0]
    force_values = params.get("force")
    if force_values is not None and len(force_values) != 1:
        raise ApiError(400, "parameter force may only be specified once")
    if force_values is not None and force_values[0] != "":
        raise ApiError(400, "parameter force is a presence flag and takes no value")
    force = force_values is not None
    enrich = params.get("enrich") == ["yes"]
    validate_url(source.strip())

    charset = None
    charset_err = None
    if "charset" in params:
        try:
            charset = normalize_charset(params["charset"][0])
        except ApiError as e:
            charset_err = e

    ds_id = dataset_id(source)
    if CACHE_ENABLED and not force:
        with DATASETS_LOCK:
            entry = CONVERT_CACHE.get(source)
            present = entry is not None and entry["ds_id"] in DATASETS
        if present and entry["charset"] == charset \
                and (not enrich or entry.get("enriched")):
            if charset_err is not None and entry["format"] == "csv":
                raise charset_err
            if entry.get("size") is not None:
                check_size(entry["size"])
            return {"ok": True, "endpoint": "/datasets/%s" % ds_id}

    try:
        data, _ctype = fetch(source.strip())
    except ApiError:
        if charset_err is not None:
            raise charset_err
        raise
    # charset applies only to text CSV sources; ignore it for spreadsheets
    fmt = detect_format(data, None)
    if charset_err is not None and fmt == "csv":
        raise charset_err
    parsed = ingest(data, charset, None)
    meta = None
    if enrich:
        try:
            meta = compute_enrichment(fmt, parsed)
        except ApiError:
            raise
        except Exception as e:
            raise ApiError(500, "enrichment failed: %s" % e)
    cache_entry = {"ds_id": ds_id, "charset": charset, "format": fmt, "size": len(data),
                   "enriched": bool(enrich)}
    return register(ds_id, parsed, source, cache_entry, meta)


def _column_type(raw_values):
    kinds = set()
    for v in raw_values:
        cv = convert_value(v)
        if isinstance(cv, bool) or not isinstance(cv, (int, float)):
            return "text"
        kinds.add("integer" if isinstance(cv, int) else "float")
    if not kinds:
        return "text"
    if len(kinds) == 1:
        return kinds.pop()
    return "number"


def compute_enrichment(fmt, parsed):
    columns, rows, _rowids, raw_rows = parsed
    if fmt in ("xlsx", "xls"):
        return {"dataset_summary": {"filetype": "excel", "row_count": len(rows),
                                    "column_count": len(columns)}}
    details = {}
    for idx, col in enumerate(columns):
        if col in details:
            continue
        values = [r[idx] if idx < len(r) else "" for r in raw_rows]
        present = [v for v in values if v.strip() != ""]
        details[col] = {
            "type": _column_type(present),
            "distinct_count": len(set(present)),
            "missing_count": len(values) - len(present),
        }
    return {"dataset_summary": {"filetype": "csv", "row_count": len(rows),
                                "column_count": len(columns)},
            "column_details": details}


def register(ds_id, parsed, source, cache_entry=None, meta=None):
    columns, rows, rowids, raw_rows = parsed
    ds = {"columns": columns, "rows": rows, "rowids": rowids,
          "raw": raw_rows, "source": source}
    if meta is not None:
        ds["meta"] = meta
    with DATASETS_LOCK:
        DATASETS[ds_id] = ds
        if cache_entry is not None:
            CONVERT_CACHE[source] = cache_entry
        persist_dataset(ds_id, ds, cache_entry)
    return {"ok": True, "endpoint": "/datasets/%s" % ds_id}


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------

DS_FILE_RE = re.compile(r"^([0-9a-f]{16})\.json$")


def persist_dataset(ds_id, ds, cache_entry):
    if not STORAGE_DIR:
        return
    record = dict(ds)
    record["id"] = ds_id
    record["cache"] = cache_entry
    path = os.path.join(STORAGE_DIR, "%s.json" % ds_id)
    tmp = "%s.tmp.%d.%d" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        print("datagate: failed to persist dataset %s: %s" % (ds_id, e), file=sys.stderr)


def load_datasets():
    if not STORAGE_DIR:
        return
    for name in sorted(os.listdir(STORAGE_DIR)):
        m = DS_FILE_RE.match(name)
        if not m:
            continue
        try:
            with open(os.path.join(STORAGE_DIR, name), encoding="utf-8") as f:
                rec = json.load(f)
            ds = {k: rec[k] for k in ("columns", "rows", "rowids", "raw", "source")}
            if isinstance(rec.get("meta"), dict):
                ds["meta"] = rec["meta"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            print("datagate: skipping unreadable dataset file %s: %s" % (name, e),
                  file=sys.stderr)
            continue
        ds_id = m.group(1)
        DATASETS[ds_id] = ds
        cache = rec.get("cache")
        if isinstance(cache, dict) and cache.get("ds_id") == ds_id:
            cache = dict(cache)
            cache["enriched"] = "meta" in ds
            CONVERT_CACHE[ds["source"]] = cache


# --------------------------------------------------------------------------
# Multi-format ingestion
# --------------------------------------------------------------------------

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"
BINARY_MAGICS = (
    b"%PDF", b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"\x1f\x8b", b"BZh",
    b"\xfd7zXZ", b"7z\xbc\xaf", b"Rar!", b"PK\x05\x06", b"PK\x07\x08",
    b"\x7fELF", b"MZ", b"SQLite format", b"PAR1", b"OggS", b"ID3",
    b"RIFF", b"\x00\x00\x01\x00",
)
UNSUPPORTED_EXTS = {
    "pdf", "doc", "docx", "ppt", "pptx", "odt", "ods", "zip", "gz", "tgz",
    "bz2", "xz", "7z", "rar", "png", "jpg", "jpeg", "gif", "bmp", "webp",
    "exe", "bin", "json", "xml", "html", "htm", "parquet", "sqlite", "db",
    "mp3", "mp4", "wav", "avi", "xlsb", "numbers",
}


def _ext(name):
    if not name:
        return ""
    base = name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." not in base:
        return ""
    return base.rsplit(".", 1)[-1].lower()


def detect_format(data, filename=None):
    if data.startswith(ZIP_MAGIC):
        try:
            import zipfile
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except Exception:
            raise ApiError(400, "unsupported format: corrupt archive")
        if "xl/workbook.xml" in names or any(n.startswith("xl/") for n in names):
            return "xlsx"
        raise ApiError(400, "unsupported format")
    if data.startswith(OLE2_MAGIC):
        return "xls"
    for magic in BINARY_MAGICS:
        if data.startswith(magic):
            raise ApiError(400, "unsupported format")
    ext = _ext(filename)
    if ext in UNSUPPORTED_EXTS:
        raise ApiError(400, "unsupported format: .%s" % ext)
    if ext in ("xls", "xlsx", "xlsm"):
        raise ApiError(400, "unsupported format: invalid spreadsheet file")
    return "csv"


def _looks_binary(text):
    if not text:
        return False
    sample = text[:8192]
    ctrl = sum(1 for c in sample if (ord(c) < 32 and c not in "\t\r\n\f\v")
               or 0x7f <= ord(c) < 0xa0)
    return ctrl > max(2, len(sample) * 0.05)


def ingest(data, charset=None, filename=None):
    fmt = detect_format(data, filename)
    if fmt == "xlsx":
        return parse_table(read_xlsx(data))
    if fmt == "xls":
        return parse_table(read_xls(data))
    if charset:
        text = decode_with(data, charset)
    else:
        text = detect_and_decode(data)
    if _looks_binary(text):
        raise ApiError(400, "unsupported format")
    return parse_csv(text)


def _cell_text(value):
    import datetime
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value)
        if value.is_integer() and abs(value) < 1e16:
            return str(int(value))
        return repr(value)
    if isinstance(value, datetime.datetime):
        if value.time() == datetime.time(0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        return str(value)
    return str(value)


def read_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xlsx support unavailable")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise ApiError(400, "unsupported format: cannot read xlsx (%s)" % e)
    try:
        sheets = wb.worksheets
        if not sheets:
            raise ApiError(400, "content is not tabular: workbook has no sheets")
        ws = sheets[0]
        rows = []
        try:
            for row in ws.iter_rows(values_only=True):
                rows.append([_cell_text(v) for v in row])
        except ApiError:
            raise
        except Exception as e:
            raise ApiError(400, "unsupported format: cannot read xlsx (%s)" % e)
        return rows
    finally:
        try:
            wb.close()
        except Exception:
            pass


def read_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xls support unavailable")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except Exception as e:
        raise ApiError(400, "unsupported format: cannot read xls (%s)" % e)
    try:
        if book.nsheets < 1:
            raise ApiError(400, "content is not tabular: workbook has no sheets")
        sh = book.sheet_by_index(0)
        rows = []
        for r in range(sh.nrows):
            out = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                ct, v = cell.ctype, cell.value
                if ct == xlrd.XL_CELL_DATE:
                    try:
                        v = xlrd.xldate.xldate_as_datetime(v, book.datemode)
                    except Exception:
                        pass
                elif ct == xlrd.XL_CELL_BOOLEAN:
                    v = bool(v)
                elif ct in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    v = None
                elif ct == xlrd.XL_CELL_ERROR:
                    v = xlrd.error_text_from_code.get(v, "")
                out.append(_cell_text(v))
            rows.append(out)
        return rows
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(400, "unsupported format: cannot read xls (%s)" % e)
    finally:
        try:
            book.release_resources()
        except Exception:
            pass


def parse_table(all_rows):
    """Build a dataset from a list of string rows (spreadsheet source)."""
    rows = []
    for recno, row in enumerate(all_rows, 1):
        if not row or all(not c.strip() for c in row):
            continue
        rows.append((recno, row))
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular: requires a header and at least one data row")
    header = list(rows[0][1])
    while header and header[-1] == "":
        header.pop()
    if not header:
        raise ApiError(400, "content is not tabular: empty header")
    width = len(header)
    data_rows, raw_rows, rowids = [], [], []
    for recno, row in rows[1:]:
        row = list(row[:width]) + [""] * max(0, width - len(row))
        if all(not c.strip() for c in row):
            continue
        rowids.append(recno)
        raw_rows.append(row)
        data_rows.append([convert_value(v) for v in row])
    if not data_rows:
        raise ApiError(400, "content is not tabular: requires a header and at least one data row")
    return header, data_rows, rowids, raw_rows


# --------------------------------------------------------------------------
# Upload
# --------------------------------------------------------------------------

def parse_multipart(content_type, body):
    from email.parser import BytesParser
    from email import policy
    if "boundary=" not in content_type.lower():
        raise ApiError(400, "malformed multipart body: missing boundary")
    try:
        msg = BytesParser(policy=policy.HTTP).parsebytes(
            b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + body)
    except Exception:
        raise ApiError(400, "malformed multipart body")
    if not msg.is_multipart() or msg.defects:
        raise ApiError(400, "malformed multipart body")
    parts = msg.get_payload()
    if not isinstance(parts, list) or not parts:
        raise ApiError(400, "malformed multipart body")
    fields = {}
    for part in parts:
        disp = part.get("Content-Disposition", "")
        if not disp:
            continue
        name = part.get_param("name", header="content-disposition")
        if name is None:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True)
        if payload is None:
            payload = b""
        fields.setdefault(name, (filename, payload))
    return fields


def upload(content_type, body, params):
    mime = content_type.split(";", 1)[0].strip().lower()
    if not mime.startswith("multipart/"):
        raise ApiError(415, "upload requires multipart/form-data")
    fields = parse_multipart(content_type, body)
    field = fields.get("file") or fields.get("attachment")
    if field is None:
        raise ApiError(400, "missing file field (expected 'file' or 'attachment')")
    filename, data = field
    check_size(len(data))
    charset = None
    charset_err = None
    cs = params.get("charset")
    if not cs and "charset" in fields:
        try:
            cs = [fields["charset"][1].decode("utf-8")]
        except UnicodeDecodeError:
            charset_err = ApiError(400, "malformed charset")
    if cs:
        try:
            charset = normalize_charset(cs[0])
        except ApiError as e:
            charset_err = e
    # charset applies only to text CSV sources; ignore it for spreadsheets
    if charset_err is not None and detect_format(data, filename) == "csv":
        raise charset_err
    parsed = ingest(data, charset, filename)
    ds_id = hashlib.sha256(b"upload:" + data).hexdigest()[:16]
    return register(ds_id, parsed, "upload:%s" % (filename or ""))


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
NONNEG_INT_RE = re.compile(r"^[0-9]+$")


def _single(params, name):
    values = params.get(name)
    if values is None:
        return None
    if len(values) != 1:
        raise ApiError(400, "parameter %s may only be specified once" % name)
    return values[0]


def _sort_key(value):
    if isinstance(value, (int, float)):
        return (0, value, "")
    return (1, 0, str(value))


def parse_controls(params):
    for name in CONTROL_PARAMS:
        _single(params, name)
    ctl = {}
    size = _single(params, "_size")
    if size is None:
        ctl["size"] = ROW_LIMIT
    else:
        if not NONNEG_INT_RE.match(size) or int(size) <= 0:
            raise ApiError(400, "_size must be a positive integer")
        ctl["size"] = int(size)
    offset = _single(params, "_offset")
    if offset is None:
        ctl["offset"] = 0
    else:
        if not NONNEG_INT_RE.match(offset):
            raise ApiError(400, "_offset must be a non-negative integer")
        ctl["offset"] = int(offset)
    shape = _single(params, "_shape")
    if shape is None:
        shape = "lists"
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects'")
    ctl["shape"] = shape
    for name in ("_rowid", "_total"):
        v = _single(params, name)
        if v is not None and v != "hide":
            raise ApiError(400, "%s only accepts the value 'hide'" % name)
        ctl[name[1:] + "_hide"] = v == "hide"
    ctl["sort"] = _single(params, "_sort")
    ctl["sort_desc"] = _single(params, "_sort_desc")
    for name in ("_sort", "_sort_desc"):
        if ctl[name[1:]] == "":
            raise ApiError(400, "%s requires a column name" % name)
    return ctl


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def _to_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        f = float(str(value).strip())
    except (ValueError, OverflowError):
        return None
    if f != f:
        return None
    return f


def parse_filters(params, columns):
    """Return a list of (column_index, comparator, value) filters."""
    filters = []
    for key in params:
        if key.startswith("_") or "__" not in key:
            continue
        values = params[key]
        if len(values) != 1:
            raise ApiError(400, "duplicate filter key: %s" % key)
        col, comp = key.rsplit("__", 1)
        if comp not in COMPARATORS:
            raise ApiError(400, "invalid comparator %r in filter %s (expected one of %s)"
                           % (comp, key, "|".join(COMPARATORS)))
        if col not in columns:
            raise ApiError(400, "unknown filter column: %s" % col)
        value = values[0]
        if comp in ("less", "greater"):
            num = _to_number(value)
            if num is None:
                raise ApiError(400, "filter %s requires a numeric value" % key)
            value = num
        filters.append((columns.index(col), comp, value))
    return filters


def _matches(raw, conv, filters):
    for idx, comp, target in filters:
        raw_v = raw[idx]
        if comp == "exact":
            if raw_v != target:
                return False
        elif comp == "contains":
            if target not in raw_v:
                return False
        else:
            num = _to_number(conv[idx])
            if num is None:
                return False
            if comp == "less":
                if not num < target:
                    return False
            elif not num > target:
                return False
    return True


def select_rows(ds_id, params, start, export=False):
    with DATASETS_LOCK:
        ds = DATASETS.get(ds_id)
    if ds is None:
        raise ApiError(404, "dataset not found")
    params = params or {}
    if export:
        params = {k: v for k, v in params.items()
                  if k not in ("_shape", "_rowid", "_total")}
    ctl = parse_controls(params)
    columns = list(ds["columns"])
    for name in ("_sort", "_sort_desc"):
        col = ctl[name[1:]]
        if col is not None and col not in columns:
            raise ApiError(400, "%s: unknown column %s" % (name, col))

    # (rowid, row) pairs; rowid is the 1-based source-file row number
    # (the header is row 1, so the first data row has rowid 2).
    filters = parse_filters(params or {}, columns)
    if filters:
        deadline = start + QUERY_TIMEOUT
        indexed = []
        for n, (rowid, row, raw) in enumerate(zip(ds["rowids"], ds["rows"], ds["raw"])):
            if n % 1000 == 0 and time.perf_counter() > deadline:
                raise ApiError(400, "query timed out")
            if _matches(raw, row, filters):
                indexed.append((rowid, row, raw))
    else:
        indexed = list(zip(ds["rowids"], ds["rows"], ds["raw"]))
    sort_col, desc = None, False
    if ctl["sort_desc"] is not None:
        sort_col, desc = ctl["sort_desc"], True
    elif ctl["sort"] is not None:
        sort_col = ctl["sort"]
    if sort_col is not None:
        idx = columns.index(sort_col)
        # Python's sort is stable, including with reverse=True.
        indexed = sorted(indexed, key=lambda p: _sort_key(p[1][idx]), reverse=desc)

    total = len(indexed)
    page = indexed[ctl["offset"]:ctl["offset"] + ctl["size"]]
    return columns, ctl, total, page, ds.get("meta")


def query_dataset(ds_id, params=None):
    start = time.perf_counter()
    columns, ctl, total, page, meta = select_rows(ds_id, params, start)
    if ctl["shape"] == "objects":
        rows = []
        for rowid, r, _raw in page:
            obj = {} if ctl["rowid_hide"] else {"rowid": rowid}
            for c, v in zip(columns, r):
                obj.setdefault(c, v)
            rows.append(obj)
    else:
        rows = [list(r) for _, r, _raw in page]
    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    result = {"ok": True, "columns": columns, "rows": rows}
    if not ctl["total_hide"]:
        result["total"] = total
    result["query_ms"] = round(elapsed, 3)
    if meta:
        for key in ("dataset_summary", "column_details"):
            if key in meta:
                result[key] = meta[key]
    return result


def export_dataset(ds_id, params=None):
    columns, _ctl, _total, page, _meta = select_rows(ds_id, params, time.perf_counter(), export=True)
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    for _rowid, _r, raw in page:
        writer.writerow(raw)
    return buf.getvalue().encode("utf-8")


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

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

    def _send_bytes(self, status, body, ctype, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            total = 0
            while True:
                line = self.rfile.readline(65537)
                try:
                    size = int(line.split(b";", 1)[0].strip(), 16)
                except ValueError:
                    self.close_connection = True
                    raise ApiError(400, "malformed chunked body")
                if size == 0:
                    while True:
                        trailer = self.rfile.readline(65537)
                        if trailer in (b"\r\n", b"\n", b""):
                            break
                    break
                total += size
                if total > effective_limit() + 1024 * 1024:
                    self.close_connection = True
                    raise ApiError(400, "upload too large")
                chunks.append(self.rfile.read(size))
                self.rfile.readline(65537)
            return b"".join(chunks)
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        try:
            n = int(length)
        except ValueError:
            self.close_connection = True
            raise ApiError(400, "invalid Content-Length")
        if n < 0:
            self.close_connection = True
            raise ApiError(400, "invalid Content-Length")
        if n > effective_limit() + 1024 * 1024:
            self.close_connection = True
            raise ApiError(400, "upload too large")
        return self.rfile.read(n)

    def _origin_allowed(self):
        """Return True if the request passes the origin allowlist; else send 403."""
        if ORIGIN_ALLOWLIST is None:
            return True
        referer = self.headers.get("Referer")
        if referer is None or not referer.strip():
            self._read_body_quietly()
            self._error(403, "forbidden: missing Referer header")
            return False
        host = referer_hostname(referer.strip())
        if host is None:
            self._read_body_quietly()
            self._error(403, "forbidden: invalid Referer header")
            return False
        if not host_allowed(host, ORIGIN_ALLOWLIST):
            self._read_body_quietly()
            self._error(403, "forbidden: origin %s is not allowed" % host)
            return False
        return True

    def _endpoint_result(self, result):
        if REQUIRE_TLS and isinstance(result.get("endpoint"), str) \
                and result["endpoint"].startswith("/"):
            host = (self.headers.get("Host") or "").strip()
            if not host:
                addr, port = self.server.server_address[:2]
                host = "%s:%d" % (addr, port)
            result = dict(result)
            result["endpoint"] = "https://%s%s" % (host, result["endpoint"])
        return result

    def do_POST(self):
        if not self._origin_allowed():
            return
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if len(path) > 1 and path.endswith("/"):
                path = path.rstrip("/")
            if path != "/upload":
                self._read_body_quietly()
                self._method_not_allowed()
                return
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            body = self._read_body()
            ctype = self.headers.get("Content-Type") or ""
            self._send(200, self._endpoint_result(upload(ctype, body, params)))
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, "internal error: %s" % e)

    def _read_body_quietly(self):
        try:
            self._read_body()
        except ApiError:
            self.close_connection = True

    def _error(self, status, message):
        self._send(status, {"ok": False, "error": message})

    def do_OPTIONS(self):
        if not self._origin_allowed():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._origin_allowed():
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
            m = re.match(r"^/datasets/([^/]+)$", path)
            if m:
                self._send(200, query_dataset(urllib.parse.unquote(m.group(1)), params))
                return
            m = re.match(r"^/datasets/([^/]+)/export$", path)
            if m:
                ds_id = urllib.parse.unquote(m.group(1))
                body = export_dataset(ds_id, params)
                self._send_bytes(200, body, "text/csv",
                                 {"Content-Disposition": 'attachment; filename="%s.csv"' % ds_id})
                return
            if path == "/upload":
                raise ApiError(405, "method not allowed")
            raise ApiError(404, "not found")
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, "internal error: %s" % e)

    def do_HEAD(self):
        self.do_GET()

    def _method_not_allowed(self):
        if self.command != "POST" and not self._origin_allowed():
            return
        if self.command not in ("POST",):
            self._read_body_quietly()
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path in ("/convert", "/upload") or re.match(r"^/datasets/[^/]+(/export)?$", path):
            self._error(405, "method not allowed")
        else:
            self._error(404, "not found")

    do_PUT = do_DELETE = do_PATCH = _method_not_allowed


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
    global CACHE_ENABLED, MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST, REQUIRE_TLS, STORAGE_DIR
    try:
        cfg = load_config(os.environ)
        storage = init_storage(cfg["STORAGE_DIR"])
    except ConfigError as e:
        print("datagate: configuration error: %s" % e, file=sys.stderr)
        return 2
    CACHE_ENABLED = cfg["CACHE_ENABLED"]
    MAX_SOURCE_SIZE = cfg["MAX_SOURCE_SIZE"]
    ORIGIN_ALLOWLIST = cfg["ORIGIN_ALLOWLIST"]
    REQUIRE_TLS = cfg["REQUIRE_TLS"]
    STORAGE_DIR = storage
    try:
        load_datasets()
    except OSError as e:
        print("datagate: cannot read STORAGE_DIR %s: %s" % (storage, e), file=sys.stderr)
        return 2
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
