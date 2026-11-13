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

DEFAULT_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 200 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

_DATASETS = {}
_LOCK = threading.Lock()
# Conversion cache: (source, charset) -> dataset id
_CACHE = {}
CACHE_ENABLED = True

_TRUE_VALUES = ("1", "true", "yes", "on")
_FALSE_VALUES = ("0", "false", "no", "off")


def parse_bool_env(value):
    v = value.strip().lower()
    if v in _TRUE_VALUES:
        return True
    if v in _FALSE_VALUES:
        return False
    raise ValueError(value)

# ---------------------------------------------------------------- config

MAX_SOURCE_SIZE = None
ORIGIN_ALLOWLIST = None
REQUIRE_TLS = False
STORAGE_DIR = None

CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS",
               "STORAGE_DIR", "CACHE_ENABLED")


class ConfigError(Exception):
    pass


def read_config_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    values = {}
    for lineno, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if "=" not in line:
            raise ConfigError("config file %s line %d: expected KEY=VALUE"
                              % (path, lineno))
        key, _, value = line.partition("=")
        key = key.strip()
        if key.lower().startswith("export "):
            key = key[7:].strip()
        if not key:
            raise ConfigError("config file %s line %d: empty key" % (path, lineno))
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def _parse_size(value):
    v = value.strip()
    if v == "":
        return None
    if not re.match(r"^\+?[0-9]+$", v):
        raise ConfigError("invalid MAX_SOURCE_SIZE value: %r (expected a "
                          "non-negative integer number of bytes)" % value)
    return int(v)


def _parse_list(value):
    items = []
    for part in value.split(","):
        part = part.strip().strip(".").lower()
        if part:
            items.append(part)
    return items or None


def _parse_bool(name, value):
    try:
        return parse_bool_env(value)
    except ValueError:
        raise ConfigError("invalid %s value: %r (expected one of "
                          "1/true/yes/on or 0/false/no/off)" % (name, value))


def load_config(environ=None):
    environ = os.environ if environ is None else environ
    merged = {}
    path = environ.get("DATAGATE_CONFIG")
    if path is not None and path.strip() != "":
        merged.update(read_config_file(path.strip()))
    for key in CONFIG_KEYS:
        if key in environ:
            merged[key] = environ[key]
    cfg = {
        "MAX_SOURCE_SIZE": None,
        "ORIGIN_ALLOWLIST": None,
        "REQUIRE_TLS": False,
        "STORAGE_DIR": None,
        "CACHE_ENABLED": True,
    }
    if "MAX_SOURCE_SIZE" in merged:
        cfg["MAX_SOURCE_SIZE"] = _parse_size(merged["MAX_SOURCE_SIZE"])
    if "ORIGIN_ALLOWLIST" in merged:
        cfg["ORIGIN_ALLOWLIST"] = _parse_list(merged["ORIGIN_ALLOWLIST"])
    if "REQUIRE_TLS" in merged:
        cfg["REQUIRE_TLS"] = _parse_bool("REQUIRE_TLS", merged["REQUIRE_TLS"])
    if "CACHE_ENABLED" in merged:
        cfg["CACHE_ENABLED"] = _parse_bool("CACHE_ENABLED", merged["CACHE_ENABLED"])
    if "STORAGE_DIR" in merged and merged["STORAGE_DIR"].strip():
        cfg["STORAGE_DIR"] = os.path.abspath(
            os.path.expanduser(merged["STORAGE_DIR"].strip()))
    return cfg


def host_allowed(host, allowlist):
    host = host.strip().rstrip(".").lower()
    if not host:
        return False
    for suffix in allowlist:
        if host == suffix or host.endswith("." + suffix):
            return True
    return False


def check_referer(referer):
    if ORIGIN_ALLOWLIST is None:
        return
    if referer is None or not referer.strip():
        raise ApiError(403, "missing Referer header")
    try:
        host = urllib.parse.urlsplit(referer.strip()).hostname
    except ValueError:
        host = None
    if not host or not host_allowed(host, ORIGIN_ALLOWLIST):
        raise ApiError(403, "referer origin not allowed")


# ---------------------------------------------------------------- storage

def _ds_path(ds_id):
    if STORAGE_DIR is None or not re.match(r"^[A-Za-z0-9_-]+$", ds_id):
        return None
    return os.path.join(STORAGE_DIR, ds_id + ".json")


def store_dataset(ds_id, ds):
    with _LOCK:
        _DATASETS[ds_id] = ds
    path = _ds_path(ds_id)
    if path is None:
        return
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(ds, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def get_dataset(ds_id):
    with _LOCK:
        ds = _DATASETS.get(ds_id)
    if ds is not None:
        return ds
    path = _ds_path(ds_id)
    if path is None or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            ds = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(ds, dict) or "columns" not in ds or "rows" not in ds:
        return None
    with _LOCK:
        _DATASETS.setdefault(ds_id, ds)
    return ds


def has_dataset(ds_id):
    return get_dataset(ds_id) is not None


csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- helpers

def dataset_id_for(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(400, "invalid source URL")
    try:
        host = parsed.hostname
        parsed.port  # may raise ValueError for bad ports
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


def validate_charset(charset):
    if not charset or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]*$", charset):
        raise ApiError(400, "unsupported or malformed charset")
    try:
        info = codecs.lookup(charset)
    except (LookupError, ValueError):
        raise ApiError(400, "unsupported or malformed charset")
    # Reject non-text codecs (e.g. base64, zlib).
    if getattr(info, "_is_text_encoding", True) is False:
        raise ApiError(400, "unsupported or malformed charset")
    return info.name


def fetch(source, limit=None):
    req = urllib.request.Request(
        source, headers={"User-Agent": "datagate/1.0", "Accept": "text/csv, */*"}
    )
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            cap = MAX_BYTES if limit is None else min(MAX_BYTES, limit)
            data = resp.read(cap + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, "remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "source unreachable: %s" % getattr(e, "reason", e))
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, "source unreachable: %s" % e)
    if limit is not None and len(data) > limit:
        raise ApiError(400, "source exceeds maximum size of %d bytes" % limit)
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source too large")
    return data


def detect_and_decode(data):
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
                return data.decode(enc)
            except UnicodeDecodeError:
                break
    # UTF-16 without BOM heuristic: many NUL bytes at alternating positions.
    if len(data) >= 4 and b"\x00" in data[:200]:
        sample = data[:200]
        even_nuls = sample[0::2].count(0)
        odd_nuls = sample[1::2].count(0)
        half = len(sample) / 2
        for enc, cond in (("utf-16-le", odd_nuls > half * 0.6),
                          ("utf-16-be", even_nuls > half * 0.6)):
            if cond:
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


def decode(data, charset):
    if charset is None:
        return detect_and_decode(data)
    try:
        text = data.decode(charset)
    except (UnicodeDecodeError, LookupError):
        raise ApiError(400, "content cannot be decoded with charset %s" % charset)
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def _parse(text, delim, max_rows=None):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim,
                        quotechar='"', strict=False)
    rows = []
    for row in reader:
        if not row or all(c.strip() == "" for c in row):
            continue
        rows.append(row)
        if max_rows is not None and len(rows) >= max_rows:
            break
    return rows


def infer_delimiter(text):
    best = None
    best_score = None
    for delim in CANDIDATE_DELIMITERS:
        try:
            rows = _parse(text, delim, max_rows=50)
        except csv.Error:
            continue
        if len(rows) < 2:
            continue
        ncols = len(rows[0])
        if ncols < 2:
            continue
        matches = sum(1 for r in rows[1:] if len(r) == ncols)
        consistency = matches / float(len(rows) - 1)
        score = (consistency, ncols)
        if best_score is None or score > best_score:
            best, best_score = delim, score
    if best is None or best_score[0] < 0.5:
        return None
    return best


_INT_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)$")
_DEC_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)?\.[0-9]+$|^[+-]?(0|[1-9][0-9]*)\.[0-9]*$")
_EXP_RE = re.compile(r"^[+-]?(0|[1-9][0-9]*)(\.[0-9]+)?[eE][+-]?[0-9]+$")


def convert_value(raw):
    s = raw.strip()
    if _INT_RE.match(s):
        return int(s)
    if _DEC_RE.match(s) or _EXP_RE.match(s):
        try:
            v = float(s)
        except ValueError:
            return raw
        if v != v or v in (float("inf"), float("-inf")):
            return raw
        return v
    return raw


def looks_non_tabular(text):
    head = text.lstrip()[:512].lower()
    if head.startswith(("<!doctype", "<html", "<?xml", "<")):
        return True
    if head.startswith(("{", "[")):
        try:
            json.loads(text)
            return True
        except ValueError:
            pass
    if "\x00" in text[:4096]:
        return True
    return False


# ---------------------------------------------------------------- formats

XLS_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"


def detect_format(data, filename=None):
    if data.startswith(XLS_MAGIC):
        return "xls"
    if data.startswith(ZIP_MAGIC) or data.startswith(b"PK\x05\x06"):
        try:
            import zipfile

            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except Exception:
            raise ApiError(400, "unsupported or unrecognized file format")
        if "xl/workbook.xml" in names or any(n.startswith("xl/") for n in names):
            return "xlsx"
        raise ApiError(400, "unsupported or unrecognized file format")
    return "csv"


def _cell_value(v):
    """Return (typed_value, raw_string) for a spreadsheet cell."""
    import datetime

    if v is None:
        return "", ""
    if isinstance(v, bool):
        return v, "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return v, str(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v), str(v)
        if v.is_integer() and abs(v) < 2 ** 53:
            return int(v), str(int(v))
        return v, repr(v)
    if isinstance(v, datetime.datetime):
        if v.time() == datetime.time(0):
            s = v.date().isoformat()
        else:
            s = v.isoformat()
        return s, s
    if isinstance(v, (datetime.date, datetime.time)):
        s = v.isoformat()
        return s, s
    s = str(v)
    return convert_value(s), s


def _read_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xlsx support is not available")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ApiError(400, "content is not a valid xlsx workbook")
    try:
        if not wb.worksheets:
            raise ApiError(400, "content is not tabular")
        ws = wb.worksheets[0]
        try:
            ws.reset_dimensions()
        except Exception:
            pass
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    except ApiError:
        raise
    except Exception:
        raise ApiError(400, "content is not a valid xlsx workbook")
    finally:
        try:
            wb.close()
        except Exception:
            pass
    return rows


def _read_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xls support is not available")
    try:
        book = xlrd.open_workbook(file_contents=data)
        if book.nsheets < 1:
            raise ApiError(400, "content is not tabular")
        sh = book.sheet_by_index(0)
        rows = []
        for r in range(sh.nrows):
            out = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                t = cell.ctype
                if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    out.append(None)
                elif t == xlrd.XL_CELL_BOOLEAN:
                    out.append(bool(cell.value))
                elif t == xlrd.XL_CELL_ERROR:
                    out.append(None)
                elif t == xlrd.XL_CELL_DATE:
                    try:
                        out.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode))
                    except Exception:
                        out.append(cell.value)
                else:
                    out.append(cell.value)
            rows.append(out)
    except ApiError:
        raise
    except Exception:
        raise ApiError(400, "content is not a valid xls workbook")
    return rows


def build_sheet_dataset(rows):
    def empty(v):
        return v is None or (isinstance(v, str) and v.strip() == "")

    rows = [r for r in rows if r and not all(empty(v) for v in r)]
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular")
    width = max(len(r) for r in rows)
    rows = [list(r) + [None] * (width - len(r)) for r in rows]
    # trim trailing columns that are entirely empty
    while width > 0 and all(empty(r[width - 1]) for r in rows):
        width -= 1
    if width == 0:
        raise ApiError(400, "content is not tabular")
    rows = [r[:width] for r in rows]
    columns = [_cell_value(v)[1].strip() for v in rows[0]]
    data, raw = [], []
    for r in rows[1:]:
        typed, strs = [], []
        for v in r:
            t, s = _cell_value(v)
            typed.append(t)
            strs.append(s)
        data.append(typed)
        raw.append(strs)
    return {"columns": columns, "rows": data, "raw": raw}


def ingest(data, charset, filename=None):
    fmt = detect_format(data, filename)
    if fmt == "xlsx":
        ds = build_dataset_from_rows_or_fail(_read_xlsx(data))
    elif fmt == "xls":
        ds = build_dataset_from_rows_or_fail(_read_xls(data))
    else:
        ds = build_dataset(decode(data, charset))
    ds["format"] = "excel" if fmt in ("xlsx", "xls") else "csv"
    return ds


def _is_missing(raw):
    return raw is None or (isinstance(raw, str) and raw.strip() == "")


def compute_enrichment(ds):
    """Compute enrichment metadata for an ingested dataset."""
    columns = ds["columns"]
    rows = ds["rows"]
    raw_rows = ds.get("raw") or [[str(v) for v in r] for r in rows]
    fmt = ds.get("format", "csv")
    summary = {
        "filetype": fmt,
        "row_count": len(rows),
        "column_count": len(columns),
    }
    meta = {"dataset_summary": summary}
    if fmt != "csv":
        return meta
    details = {}
    for i, name in enumerate(columns):
        if name in details:
            continue  # duplicate column names: keep the first occurrence
        missing = 0
        distinct = set()
        kinds = set()
        for r, rr in zip(rows, raw_rows):
            raw = rr[i] if i < len(rr) else ""
            if _is_missing(raw):
                missing += 1
                continue
            distinct.add(raw.strip())
            v = r[i] if i < len(r) else raw
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                kinds.add("text")
            elif isinstance(v, int):
                kinds.add("integer")
            else:
                kinds.add("float")
        if not kinds or "text" in kinds:
            typ = "text"
        elif kinds == {"integer"}:
            typ = "integer"
        elif kinds == {"float"}:
            typ = "float"
        else:
            typ = "number"
        details[name] = {"type": typ, "distinct_count": len(distinct),
                         "missing_count": missing}
    meta["column_details"] = details
    return meta


def build_dataset_from_rows_or_fail(rows):
    return build_sheet_dataset(rows)


def parse_multipart(content_type, body):
    """Return dict name -> (filename, bytes). Raise ApiError on problems."""
    ctype, _, rest = content_type.partition(";")
    if ctype.strip().lower() != "multipart/form-data":
        raise ApiError(415, "request must be multipart/form-data")
    boundary = None
    for part in rest.split(";"):
        k, _, v = part.strip().partition("=")
        if k.strip().lower() == "boundary":
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] == '"':
                v = v[1:-1]
            boundary = v
    if not boundary:
        raise ApiError(400, "malformed multipart body: missing boundary")
    delim = b"--" + boundary.encode("latin-1")
    if delim not in body:
        raise ApiError(400, "malformed multipart body")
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
            raise ApiError(400, "malformed multipart body")
        if seg.endswith(b"\r\n"):
            seg = seg[:-2]
        elif seg.endswith(b"\n"):
            seg = seg[:-1]
        sep = seg.find(b"\r\n\r\n")
        sl = 4
        if sep < 0:
            sep = seg.find(b"\n\n")
            sl = 2
        if sep < 0:
            raise ApiError(400, "malformed multipart body")
        head = seg[:sep].decode("utf-8", "replace")
        content = seg[sep + sl:]
        name = filename = None
        for line in re.split(r"\r?\n", head):
            k, _, v = line.partition(":")
            if k.strip().lower() != "content-disposition":
                continue
            m = re.search(r'(?:^|;)\s*name="([^"]*)"', v) or \
                re.search(r'(?:^|;)\s*name=([^;\s]+)', v)
            if m:
                name = m.group(1)
            m = re.search(r'filename="([^"]*)"', v) or re.search(r'filename=([^;\s]+)', v)
            if m:
                filename = m.group(1)
        if name is None:
            raise ApiError(400, "malformed multipart body")
        fields.setdefault(name, (filename, content))
    if not closed:
        raise ApiError(400, "malformed multipart body")
    return fields


def build_dataset(text):
    if looks_non_tabular(text):
        raise ApiError(400, "content is not tabular")
    delim = infer_delimiter(text)
    if delim is None:
        raise ApiError(400, "content is not tabular")
    try:
        rows = _parse(text, delim)
    except csv.Error:
        raise ApiError(400, "content is not tabular")
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular")
    columns = [c.strip() for c in rows[0]]
    ncols = len(columns)
    data = []
    raw = []
    for r in rows[1:]:
        if len(r) < ncols:
            r = r + [""] * (ncols - len(r))
        elif len(r) > ncols:
            r = r[:ncols]
        raw.append(list(r))
        data.append([convert_value(v) for v in r])
    return {"columns": columns, "rows": data, "raw": raw}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc",
                  "_rowid", "_total")


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def _to_float(s):
    try:
        v = float(s.strip())
    except (ValueError, AttributeError):
        return None
    if v != v:
        return None
    return v


def parse_filters(params, columns):
    """Return a list of (col_index, comparator, value, numeric_value)."""
    filters = []
    for key, vals in params.items():
        if key.startswith("_") or "__" not in key:
            continue
        col, comp = key.rsplit("__", 1)
        if comp not in COMPARATORS:
            raise ApiError(400, "invalid comparator '%s' in filter %s (expected one of: %s)"
                           % (comp, key, ", ".join(COMPARATORS)))
        if len(vals) > 1:
            raise ApiError(400, "duplicate filter key: %s" % key)
        if col not in columns:
            raise ApiError(400, "unknown column for filter %s: %s" % (key, col))
        value = vals[0]
        num = None
        if comp in ("less", "greater"):
            num = _to_float(value)
            if num is None:
                raise ApiError(400, "filter %s requires a numeric value, got '%s'"
                               % (key, value))
        filters.append((columns.index(col), comp, value, num))
    return filters


def _match(cell, comp, value, num):
    if comp == "exact":
        return cell == value
    if comp == "contains":
        return value in cell
    v = _to_float(cell)
    if v is None:
        return False
    if comp == "less":
        return v < num
    return v > num


def _sort_key(v):
    # Empty < numbers < text (similar to SQLite NULL < numeric < text).
    if isinstance(v, bool):
        return (1, float(v), "")
    if isinstance(v, (int, float)):
        return (1, v, "")
    if v == "":
        return (0, 0, "")
    return (2, 0, v)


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

    def _error(self, status, message):
        self._send(status, {"ok": False, "error": message})

    def _access_ok(self, drain=False):
        try:
            check_referer(self.headers.get("Referer"))
        except ApiError as e:
            if drain:
                self._drain()
            self._error(e.status, e.message)
            return False
        return True

    def _endpoint(self, ds_id):
        rel = "/datasets/%s" % ds_id
        if not REQUIRE_TLS:
            return rel
        host = (self.headers.get("Host") or "").strip()
        if not host:
            addr = self.server.server_address
            host = "%s:%d" % (addr[0], addr[1])
        return "https://%s%s" % (host, rel)

    def do_OPTIONS(self):
        if not self._access_ok(drain=True):
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._access_ok(drain=True):
            return
        try:
            self._route()
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, "internal error: %s" % e)

    do_HEAD = do_GET

    def _other(self):
        if not self._access_ok(drain=True):
            return
        self._drain()
        self._error(405, "method not allowed")

    def do_POST(self):
        if not self._access_ok(drain=True):
            return
        try:
            path = urllib.parse.urlsplit(self.path).path
            if len(path) > 1:
                path = path.rstrip("/")
            if path != "/upload":
                self._drain()
                raise ApiError(405 if self._known_path(path) else 404,
                               "method not allowed" if self._known_path(path)
                               else "not found")
            self._upload()
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, "internal error: %s" % e)

    def _known_path(self, path):
        return path == "/convert" or bool(re.match(r"^/datasets/[^/]+(/export)?$", path))

    def _drain(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if 0 < n <= MAX_BYTES:
            self.rfile.read(n)

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            total = 0
            while True:
                line = self.rfile.readline(65537)
                if not line:
                    break
                try:
                    n = int(line.split(b";")[0].strip(), 16)
                except ValueError:
                    raise ApiError(400, "malformed chunked body")
                if n == 0:
                    while True:
                        l2 = self.rfile.readline(65537)
                        if not l2 or l2 in (b"\r\n", b"\n"):
                            break
                    break
                total += n
                if total > MAX_BYTES:
                    raise ApiError(400, "upload too large")
                chunks.append(self.rfile.read(n))
                self.rfile.readline(65537)
            return b"".join(chunks)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "invalid Content-Length")
        if n < 0:
            raise ApiError(400, "invalid Content-Length")
        if n > MAX_BYTES:
            raise ApiError(400, "upload too large")
        return self.rfile.read(n) if n else b""

    def _upload(self):
        ctype = self.headers.get("Content-Type") or ""
        if ctype.split(";")[0].strip().lower() != "multipart/form-data":
            self._drain()
            self.close_connection = True
            raise ApiError(415, "request must be multipart/form-data")
        body = self._read_body()
        fields = parse_multipart(ctype, body)
        entry = fields.get("file") or fields.get("attachment")
        if entry is None:
            raise ApiError(400, "missing file field: expected 'file' or 'attachment'")
        filename, data = entry
        if MAX_SOURCE_SIZE is not None and len(data) > MAX_SOURCE_SIZE:
            raise ApiError(400, "file exceeds maximum size of %d bytes"
                           % MAX_SOURCE_SIZE)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query,
                                       keep_blank_values=True)
        charset = None
        if "charset" in params:
            charset = validate_charset(params["charset"][0].strip())
        elif "charset" in fields:
            charset = validate_charset(fields["charset"][1].decode("utf-8", "replace").strip())
        ds = ingest(data, charset, filename)
        ds_id = "u" + hashlib.sha256(data).hexdigest()[:15]
        store_dataset(ds_id, ds)
        self._send(200, {"ok": True, "endpoint": self._endpoint(ds_id)})

    do_PUT = do_DELETE = do_PATCH = _other

    def _route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/")
        params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if path == "/convert":
            return self._convert(params)
        m = re.match(r"^/datasets/([^/]+)/export$", path)
        if m:
            return self._dataset(urllib.parse.unquote(m.group(1)), params, export=True)
        m = re.match(r"^/datasets/([^/]+)$", path)
        if m:
            return self._dataset(urllib.parse.unquote(m.group(1)), params)
        if path == "/upload":
            raise ApiError(405, "method not allowed")
        raise ApiError(404, "not found")

    def _convert(self, params):
        sources = params.get("source")
        if not sources or not sources[0].strip():
            raise ApiError(400, "missing required parameter: source")
        source = sources[0]
        validate_url(source.strip())
        force_vals = params.get("force", [])
        if len(force_vals) > 1:
            raise ApiError(400, "parameter force may only be given once")
        force = len(force_vals) == 1
        charset = None
        if "charset" in params:
            charset = validate_charset(params["charset"][0].strip())
        enrich = params.get("enrich") == ["yes"]
        ds_id = dataset_id_for(source)
        key = (source, charset)
        if CACHE_ENABLED and not force:
            with _LOCK:
                cached = _CACHE.get(key) == ds_id
            if cached:
                existing = get_dataset(ds_id)
                if existing is not None and (
                        not enrich or isinstance(existing.get("enrichment"), dict)):
                    self._send(200, {"ok": True, "endpoint": self._endpoint(ds_id)})
                    return
        data = fetch(source.strip(), MAX_SOURCE_SIZE)
        ds = ingest(data, charset)
        if enrich:
            try:
                ds["enrichment"] = compute_enrichment(ds)
            except ApiError:
                raise
            except Exception as e:
                raise ApiError(500, "enrichment failed: %s" % e)
        store_dataset(ds_id, ds)
        with _LOCK:
            # Only the latest ingestion for this source counts as cached.
            for k in [k for k, v in _CACHE.items() if v == ds_id]:
                del _CACHE[k]
            if CACHE_ENABLED:
                _CACHE[key] = ds_id
        self._send(200, {"ok": True, "endpoint": self._endpoint(ds_id)})

    def _dataset(self, ds_id, params, export=False):
        start = time.perf_counter()
        ds = get_dataset(ds_id)
        if ds is None:
            raise ApiError(404, "dataset not found")
        for name in CONTROL_PARAMS:
            if len(params.get(name, [])) > 1:
                raise ApiError(400, "parameter %s may only be given once" % name)

        def one(name):
            vals = params.get(name)
            return vals[0] if vals else None

        size = DEFAULT_LIMIT
        raw = one("_size")
        if raw is not None:
            if not re.match(r"^[0-9]+$", raw) or int(raw) <= 0:
                raise ApiError(400, "_size must be a positive integer")
            size = int(raw)
        offset = 0
        raw = one("_offset")
        if raw is not None:
            if not re.match(r"^[0-9]+$", raw):
                raise ApiError(400, "_offset must be a non-negative integer")
            offset = int(raw)
        shape = one("_shape")
        if shape is None:
            shape = "lists"
        if shape not in ("lists", "objects"):
            raise ApiError(400, "_shape must be 'lists' or 'objects'")
        hide_rowid = hide_total = False
        for name in ("_rowid", "_total"):
            raw = one(name)
            if raw is not None:
                if raw != "hide":
                    raise ApiError(400, "%s only accepts the value 'hide'" % name)
                if name == "_rowid":
                    hide_rowid = True
                else:
                    hide_total = True

        columns = list(ds["columns"])
        sort_col, desc = None, False
        if "_sort_desc" in params:
            sort_col, desc = one("_sort_desc"), True
            pname = "_sort_desc"
        elif "_sort" in params:
            sort_col = one("_sort")
            pname = "_sort"
        filters = parse_filters(params, columns)
        if filters:
            deadline = start + QUERY_TIMEOUT
            raw_rows = ds.get("raw") or [[str(v) for v in r] for r in ds["rows"]]
            indexed = []
            for n, (r, rr) in enumerate(zip(ds["rows"], raw_rows), start=1):
                if (n & 1023) == 0 and time.perf_counter() > deadline:
                    raise ApiError(400, "query timed out")
                if all(_match(rr[i], c, v, x) for i, c, v, x in filters):
                    indexed.append((n, r))
        else:
            indexed = list(enumerate(ds["rows"], start=1))
        if sort_col is not None:
            if sort_col == "":
                raise ApiError(400, "%s requires a column name" % pname)
            if sort_col not in columns:
                raise ApiError(400, "unknown column for %s: %s" % (pname, sort_col))
            idx = columns.index(sort_col)
            indexed.sort(key=lambda item: _sort_key(item[1][idx]), reverse=desc)

        total = len(indexed)
        page = indexed[offset:offset + size]
        if export:
            raw_rows = ds.get("raw")
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\r\n")
            w.writerow(columns)
            for rowid, r in page:
                if raw_rows is not None:
                    w.writerow(raw_rows[rowid - 1])
                else:
                    w.writerow(["" if v is None else v for v in r])
            body = buf.getvalue().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition",
                             'attachment; filename="%s.csv"' % ds_id)
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return
        if shape == "objects":
            rows = []
            for rowid, r in page:
                obj = {}
                if not hide_rowid:
                    obj["rowid"] = rowid
                for c, v in zip(columns, r):
                    obj[c] = v
                rows.append(obj)
        else:
            rows = [list(r) for _, r in page]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        payload = {"ok": True, "columns": columns, "rows": rows}
        if not hide_total:
            payload["total"] = total
        payload["query_ms"] = round(elapsed, 3)
        meta = ds.get("enrichment")
        if isinstance(meta, dict):
            if meta.get("dataset_summary"):
                payload["dataset_summary"] = meta["dataset_summary"]
            if (ds.get("format", "csv") == "csv"
                    and isinstance(meta.get("column_details"), dict)):
                payload["column_details"] = meta["column_details"]
        self._send(200, payload)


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
        cfg = load_config()
    except ConfigError as e:
        print("datagate: %s" % e, file=sys.stderr, flush=True)
        return 2
    CACHE_ENABLED = cfg["CACHE_ENABLED"]
    MAX_SOURCE_SIZE = cfg["MAX_SOURCE_SIZE"]
    ORIGIN_ALLOWLIST = cfg["ORIGIN_ALLOWLIST"]
    REQUIRE_TLS = cfg["REQUIRE_TLS"]
    storage = cfg["STORAGE_DIR"]
    if storage is None:
        import tempfile
        storage = tempfile.mkdtemp(prefix="datagate-")
    try:
        os.makedirs(storage, exist_ok=True)
        if not os.path.isdir(storage) or not os.access(storage, os.W_OK):
            raise OSError("not a writable directory")
    except OSError as e:
        print("datagate: cannot use STORAGE_DIR %s: %s" % (storage, e),
              file=sys.stderr, flush=True)
        return 2
    STORAGE_DIR = storage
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
