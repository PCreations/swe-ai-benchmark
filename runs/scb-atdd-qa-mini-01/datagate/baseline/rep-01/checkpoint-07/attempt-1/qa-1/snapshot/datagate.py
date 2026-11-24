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

def dataset_id_for(source, data=b"", fresh=False):
    # URL-sourced dataset ids are derived deterministically from the URL.
    # A forced refresh re-ingests the source into a fresh dataset id so the
    # client can tell a refresh happened (a new endpoint is returned).
    if fresh:
        import uuid
        seed = source + "\0" + uuid.uuid4().hex
        return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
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


def _size_error():
    return ApiError(400, "Source exceeds maximum size of %d bytes" % CONFIG["MAX_SOURCE_SIZE"])


def check_size(n):
    limit = CONFIG.get("MAX_SOURCE_SIZE")
    if limit is not None and n > limit:
        raise _size_error()


def fetch(source):
    req = urllib.request.Request(
        source, headers={"User-Agent": "datagate/1.0", "Accept": "text/csv, */*"}
    )
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            status = getattr(resp, "status", 200)
            if status >= 400:
                raise ApiError(404, "Remote source returned HTTP %d" % status)
            limit = CONFIG.get("MAX_SOURCE_SIZE")
            if limit is None:
                return resp.read()
            clen = resp.headers.get("Content-Length")
            if clen and clen.strip().isdigit() and int(clen) > limit:
                raise _size_error()
            data = resp.read(limit + 1)
            check_size(len(data))
            return data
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


# ---------------------------------------------------------------- spreadsheets

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"
_BINARY_MAGICS = (
    b"%PDF", b"\x89PNG", b"GIF8", b"\xff\xd8\xff", b"\x1f\x8b", b"BZh",
    b"7z\xbc\xaf", b"Rar!", b"PK", b"\x7fELF", b"MZ", b"OggS", b"ID3",
    b"RIFF", b"\x00\x00\x01\x00", b"SQLite format",
)


def detect_format(data):
    if data.startswith(OLE2_MAGIC):
        return "xls"
    if data.startswith(ZIP_MAGIC):
        try:
            import zipfile
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = zf.namelist()
        except Exception:
            raise ApiError(400, "Unsupported format: unreadable archive")
        if any(n.startswith("xl/") for n in names):
            return "xlsx"
        raise ApiError(400, "Unsupported format")
    for magic in _BINARY_MAGICS:
        if data.startswith(magic):
            raise ApiError(400, "Unsupported format")
    return "csv"


def _cell_value(value):
    """Return (converted, raw_string) for a spreadsheet cell."""
    import datetime
    if value is None:
        return "", ""
    if isinstance(value, bool):
        return value, "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return value, str(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value), str(value)
        if value.is_integer() and abs(value) < 2 ** 53:
            return int(value), str(int(value))
        return value, repr(value)
    if isinstance(value, datetime.datetime):
        if value.time() == datetime.time(0):
            s = value.date().isoformat()
        else:
            s = value.isoformat()
        return s, s
    if isinstance(value, (datetime.date, datetime.time)):
        s = value.isoformat()
        return s, s
    s = str(value)
    return s, s


def _tabulate_sheet(grid):
    """grid: iterable of (rowno, [values]). Build dataset tuple."""
    numbered = []
    for recno, values in grid:
        cells = [_cell_value(v) for v in values]
        if not cells or all(raw.strip() == "" for _, raw in cells):
            continue
        numbered.append((recno, cells))
    if len(numbered) < 2:
        raise ApiError(400, "First worksheet requires a header row and at least one data row")
    # Determine width: last non-empty column across all rows.
    width = 0
    for _, cells in numbered:
        for i in range(len(cells) - 1, -1, -1):
            if cells[i][1].strip() != "":
                width = max(width, i + 1)
                break
    columns = [raw for _, raw in numbered[0][1][:width]]
    columns += [""] * (width - len(columns))
    data, raw, rowids = [], [], []
    for recno, cells in numbered[1:]:
        cells = list(cells[:width]) + [("", "")] * (width - len(cells))
        rowids.append(recno)
        data.append([c for c, _ in cells])
        raw.append([r for _, r in cells])
    return columns, data, rowids, raw


def parse_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "Unsupported format: xlsx support unavailable")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise ApiError(400, "Unreadable xlsx file: %s" % e)
    try:
        if not wb.worksheets:
            raise ApiError(400, "Workbook has no worksheets")
        ws = wb.worksheets[0]
        try:
            ws.reset_dimensions()
        except Exception:
            pass
        grid = []
        for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            grid.append((idx, list(row)))
        return _tabulate_sheet(grid)
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(400, "Unreadable xlsx file: %s" % e)
    finally:
        try:
            wb.close()
        except Exception:
            pass


def parse_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ApiError(400, "Unsupported format: xls support unavailable")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except Exception as e:
        raise ApiError(400, "Unreadable xls file: %s" % e)
    try:
        if book.nsheets < 1:
            raise ApiError(400, "Workbook has no worksheets")
        sh = book.sheet_by_index(0)
        grid = []
        for r in range(sh.nrows):
            vals = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                t = cell.ctype
                if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    vals.append(None)
                elif t == xlrd.XL_CELL_BOOLEAN:
                    vals.append(bool(cell.value))
                elif t == xlrd.XL_CELL_ERROR:
                    vals.append(xlrd.error_text_from_code.get(cell.value, "#ERR"))
                elif t == xlrd.XL_CELL_DATE:
                    try:
                        vals.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode))
                    except Exception:
                        vals.append(cell.value)
                else:
                    vals.append(cell.value)
            grid.append((r + 1, vals))
        return _tabulate_sheet(grid)
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(400, "Unreadable xls file: %s" % e)
    finally:
        try:
            book.release_resources()
        except Exception:
            pass


def _check_charset(charset):
    """Return (validated_charset, error) without raising."""
    if charset is None:
        return None, None
    try:
        return validate_charset(charset.strip()), None
    except ApiError as e:
        return None, e


def ingest_bytes(data, charset, charset_error=None, with_format=False):
    if not data:
        raise ApiError(400, "Content is not tabular")
    fmt = detect_format(data)
    if fmt == "xlsx":
        parsed = parse_xlsx(data)
    elif fmt == "xls":
        parsed = parse_xls(data)
    else:
        # charset applies only to text CSV sources
        if charset_error is not None:
            raise charset_error
        text = decode_bytes(data, charset)
        parsed = parse_csv(text)
    return (parsed, fmt) if with_format else parsed


# ---------------------------------------------------------------- enrichment

def _column_type(values):
    kinds = set()
    for v in values:
        if isinstance(v, bool):
            return "text"
        if isinstance(v, int):
            kinds.add("integer")
        elif isinstance(v, float):
            kinds.add("float")
        else:
            return "text"
    if not kinds:
        return "text"
    if kinds == {"integer"}:
        return "integer"
    if kinds == {"float"}:
        return "float"
    return "number"


def compute_enrichment(fmt, parsed):
    """Return metadata dict for an enriched dataset (raises ApiError on failure)."""
    try:
        columns, rows, _rowids, raw = parsed
        summary = {
            "filetype": "excel" if fmt in ("xlsx", "xls") else "csv",
            "row_count": len(rows),
            "column_count": len(columns),
        }
        meta = {"dataset_summary": summary}
        if fmt not in ("xlsx", "xls"):
            details = {}
            for ci, name in enumerate(columns):
                if name in details:
                    continue
                present, distinct, missing = [], set(), 0
                for conv_row, raw_row in zip(rows, raw):
                    rv = raw_row[ci] if ci < len(raw_row) else ""
                    if rv is None or str(rv).strip() == "":
                        missing += 1
                        continue
                    present.append(conv_row[ci] if ci < len(conv_row) else rv)
                    distinct.add(str(rv))
                details[name] = {
                    "type": _column_type(present),
                    "distinct_count": len(distinct),
                    "missing_count": missing,
                }
            meta["column_details"] = details
        return meta
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(500, "Enrichment failed: %s" % e)


def store_dataset(ds_id, source, parsed, meta=None):
    columns, rows, rowids, raw = parsed
    ds = {"source": source, "columns": columns, "rows": rows,
          "rowids": rowids, "raw": raw}
    if meta is not None:
        ds["enriched"] = True
        ds.update(meta)
    with DATASETS_LOCK:
        DATASETS[ds_id] = ds
    persist_dataset(ds_id, ds)
    return 200, {"ok": True, "endpoint": "/datasets/%s" % ds_id}


# ---------------------------------------------------------------- storage

_ID_RE = re.compile(r"^[0-9a-f]{16}$")


def _dataset_path(ds_id):
    d = CONFIG.get("STORAGE_DIR")
    if not d or not _ID_RE.match(ds_id):
        return None
    return os.path.join(d, "%s.json" % ds_id)


def persist_dataset(ds_id, ds):
    path = _dataset_path(ds_id)
    if path is None:
        return
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(ds, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        print("datagate: failed to persist dataset %s: %s" % (ds_id, e), file=sys.stderr)


def load_dataset(ds_id):
    path = _dataset_path(ds_id)
    if path is None or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            ds = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(ds, dict) or "columns" not in ds or "rows" not in ds:
        return None
    ds.setdefault("rowids", list(range(2, len(ds["rows"]) + 2)))
    return ds


def get_dataset(ds_id):
    with DATASETS_LOCK:
        ds = DATASETS.get(ds_id)
    if ds is not None:
        return ds
    ds = load_dataset(ds_id)
    if ds is not None:
        with DATASETS_LOCK:
            ds = DATASETS.setdefault(ds_id, ds)
    return ds


def load_all_datasets():
    d = CONFIG.get("STORAGE_DIR")
    if not d:
        return
    try:
        names = os.listdir(d)
    except OSError:
        return
    for name in names:
        if name.endswith(".json") and _ID_RE.match(name[:-5]):
            ds = load_dataset(name[:-5])
            if ds is not None:
                with DATASETS_LOCK:
                    DATASETS[name[:-5]] = ds


CACHE_ENABLED = True
CONVERT_CACHE = {}  # (source, charset) -> dataset id
_TRUE_VALUES = ("1", "true", "yes", "on")
_FALSE_VALUES = ("0", "false", "no", "off")


def parse_bool_env(name, value, default):
    if value is None:
        return default
    v = value.strip().lower()
    if v in _TRUE_VALUES:
        return True
    if v in _FALSE_VALUES:
        return False
    raise ValueError("Invalid value for %s: %r (expected one of %s)"
                     % (name, value, ", ".join(_TRUE_VALUES + _FALSE_VALUES)))


# ---------------------------------------------------------------- config

DEFAULT_STORAGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".datagate-storage")
CONFIG = {
    "MAX_SOURCE_SIZE": None,
    "ORIGIN_ALLOWLIST": None,
    "REQUIRE_TLS": False,
    "STORAGE_DIR": None,
    "CACHE_ENABLED": True,
}
CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")


class ConfigError(Exception):
    pass


def _unquote(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1].strip()
    return v


def read_config_file(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("Cannot read config file %s: %s" % (path, e))
    values = {}
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        if stripped.lower().startswith("export "):
            stripped = stripped[7:].lstrip()
        if "=" not in stripped:
            raise ConfigError("Invalid config line %d in %s: expected KEY=VALUE" % (lineno, path))
        key, _, value = stripped.partition("=")
        key = key.strip()
        if not key or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            raise ConfigError("Invalid config key on line %d in %s" % (lineno, path))
        values[key.upper()] = _unquote(value)
    return values


def _parse_size(value):
    v = value.strip()
    if v == "":
        return None
    if not re.match(r"^\+?[0-9]+$", v):
        raise ConfigError("Invalid value for MAX_SOURCE_SIZE: %r (expected a non-negative integer)" % value)
    return int(v)


def _normalize_suffix(item):
    s = item.strip().lower()
    if s.startswith("*."):
        s = s[2:]
    s = s.strip(".")
    return s


_SUFFIX_RE = re.compile(r"^[a-z0-9_]([a-z0-9_\-]*[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_\-]*[a-z0-9_])?)*$")


def _parse_allowlist(value):
    items = [i for i in (x.strip() for x in value.split(",")) if i]
    if not items:
        return None
    out = []
    for item in items:
        s = _normalize_suffix(item)
        if s and not _SUFFIX_RE.match(s):
            try:
                s = s.encode("idna").decode("ascii")
            except UnicodeError:
                s = ""
        if not s or not _SUFFIX_RE.match(s):
            raise ConfigError("Invalid ORIGIN_ALLOWLIST entry: %r" % item)
        out.append(s)
    return out


def build_config(environ):
    raw = {}
    path = environ.get("DATAGATE_CONFIG")
    if path is not None and path.strip() != "":
        file_values = read_config_file(path.strip())
        for k in CONFIG_KEYS:
            if k in file_values:
                raw[k] = file_values[k]
    for k in CONFIG_KEYS:
        if k in environ:
            raw[k] = environ[k]
    cfg = {
        "MAX_SOURCE_SIZE": None,
        "ORIGIN_ALLOWLIST": None,
        "REQUIRE_TLS": False,
        "STORAGE_DIR": DEFAULT_STORAGE_DIR,
        "CACHE_ENABLED": True,
    }
    if "MAX_SOURCE_SIZE" in raw:
        cfg["MAX_SOURCE_SIZE"] = _parse_size(raw["MAX_SOURCE_SIZE"])
    if "ORIGIN_ALLOWLIST" in raw:
        cfg["ORIGIN_ALLOWLIST"] = _parse_allowlist(raw["ORIGIN_ALLOWLIST"])
    for k in ("REQUIRE_TLS", "CACHE_ENABLED"):
        if k in raw:
            try:
                cfg[k] = parse_bool_env(k, raw[k], cfg[k])
            except ValueError as e:
                raise ConfigError(str(e))
    if "STORAGE_DIR" in raw and raw["STORAGE_DIR"].strip() != "":
        cfg["STORAGE_DIR"] = os.path.abspath(os.path.expanduser(raw["STORAGE_DIR"].strip()))
    d = cfg["STORAGE_DIR"]
    try:
        os.makedirs(d, exist_ok=True)
    except OSError as e:
        raise ConfigError("Cannot create STORAGE_DIR %s: %s" % (d, e))
    if not os.path.isdir(d) or not os.access(d, os.W_OK | os.X_OK):
        raise ConfigError("STORAGE_DIR %s is not a writable directory" % d)
    return cfg


def origin_allowed(referer, allowlist):
    """Return None if allowed, else an error message."""
    if referer is None or referer.strip() == "":
        return "Missing Referer header"
    try:
        host = urllib.parse.urlsplit(referer.strip()).hostname
    except ValueError:
        host = None
    if not host:
        return "Invalid Referer header"
    host = host.lower().rstrip(".")
    for suffix in allowlist:
        if host == suffix or host.endswith("." + suffix):
            return None
    return "Referer origin not allowed: %s" % host


def handle_convert(params, pairs=()):
    force_count = sum(1 for k, _ in pairs if k == "force")
    if force_count > 1:
        raise ApiError(400, "Parameter force may only be specified once")
    force = force_count == 1
    enrich_values = [v for k, v in pairs if k == "enrich"]
    enrich = bool(enrich_values) and all(v == "yes" for v in enrich_values)
    source = params.get("source")
    if source is None or source.strip() == "":
        raise ApiError(400, "Missing required parameter: source")
    validate_url(source)
    charset, charset_error = _check_charset(params.get("charset"))
    cache_key = (source, charset)
    if CACHE_ENABLED and not force and charset_error is None:
        with DATASETS_LOCK:
            ds_id = CONVERT_CACHE.get(cache_key)
        cached = get_dataset(ds_id) if ds_id is not None else None
        hit = cached is not None and cached.get("source") == source
        if hit and enrich and not cached.get("enriched"):
            hit = False  # upgrade: re-ingest with enrichment
        if hit:
            return 200, {"ok": True, "endpoint": "/datasets/%s" % ds_id}
    try:
        data = fetch(source)
    except ApiError:
        if charset_error is not None:
            raise charset_error
        raise
    parsed, fmt = ingest_bytes(data, charset, charset_error, with_format=True)
    meta = compute_enrichment(fmt, parsed) if enrich else None
    ds_id = dataset_id_for(source, data, fresh=force)
    result = store_dataset(ds_id, source, parsed, meta)
    with DATASETS_LOCK:
        # Only one cache entry per source/dataset: the latest ingestion wins.
        for k in [k for k, v in CONVERT_CACHE.items() if v == ds_id or k[0] == source]:
            del CONVERT_CACHE[k]
        if CACHE_ENABLED and charset_error is None:
            CONVERT_CACHE[cache_key] = ds_id
    return result


# ---------------------------------------------------------------- upload

def parse_multipart(content_type, body):
    """Return dict name -> (filename, bytes) or raise ApiError(400)."""
    import email.parser
    import email.policy
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, re.I)
    if not m:
        raise ApiError(400, "Malformed multipart body: missing boundary")
    boundary = (m.group(1) or m.group(2)).encode("latin-1", "replace")
    if b"--" + boundary not in body:
        raise ApiError(400, "Malformed multipart body")
    header = b"MIME-Version: 1.0\r\nContent-Type: " + content_type.encode("latin-1", "replace") + b"\r\n\r\n"
    try:
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(header + body)
    except Exception:
        raise ApiError(400, "Malformed multipart body")
    if not msg.is_multipart():
        raise ApiError(400, "Malformed multipart body")
    defects = list(getattr(msg, "defects", []))
    parts = {}
    try:
        payload = msg.get_payload()
        if not isinstance(payload, list) or not payload:
            raise ApiError(400, "Malformed multipart body")
        for part in payload:
            disp = part.get("Content-Disposition")
            if disp is None:
                continue
            name = part.get_param("name", header="content-disposition")
            if name is None:
                continue
            filename = part.get_filename()
            content = part.get_payload(decode=True)
            if content is None:
                raw_payload = part.get_payload()
                content = raw_payload.encode("utf-8") if isinstance(raw_payload, str) else b""
            parts.setdefault(str(name), (filename, content))
    except ApiError:
        raise
    except Exception:
        raise ApiError(400, "Malformed multipart body")
    if not parts and defects:
        raise ApiError(400, "Malformed multipart body")
    return parts


def handle_upload(content_type, body, query_params):
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype != "multipart/form-data":
        raise ApiError(415, "Upload requires multipart/form-data")
    parts = parse_multipart(content_type, body)
    field = parts.get("file") or parts.get("attachment")
    if field is None:
        raise ApiError(400, "Missing file field: expected 'file' or 'attachment'")
    filename, data = field
    check_size(len(data or b""))
    charset = query_params.get("charset")
    if charset is None and "charset" in parts:
        charset = parts["charset"][1].decode("utf-8", "replace")
    charset, charset_error = _check_charset(charset)
    parsed = ingest_bytes(data, charset, charset_error)
    ds_id = hashlib.sha256(data).hexdigest()[:16]
    with DATASETS_LOCK:
        for k in [k for k, v in CONVERT_CACHE.items() if v == ds_id]:
            del CONVERT_CACHE[k]
    return store_dataset(ds_id, "upload:%s" % (filename or ""), parsed)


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


def _query(ds_id, start, pairs):
    ds = get_dataset(ds_id)
    if ds is None:
        raise ApiError(404, "Dataset not found")
    columns = list(ds["columns"])
    ctl = _parse_controls(pairs, columns)
    filters = _parse_filters(pairs, columns)
    raw_rows = ds.get("raw") or [["" if c is None else str(c) for c in r] for r in ds["rows"]]
    triples = list(zip(ds["rowids"], ds["rows"], raw_rows))
    if filters:
        deadline = start + QUERY_TIMEOUT
        indexed = []
        for n, (rowid, row, raw) in enumerate(triples):
            if n % 1000 == 0 and time.perf_counter() > deadline:
                raise ApiError(400, "Query timed out")
            if _row_matches(raw, row, filters):
                indexed.append((rowid, row, raw))
    else:
        indexed = triples
    if ctl["sort_col"] is not None:
        ci = columns.index(ctl["sort_col"])
        # Python's sort is stable, including with reverse=True.
        indexed.sort(
            key=lambda item: _sort_key(item[1][ci] if ci < len(item[1]) else None),
            reverse=ctl["sort_desc"],
        )
    total = len(indexed)
    page = indexed[ctl["offset"]:ctl["offset"] + ctl["size"]]
    return columns, ctl, total, page


def handle_export(ds_id, start, pairs=()):
    columns, _ctl, _total, page = _query(ds_id, start, pairs)
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    width = len(columns)
    for _, _, raw in page:
        row = list(raw[:width]) + [""] * (width - len(raw))
        writer.writerow(row)
    return buf.getvalue().encode("utf-8")


def handle_dataset(ds_id, start, pairs=()):
    columns, ctl, total, page = _query(ds_id, start, pairs)
    ds = get_dataset(ds_id) or {}
    page = [(rowid, row) for rowid, row, _ in page]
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
    if ds.get("enriched"):
        for key in ("dataset_summary", "column_details"):
            if isinstance(ds.get(key), dict):
                payload[key] = ds[key]
    return 200, payload


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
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

    def _origin_denied(self):
        allowlist = CONFIG.get("ORIGIN_ALLOWLIST")
        if not allowlist:
            return False
        msg = origin_allowed(self.headers.get("Referer"), allowlist)
        if msg is None:
            return False
        if self.command in ("POST", "PUT", "PATCH", "DELETE"):
            try:
                self._read_body()
            except ApiError:
                self.close_connection = True
        self._send(403, {"ok": False, "error": msg})
        return True

    def _absolutize(self, status, payload):
        if status == 200 and CONFIG.get("REQUIRE_TLS") and isinstance(payload, dict) \
                and isinstance(payload.get("endpoint"), str) and payload["endpoint"].startswith("/"):
            host = (self.headers.get("Host") or "").strip()
            if not host:
                addr = self.server.server_address
                host = "%s:%d" % (addr[0], addr[1])
            payload = dict(payload)
            payload["endpoint"] = "https://%s%s" % (host, payload["endpoint"])
        return status, payload

    def do_OPTIONS(self):
        if self._origin_denied():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        start = time.perf_counter()
        if self._origin_denied():
            return
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            params = {}
            pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            for k, v in pairs:
                params.setdefault(k, v)
            if path.rstrip("/") == "/convert":
                status, payload = self._absolutize(*handle_convert(params, pairs))
            elif _export_id(path) is not None:
                body = handle_export(_export_id(path), start, pairs)
                self._send_csv(_export_id(path), body)
                return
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

    def _send_csv(self, ds_id, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/csv")
        self.send_header("Content-Disposition", 'attachment; filename="%s.csv"' % ds_id)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            while True:
                line = self.rfile.readline()
                if not line:
                    break
                try:
                    n = int(line.split(b";", 1)[0].strip() or b"0", 16)
                except ValueError:
                    raise ApiError(400, "Malformed chunked body")
                if n == 0:
                    while True:
                        trailer = self.rfile.readline()
                        if not trailer or trailer in (b"\r\n", b"\n"):
                            break
                    break
                chunks.append(self.rfile.read(n))
                self.rfile.readline()
            return b"".join(chunks)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            raise ApiError(400, "Invalid Content-Length")
        return self.rfile.read(length) if length > 0 else b""

    def _method_not_found(self):
        if self._origin_denied():
            return
        try:
            self._read_body()
        except ApiError:
            pass
        self._send(404, {"ok": False, "error": "Not found"})

    def do_POST(self):
        if self._origin_denied():
            return
        try:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path.rstrip("/") != "/upload":
                return self._method_not_found()
            body = self._read_body()
            params = {}
            for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
                params.setdefault(k, v)
            status, payload = self._absolutize(
                *handle_upload(self.headers.get("Content-Type"), body, params))
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "Internal error: %s" % e}
        self._send(status, payload)

    do_PUT = do_DELETE = do_PATCH = _method_not_found


def _export_id(path):
    parts = path.split("/")
    if len(parts) == 4 and parts[0] == "" and parts[1] == "datasets" and parts[2] and parts[3] == "export":
        return parts[2]
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command")
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    global CACHE_ENABLED
    try:
        cfg = build_config(os.environ)
    except ConfigError as e:
        print("datagate: invalid configuration: %s" % e, file=sys.stderr)
        return 2
    CONFIG.update(cfg)
    CACHE_ENABLED = cfg["CACHE_ENABLED"]
    if args.command != "start":
        parser.print_help()
        return 2
    load_all_datasets()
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
