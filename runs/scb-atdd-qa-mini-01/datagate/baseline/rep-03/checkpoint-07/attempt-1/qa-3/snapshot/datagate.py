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

DATASETS = {}
DATASETS_LOCK = threading.Lock()
# source URL -> (current dataset id, all ids ever issued for that source)
SOURCE_INDEX = {}
CACHE_ENABLED = True
MAX_SOURCE_SIZE = None
ORIGIN_ALLOWLIST = None
REQUIRE_TLS = False
STORAGE_DIR = None

_TRUE_VALUES = ("1", "true", "yes", "on")
_FALSE_VALUES = ("0", "false", "no", "off")


def parse_bool_env(name, value, default):
    if value is None:
        return default
    v = value.lower()
    if v in _TRUE_VALUES:
        return True
    if v in _FALSE_VALUES:
        return False
    raise ValueError("Invalid value for %s: %r (expected one of %s)"
                     % (name, value, ", ".join(_TRUE_VALUES + _FALSE_VALUES)))


class ConfigError(Exception):
    pass


_HOST_LABEL_RE = re.compile(r"^[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?$", re.I)


def _parse_int_size(name, value):
    v = value.strip()
    if v == "":
        return None
    if not re.match(r"^[0-9]+$", v):
        raise ConfigError("Invalid value for %s: %r (expected a non-negative integer)"
                          % (name, value))
    return int(v)


def _parse_allowlist(name, value):
    items = []
    for raw in value.split(","):
        item = raw.strip().lower()
        if item == "":
            continue
        if item.startswith("*."):
            item = item[2:]
        item = item.strip(".")
        labels = item.split(".")
        if not item or not all(_HOST_LABEL_RE.match(l) for l in labels):
            raise ConfigError("Invalid entry in %s: %r" % (name, raw.strip()))
        items.append(item)
    return items or None


def _parse_bool(name, value):
    v = value.strip().lower()
    if v in _TRUE_VALUES:
        return True
    if v in _FALSE_VALUES:
        return False
    raise ConfigError("Invalid value for %s: %r (expected one of %s)"
                      % (name, value, ", ".join(_TRUE_VALUES + _FALSE_VALUES)))


def _parse_path(name, value):
    v = value.strip()
    if v == "":
        raise ConfigError("Invalid value for %s: empty path" % name)
    return os.path.abspath(os.path.expanduser(v))


CONFIG_PARSERS = {
    "MAX_SOURCE_SIZE": _parse_int_size,
    "ORIGIN_ALLOWLIST": _parse_allowlist,
    "REQUIRE_TLS": _parse_bool,
    "STORAGE_DIR": _parse_path,
    "CACHE_ENABLED": _parse_bool,
}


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
        key, sep, value = stripped.partition("=")
        key = key.strip()
        if not sep or not key:
            raise ConfigError("Invalid config line %d in %s: %r" % (lineno, path, line))
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.upper()] = value
    return values


def load_config(environ=None):
    environ = os.environ if environ is None else environ
    config = {
        "MAX_SOURCE_SIZE": None,
        "ORIGIN_ALLOWLIST": None,
        "REQUIRE_TLS": False,
        "STORAGE_DIR": None,
        "CACHE_ENABLED": True,
    }
    sources = []
    cfg_path = environ.get("DATAGATE_CONFIG")
    if cfg_path is not None and cfg_path.strip() != "":
        file_values = read_config_file(cfg_path.strip())
        sources.append({k: v for k, v in file_values.items() if k in CONFIG_PARSERS})
    sources.append({k: environ[k] for k in CONFIG_PARSERS if k in environ})
    for src in sources:
        for key, value in src.items():
            config[key] = CONFIG_PARSERS[key](key, value)
    return config


def host_allowed(hostname, allowlist):
    host = (hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    for suffix in allowlist:
        if host == suffix or host.endswith("." + suffix):
            return True
    return False


# --------------------------------------------------------------------------
# Persistent storage
# --------------------------------------------------------------------------

def _atomic_write_json(path, obj):
    tmp = "%s.tmp.%d.%d" % (path, os.getpid(), threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _datasets_dir():
    return os.path.join(STORAGE_DIR, "datasets")


def persist_datasets(ids):
    """Write the given dataset ids (and the source index) to disk.

    Must be called with DATASETS_LOCK held."""
    if not STORAGE_DIR:
        return
    try:
        for ds_id in ids:
            ds = DATASETS.get(ds_id)
            if ds is None:
                continue
            _atomic_write_json(os.path.join(_datasets_dir(), ds_id + ".json"), ds)
        index = {src: {"current": cur, "ids": sorted(all_ids)}
                 for src, (cur, all_ids) in SOURCE_INDEX.items()}
        _atomic_write_json(os.path.join(STORAGE_DIR, "index.json"), index)
    except (OSError, TypeError, ValueError) as e:  # pragma: no cover
        sys.stderr.write("datagate: failed to persist datasets: %s\n" % e)


def init_storage(path):
    os.makedirs(os.path.join(path, "datasets"), exist_ok=True)
    ddir = os.path.join(path, "datasets")
    for name in os.listdir(ddir):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(ddir, name), "r", encoding="utf-8") as f:
                ds = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(ds, dict) and "columns" in ds and "rows" in ds:
            DATASETS[name[:-5]] = ds
    index_path = os.path.join(path, "index.json")
    if os.path.exists(index_path):
        try:
            with open(index_path, "r", encoding="utf-8") as f:
                index = json.load(f)
            for src, entry in index.items():
                SOURCE_INDEX[src] = (entry["current"], set(entry["ids"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def dataset_id_for(source, data=b""):
    # The dataset id is derived from the source URL and the fetched bytes:
    # a refresh that sees changed content yields a new endpoint (earlier
    # endpoints of the same source are updated as well).
    return hashlib.sha256(source.encode("utf-8") + b"\0" + data).hexdigest()[:16]


def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(400, "Invalid URL")
    try:
        host = parsed.hostname
        parsed.port  # raises ValueError on bad port
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "Invalid URL")


def validate_charset(charset):
    if not charset or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]*$", charset):
        raise ApiError(400, "Unsupported or malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "Unsupported or malformed charset")
    # Reject non-text codecs (e.g. base64, rot13, zlib).
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported or malformed charset")
    return info.name


def fetch(source):
    req = urllib.request.Request(
        source, headers={"User-Agent": "datagate/1.0", "Accept": "*/*"}
    )
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(size_limit() + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "Source unreachable: %s" % (getattr(e, "reason", e),))
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, "Source unreachable: %s" % e)
    check_size(data)
    return data, ctype


def size_limit():
    return MAX_SOURCE_SIZE if MAX_SOURCE_SIZE is not None else MAX_BYTES


def check_size(data):
    limit = size_limit()
    if len(data) > limit:
        raise ApiError(400, "Source file too large: %d bytes exceeds the maximum of %d bytes"
                       % (len(data), limit))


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
    # BOM-less UTF-16 heuristic: many NUL bytes at alternating positions.
    if len(data) >= 4 and b"\x00" in data:
        even_nul = data[0::2].count(0)
        odd_nul = data[1::2].count(0)
        half = len(data) / 2
        for enc, cnt in (("utf-16-le", odd_nul), ("utf-16-be", even_nul)):
            if cnt > half * 0.4:
                try:
                    return data.decode(enc)
                except UnicodeDecodeError:
                    pass
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        import charset_normalizer  # optional

        best = charset_normalizer.from_bytes(data).best()
        if best is not None:
            return str(best)
    except Exception:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def decode(data, charset):
    if charset:
        enc = validate_charset(charset)
        try:
            text = data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, "Content could not be decoded with charset %s" % charset)
        if text.startswith("\ufeff"):
            text = text[1:]
        return text
    text = detect_and_decode(data)
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def looks_non_tabular(text):
    stripped = text.lstrip()
    if not stripped:
        return True
    if "\x00" in text:
        return True
    low = stripped[:200].lower()
    if low.startswith("<!doctype") or low.startswith("<html") or low.startswith("<?xml"):
        return True
    if re.match(r"^<[a-z!?]", low) and re.search(r"</?[a-z]+[^>]*>", low):
        return True
    if stripped[0] in "{[":
        try:
            json.loads(stripped)
            return True
        except ValueError:
            pass
    # Excess of control characters -> binary.
    ctrl = sum(1 for c in text[:4096] if ord(c) < 32 and c not in "\r\n\t")
    if ctrl > 0:
        return True
    return False


def parse_with(text, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim, quotechar='"')
    rows = []
    try:
        for row in reader:
            if not row or all(cell.strip() == "" for cell in row):
                continue
            rows.append(row)
    except csv.Error:
        return None
    return rows


def infer_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:50]
    best = None
    best_score = None
    for d in CANDIDATE_DELIMITERS:
        sample = "\n".join(lines)
        rows = parse_with(sample, d)
        if not rows:
            continue
        counts = [len(r) for r in rows]
        header = counts[0]
        if header < 2:
            continue
        consistent = sum(1 for c in counts if c == header)
        score = (consistent / len(counts), header, -CANDIDATE_DELIMITERS.index(d))
        if best_score is None or score > best_score:
            best, best_score = d, score
    return best


INT_RE = re.compile(r"^[+-]?\d+$")
DEC_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")


def convert_value(value):
    s = value.strip()
    if not s:
        return value
    if INT_RE.match(s):
        try:
            return int(s)
        except ValueError:
            return value
    if DEC_RE.match(s):
        try:
            f = float(s)
        except ValueError:
            return value
        if f != f or f in (float("inf"), float("-inf")):
            return value
        return f
    return value


def parse_csv(text):
    if looks_non_tabular(text):
        raise ApiError(400, "Content is not tabular")
    delim = infer_delimiter(text)
    if delim is None:
        # No multi-column delimiter found: treat as a single-column CSV.
        delim = ","
    rows = parse_with(text, delim)
    if not rows or len(rows) < 2:
        raise ApiError(400, "CSV must contain a header row and at least one data row")
    columns = list(rows[0])
    ncols = len(columns)
    data_rows = []
    raw_rows = []
    for row in rows[1:]:
        if len(row) < ncols:
            row = row + [""] * (ncols - len(row))
        elif len(row) > ncols:
            row = row[:ncols]
        raw_rows.append(list(row))
        data_rows.append([convert_value(v) for v in row])
    return columns, data_rows, raw_rows


# --------------------------------------------------------------------------
# Multi-format ingestion
# --------------------------------------------------------------------------

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def detect_format(data):
    if data.startswith(OLE2_MAGIC):
        return "xls"
    if data.startswith(b"PK\x03\x04") or data.startswith(b"PK\x05\x06"):
        try:
            import zipfile

            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = zf.namelist()
        except Exception:
            raise ApiError(400, "Unrecognized or corrupt file format")
        if any(n.startswith("xl/") for n in names):
            return "xlsx"
        raise ApiError(400, "Unrecognized file format")
    return "csv"


def _cell_value(v):
    """Return (stored, raw-string) for a spreadsheet cell value."""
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
    return s, s


def _table_from_cells(cell_rows):
    rows = []
    for r in cell_rows:
        r = list(r)
        if all(v is None or (isinstance(v, str) and v.strip() == "") for v in r):
            continue
        rows.append(r)
    if len(rows) < 2:
        raise ApiError(400, "First worksheet must contain a header row and at least one data row")
    header = rows[0]
    ncols = len(header)
    while ncols > 0 and (header[ncols - 1] is None or str(header[ncols - 1]).strip() == ""):
        ncols -= 1
    # Data may extend past the header; keep the widest extent of content.
    width = ncols
    for r in rows[1:]:
        n = len(r)
        while n > 0 and (r[n - 1] is None or (isinstance(r[n - 1], str) and r[n - 1] == "")):
            n -= 1
        width = max(width, n)
    if width == 0:
        raise ApiError(400, "First worksheet is not tabular")
    columns = []
    for i in range(width):
        v = header[i] if i < len(header) else None
        columns.append(_cell_value(v)[1])
    data_rows, raw_rows = [], []
    for r in rows[1:]:
        r = (r + [None] * width)[:width]
        pairs = [_cell_value(v) for v in r]
        data_rows.append([p[0] for p in pairs])
        raw_rows.append([p[1] for p in pairs])
    return columns, data_rows, raw_rows


def parse_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xlsx support unavailable")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            if not wb.worksheets:
                raise ApiError(400, "Workbook has no worksheets")
            ws = wb.worksheets[0]
            cells = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(400, "Could not read xlsx file: %s" % e)
    return _table_from_cells(cells)


def parse_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xls support unavailable")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
        if book.nsheets < 1:
            raise ApiError(400, "Workbook has no worksheets")
        sh = book.sheet_by_index(0)
        cells = []
        for ri in range(sh.nrows):
            row = []
            for ci in range(sh.ncols):
                c = sh.cell(ri, ci)
                if c.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    row.append(None)
                elif c.ctype == xlrd.XL_CELL_BOOLEAN:
                    row.append(bool(c.value))
                elif c.ctype == xlrd.XL_CELL_ERROR:
                    row.append(xlrd.error_text_from_code.get(c.value, "#ERR"))
                elif c.ctype == xlrd.XL_CELL_DATE:
                    try:
                        row.append(xlrd.xldate.xldate_as_datetime(c.value, book.datemode))
                    except Exception:
                        row.append(c.value)
                else:
                    row.append(c.value)
            cells.append(row)
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(400, "Could not read xls file: %s" % e)
    return _table_from_cells(cells)


def compute_enrichment(fmt, columns, rows, raw_rows):
    """Return the metadata fields stored for an enriched dataset."""
    summary = {
        "filetype": "excel" if fmt in ("xlsx", "xls") else "csv",
        "row_count": len(rows),
        "column_count": len(columns),
    }
    meta = {"dataset_summary": summary}
    if fmt in ("xlsx", "xls"):
        return meta
    details = {}
    for ci, name in enumerate(columns):
        if name in details:
            continue
        missing = 0
        distinct = set()
        has_int = has_float = has_text = False
        for r, raw in zip(rows, raw_rows):
            rawv = raw[ci] if ci < len(raw) else ""
            if rawv is None or str(rawv).strip() == "":
                missing += 1
                continue
            distinct.add(str(rawv).strip())
            v = r[ci] if ci < len(r) else rawv
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                has_text = True
            elif isinstance(v, int):
                has_int = True
            else:
                has_float = True
        if has_text or not (has_int or has_float):
            typ = "text"
        elif has_float:
            typ = "float"
        else:
            typ = "integer"
        details[name] = {"type": typ, "distinct_count": len(distinct),
                         "missing_count": missing}
    meta["column_details"] = details
    return meta


def ingest(data, charset=None, with_format=False):
    if with_format:
        fmt = detect_format(data)
        return ingest(data, charset), fmt
    fmt = detect_format(data)
    if fmt in ("xlsx", "xls"):
        charset = None  # charset applies only to text CSV sources
    elif charset is not None:
        if isinstance(charset, bytes):
            try:
                charset = charset.decode("utf-8")
            except UnicodeDecodeError:
                raise ApiError(400, "Unsupported or malformed charset")
        charset = charset.strip()
        validate_charset(charset)
    if fmt == "xlsx":
        return parse_xlsx(data)
    if fmt == "xls":
        return parse_xls(data)
    return parse_csv(decode(data, charset))


def parse_multipart(ctype, body):
    """Parse a multipart/form-data body into {field_name: bytes}."""
    import email.parser
    import email.policy
    import email.utils

    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ctype, re.I)
    if not m:
        raise ApiError(400, "Malformed multipart request: missing boundary")
    boundary = (m.group(1) or m.group(2)).encode("latin-1", "replace")
    if b"--" + boundary not in body:
        raise ApiError(400, "Malformed multipart request")
    try:
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + ctype.encode("latin-1", "replace") + b"\r\n\r\n" + body)
    except Exception:
        raise ApiError(400, "Malformed multipart request")
    if not msg.is_multipart():
        raise ApiError(400, "Malformed multipart request")
    for d in msg.defects:
        name = type(d).__name__
        if name in ("StartBoundaryNotFoundDefect", "CloseBoundaryNotFoundDefect",
                    "NoBoundaryInMultipartDefect"):
            raise ApiError(400, "Malformed multipart request")
    parts = msg.get_payload()
    if not isinstance(parts, list):
        raise ApiError(400, "Malformed multipart request")
    fields = {}
    for part in parts:
        name = part.get_param("name", header="content-disposition")
        if name is None:
            continue
        if isinstance(name, tuple):
            name = email.utils.collapse_rfc2231_value(name)
        payload = part.get_payload(decode=True)
        if payload is None:
            payload = b""
        fields.setdefault(name, payload)
    return fields


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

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

    def _origin_ok(self):
        """Enforce ORIGIN_ALLOWLIST; send a 403 and return False on rejection."""
        if not ORIGIN_ALLOWLIST:
            return True
        referer = self.headers.get("Referer")
        if referer is None or referer.strip() == "":
            message = "Missing Referer header"
        else:
            try:
                host = urllib.parse.urlsplit(referer.strip()).hostname
            except ValueError:
                host = None
            if host and host_allowed(host, ORIGIN_ALLOWLIST):
                return True
            message = "Referer origin not allowed"
        if self.command == "POST":
            self._drain()
        self.close_connection = True
        self._error(403, message)
        return False

    def _endpoint(self, ds_id):
        path = "/datasets/%s" % ds_id
        if not REQUIRE_TLS:
            return path
        host = (self.headers.get("Host") or "").strip()
        if not host:
            addr = self.server.server_address
            host = "%s:%d" % (addr[0], addr[1])
        return "https://%s%s" % (host, path)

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
            self._route()
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self._error(500, "Internal server error: %s" % e)

    def do_HEAD(self):
        self.do_GET()

    def _not_allowed(self):
        if not self._origin_ok():
            return
        self._error(405, "Method not allowed")

    do_PUT = do_DELETE = do_PATCH = _not_allowed

    def do_POST(self):
        if not self._origin_ok():
            return
        try:
            path = urllib.parse.urlsplit(self.path).path
            if len(path) > 1 and path.endswith("/"):
                path = path.rstrip("/")
            if path == "/upload":
                self._upload(urllib.parse.parse_qs(
                    urllib.parse.urlsplit(self.path).query, keep_blank_values=True))
            else:
                self._drain()
                raise ApiError(405, "Method not allowed")
        except ApiError as e:
            self.close_connection = True
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self.close_connection = True
            self._error(500, "Internal server error: %s" % e)

    def _drain(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n > 0:
            self.rfile.read(min(n, max(MAX_BYTES, size_limit()) * 2 + 65536))

    def _upload(self, qparams):
        ctype = self.headers.get("Content-Type", "") or ""
        if not ctype.lower().strip().startswith("multipart/"):
            self._drain()
            raise ApiError(415, "Upload must be multipart/form-data")
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            raise ApiError(400, "Missing or invalid Content-Length")
        if length < 0:
            raise ApiError(400, "Missing or invalid Content-Length")
        if length > max(MAX_BYTES, size_limit()) * 2 + 65536:
            raise ApiError(400, "Upload too large")
        body = self.rfile.read(length)
        fields = parse_multipart(ctype, body)
        data = None
        for name in ("file", "attachment"):
            if name in fields:
                data = fields[name]
                break
        if data is None:
            raise ApiError(400, "Missing file field (expected 'file' or 'attachment')")
        check_size(data)
        charset = None
        if "charset" in fields:
            charset = fields["charset"]
        elif qparams.get("charset"):
            charset = qparams["charset"][0].strip()
        columns, rows, raw_rows = ingest(data, charset)
        ds_id = hashlib.sha256(b"upload:" + data).hexdigest()[:16]
        with DATASETS_LOCK:
            DATASETS[ds_id] = {"columns": columns, "rows": rows, "raw": raw_rows,
                               "source": "upload"}
            persist_datasets([ds_id])
        self._send(200, {"ok": True, "endpoint": self._endpoint(ds_id)})

    def _route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")
        if path == "/convert":
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            return self._convert(params)
        m = re.match(r"^/datasets/([^/]+)/export$", path)
        if m:
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            return self._export(urllib.parse.unquote(m.group(1)), params)
        m = re.match(r"^/datasets/([^/]+)$", path)
        if m:
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            return self._dataset(urllib.parse.unquote(m.group(1)), params)
        raise ApiError(404, "Not found")

    def _convert(self, params):
        force_vals = params.get("force")
        if force_vals is not None and len(force_vals) > 1:
            raise ApiError(400, "Parameter force may only be given once")
        force = force_vals is not None
        source = (params.get("source") or [None])[0]
        if source is None or source.strip() == "":
            raise ApiError(400, "Missing required parameter: source")
        source_key = source
        source = source.strip()
        validate_url(source)
        charset = (params.get("charset") or [None])[0]
        if charset is not None:
            charset = charset.strip()
        enrich = params.get("enrich") == ["yes"]
        if CACHE_ENABLED and not force:
            with DATASETS_LOCK:
                entry = SOURCE_INDEX.get(source_key)
                cached = DATASETS.get(entry[0]) if entry else None
            if (cached is not None and cached.get("source") == source_key
                    and (not enrich or cached.get("enriched"))):
                self._send(200, {"ok": True, "endpoint": self._endpoint(entry[0])})
                return
        try:
            data, _ctype = fetch(source)
        except ApiError:
            # A malformed charset still takes precedence when the source
            # cannot be fetched (format is unknown in that case).
            if charset is not None:
                validate_charset(charset)
            raise
        (columns, rows, raw_rows), fmt = ingest(data, charset, with_format=True)
        meta = None
        if enrich:
            try:
                meta = compute_enrichment(fmt, columns, rows, raw_rows)
            except ApiError:
                raise
            except Exception as e:
                raise ApiError(500, "Enrichment failed: %s" % e)
        # The id is derived from the source URL: a refresh updates the same
        # endpoint (and any earlier endpoints of the same source).
        dataset = {"columns": columns, "rows": rows, "raw": raw_rows,
                   "source": source_key}
        if meta is not None:
            dataset["enriched"] = True
            dataset.update(meta)
        with DATASETS_LOCK:
            prev = SOURCE_INDEX.get(source_key)
            prev_ids = set(prev[1]) if prev else set()
            ds_id = dataset_id_for(source, data)
            all_ids = prev_ids | {ds_id}
            written = []
            for old in all_ids:
                existing = DATASETS.get(old)
                if old == ds_id or (existing is not None
                                    and existing.get("source") == source_key):
                    DATASETS[old] = dataset
                    written.append(old)
            SOURCE_INDEX[source_key] = (ds_id, all_ids)
            persist_datasets(written)
        self._send(200, {"ok": True, "endpoint": self._endpoint(ds_id)})

    def _export(self, ds_id, params):
        ds, columns, page, _total, _opts, _start = run_query(ds_id, params)
        raw_rows = ds.get("raw")
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(columns)
        for rid, r in page:
            if raw_rows is not None:
                w.writerow(raw_rows[rid - 2])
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

    def _dataset(self, ds_id, params=None):
        ds, columns, page, total, opts, start = run_query(ds_id, params)
        shape, hide_rowid, hide_total = opts
        if shape == "objects":
            rows = []
            for rid, r in page:
                obj = {}
                if not hide_rowid:
                    obj["rowid"] = rid
                for c, v in zip(columns, r):
                    obj.setdefault(c, v)
                rows.append(obj)
        else:
            rows = [list(r) for _rid, r in page]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        payload = {"ok": True, "columns": columns, "rows": rows}
        if not hide_total:
            payload["total"] = total
        payload["query_ms"] = round(elapsed, 3)
        if ds.get("enriched"):
            for key in ("dataset_summary", "column_details"):
                if key in ds:
                    payload[key] = ds[key]
        self._send(200, payload)


def run_query(ds_id, params=None):
    if True:
        start = time.perf_counter()
        params = params or {}
        for name in CONTROL_PARAMS:
            if len(params.get(name, [])) > 1:
                raise ApiError(400, "Parameter %s may only be given once" % name)

        def get(name):
            vals = params.get(name)
            return vals[0] if vals else None

        size = get("_size")
        if size is None:
            size = ROW_LIMIT
        else:
            if not re.match(r"^[0-9]+$", size) or int(size) <= 0:
                raise ApiError(400, "_size must be a positive integer")
            size = int(size)
        offset = get("_offset")
        if offset is None:
            offset = 0
        else:
            if not re.match(r"^[0-9]+$", offset):
                raise ApiError(400, "_offset must be a non-negative integer")
            offset = int(offset)
        shape = get("_shape")
        if shape is None:
            shape = "lists"
        elif shape not in ("lists", "objects"):
            raise ApiError(400, "_shape must be 'lists' or 'objects'")
        for name in ("_rowid", "_total"):
            v = get(name)
            if v is not None and v != "hide":
                raise ApiError(400, "%s only accepts the value 'hide'" % name)
        hide_rowid = get("_rowid") == "hide"
        hide_total = get("_total") == "hide"

        with DATASETS_LOCK:
            ds = DATASETS.get(ds_id)
        if ds is None:
            raise ApiError(404, "Dataset not found")
        columns = list(ds["columns"])

        sort_col = get("_sort")
        sort_desc = get("_sort_desc")
        for name, v in (("_sort", sort_col), ("_sort_desc", sort_desc)):
            if v is not None and (v == "" or v not in columns):
                raise ApiError(400, "%s: unknown column %r" % (name, v))

        filters = parse_filters(params, columns)

        # rowid is the 1-based row number in the source file; the header is
        # row 1, so the first data row is row 2.
        indexed = list(enumerate(ds["rows"], start=2))
        if filters:
            indexed = apply_filters(indexed, ds.get("raw"), filters, start)
        if sort_desc is not None:
            ci = columns.index(sort_desc)
            indexed.sort(key=lambda t: sort_key(t[1][ci]), reverse=True)
        elif sort_col is not None:
            ci = columns.index(sort_col)
            indexed.sort(key=lambda t: sort_key(t[1][ci]))

        total = len(indexed)
        page = indexed[offset:offset + size]
        return ds, columns, page, total, (shape, hide_rowid, hide_total), start


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")


FILTER_COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0  # seconds


def to_float(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if v is None:
        return None
    try:
        f = float(str(v).strip())
    except (ValueError, OverflowError):
        return None
    if f != f:
        return None
    return f


def parse_filters(params, columns):
    filters = []
    for key, vals in params.items():
        if key.startswith("_") or "__" not in key:
            continue
        col, _sep, comp = key.rpartition("__")
        if len(vals) > 1:
            raise ApiError(400, "Duplicate filter key: %s" % key)
        if comp not in FILTER_COMPARATORS:
            raise ApiError(400, "Invalid comparator %r (expected one of %s)"
                           % (comp, "|".join(FILTER_COMPARATORS)))
        if col not in columns:
            raise ApiError(400, "Unknown filter column %r" % col)
        value = vals[0]
        target = value
        if comp in ("less", "greater"):
            target = to_float(value)
            if target is None:
                raise ApiError(400, "Filter %s requires a numeric value, got %r"
                               % (key, value))
        filters.append((columns.index(col), comp, target))
    return filters


def _match(stored, raw, comp, target):
    if comp == "exact":
        return raw == target
    if comp == "contains":
        return target in raw
    num = to_float(stored)
    if num is None:
        num = to_float(raw)
    if num is None:
        return False
    if comp == "less":
        return num < target
    return num > target


def apply_filters(indexed, raw_rows, filters, start):
    deadline = start + QUERY_TIMEOUT
    out = []
    for n, (rid, row) in enumerate(indexed):
        if n % 1000 == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "Query timed out")
        raw = raw_rows[rid - 2] if raw_rows is not None else None
        ok = True
        for ci, comp, target in filters:
            stored = row[ci]
            rawv = raw[ci] if raw is not None else (
                "" if stored is None else str(stored))
            if not _match(stored, rawv, comp, target):
                ok = False
                break
        if ok:
            out.append((rid, row))
    return out


def sort_key(v):
    """Order: empty values, then numbers, then text."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return (1, v, "")
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return (0, 0, "")
    return (2, 0, str(v))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command")
    start = sub.add_parser("start", help="Start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command != "start":
        parser.print_help()
        return 2
    global CACHE_ENABLED, MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST, REQUIRE_TLS, STORAGE_DIR
    try:
        config = load_config()
        storage = config["STORAGE_DIR"]
        if storage is None:
            import tempfile
            storage = tempfile.mkdtemp(prefix="datagate-")
        try:
            init_storage(storage)
        except OSError as e:
            raise ConfigError("Cannot use STORAGE_DIR %s: %s" % (storage, e))
    except ConfigError as e:
        sys.stderr.write("datagate: %s\n" % e)
        sys.stderr.flush()
        return 2
    CACHE_ENABLED = config["CACHE_ENABLED"]
    MAX_SOURCE_SIZE = config["MAX_SOURCE_SIZE"]
    ORIGIN_ALLOWLIST = config["ORIGIN_ALLOWLIST"]
    REQUIRE_TLS = config["REQUIRE_TLS"]
    STORAGE_DIR = storage
    try:
        server = ThreadingHTTPServer((args.address, args.port), Handler)
    except OSError as e:
        sys.stderr.write("datagate: cannot listen on %s:%d: %s\n"
                         % (args.address, args.port, e))
        return 2
    server.daemon_threads = True
    sys.stderr.write("datagate listening on http://%s:%d\n" % (args.address, args.port))
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
