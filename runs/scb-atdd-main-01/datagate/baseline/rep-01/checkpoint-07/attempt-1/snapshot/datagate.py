#!/usr/bin/env python3
"""datagate: fetch remote CSV files and expose them as JSON datasets."""

import argparse
import codecs
import csv
import datetime
import email
import email.policy
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

try:  # optional, improves encoding detection
    from charset_normalizer import from_bytes as _cn_from_bytes
except Exception:  # pragma: no cover
    _cn_from_bytes = None

ROW_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 200 * 1024 * 1024

DATASETS = {}
LOCK = threading.Lock()

CACHE_ENABLED = True
CACHE = {}  # source URL -> dataset id

MAX_SOURCE_SIZE = None  # bytes, None = unlimited
ORIGIN_ALLOWLIST = None  # list of lowercase domain suffixes, None = disabled
REQUIRE_TLS = False
STORAGE_DIR = None
DEFAULT_STORAGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".datagate-storage")
CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")

TRUE_VALUES = ("1", "true", "yes", "on")
FALSE_VALUES = ("0", "false", "no", "off")


def parse_bool_env(name, value, default):
    if value is None:
        return default
    v = value.strip().lower()
    if v in TRUE_VALUES:
        return True
    if v in FALSE_VALUES:
        return False
    raise ValueError("Invalid value for %s: %r (expected one of %s)"
                     % (name, value, ", ".join(TRUE_VALUES + FALSE_VALUES)))


class ConfigError(Exception):
    pass


def read_config_file(path):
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
            raise ConfigError("Invalid config line %d in %s: %r" % (lineno, path, line))
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key.lower().startswith("export "):
            key = key[7:].strip()
        if not key:
            raise ConfigError("Invalid config line %d in %s: %r" % (lineno, path, line))
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.upper()] = value
    return values


def parse_size(value):
    v = value.strip()
    if v == "":
        return None
    if not re.fullmatch(r"\+?[0-9]+", v):
        raise ConfigError("Invalid value for MAX_SOURCE_SIZE: %r (expected a non-negative integer)" % value)
    return int(v)


def parse_allowlist(value):
    items = []
    for item in value.split(","):
        item = item.strip().lower().lstrip(".").rstrip(".")
        if not item:
            continue
        if "/" in item or ":" in item or any(c.isspace() for c in item):
            raise ConfigError("Invalid ORIGIN_ALLOWLIST entry: %r" % item)
        items.append(item)
    return items or None


def load_config(environ=None):
    environ = os.environ if environ is None else environ
    raw = {}
    path = environ.get("DATAGATE_CONFIG")
    if path is not None and path.strip():
        raw.update({k: v for k, v in read_config_file(path.strip()).items() if k in CONFIG_KEYS})
    for key in CONFIG_KEYS:
        if key in environ:
            raw[key] = environ[key]
    cfg = {
        "MAX_SOURCE_SIZE": None,
        "ORIGIN_ALLOWLIST": None,
        "REQUIRE_TLS": False,
        "STORAGE_DIR": DEFAULT_STORAGE_DIR,
        "CACHE_ENABLED": True,
    }
    try:
        if "MAX_SOURCE_SIZE" in raw:
            cfg["MAX_SOURCE_SIZE"] = parse_size(raw["MAX_SOURCE_SIZE"])
        if "ORIGIN_ALLOWLIST" in raw:
            cfg["ORIGIN_ALLOWLIST"] = parse_allowlist(raw["ORIGIN_ALLOWLIST"])
        if "REQUIRE_TLS" in raw:
            cfg["REQUIRE_TLS"] = parse_bool_env("REQUIRE_TLS", raw["REQUIRE_TLS"], False)
        if "CACHE_ENABLED" in raw:
            cfg["CACHE_ENABLED"] = parse_bool_env("CACHE_ENABLED", raw["CACHE_ENABLED"], True)
    except ValueError as e:
        raise ConfigError(str(e))
    if "STORAGE_DIR" in raw:
        d = raw["STORAGE_DIR"].strip()
        if not d:
            raise ConfigError("Invalid value for STORAGE_DIR: empty path")
        cfg["STORAGE_DIR"] = os.path.abspath(os.path.expanduser(d))
    return cfg


def host_allowed(host, allowlist):
    host = host.lower().rstrip(".")
    for suffix in allowlist:
        if host == suffix or host.endswith("." + suffix):
            return True
    return False


def init_storage(path):
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        raise ConfigError("Cannot create STORAGE_DIR %s: %s" % (path, e))
    if not os.path.isdir(path) or not os.access(path, os.W_OK):
        raise ConfigError("STORAGE_DIR is not a writable directory: %s" % path)
    for name in os.listdir(path):
        if not name.endswith(".json"):
            continue
        did = name[:-5]
        try:
            with open(os.path.join(path, name), "r", encoding="utf-8") as f:
                rec = json.load(f)
            ds = {"columns": rec["columns"], "rows": rec["rows"], "raw": rec.get("raw") or rec["rows"]}
            for k in META_KEYS:
                if isinstance(rec.get(k), dict):
                    ds[k] = rec[k]
        except Exception:
            continue
        DATASETS[did] = ds
        src = rec.get("source")
        if src:
            CACHE[src] = did


META_KEYS = ("dataset_summary", "column_details")


def store_dataset(did, ds, source=None):
    with LOCK:
        DATASETS[did] = ds
        if source is not None and CACHE_ENABLED:
            CACHE[source] = did
    if not STORAGE_DIR:
        return
    rec = dict(ds)
    if source is not None:
        rec["source"] = source
    final = os.path.join(STORAGE_DIR, did + ".json")
    tmp = final + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
        os.replace(tmp, final)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# Fetching / decoding
# --------------------------------------------------------------------------

def validate_url(source):
    try:
        parts = urlsplit(source)
    except Exception:
        raise ApiError(400, "Invalid URL")
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc or not parts.hostname:
        raise ApiError(400, "Invalid URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "Invalid URL")
    try:
        parts.port
    except ValueError:
        raise ApiError(400, "Invalid URL")


def check_size(n, what):
    if MAX_SOURCE_SIZE is not None and n > MAX_SOURCE_SIZE:
        raise ApiError(400, "%s too large: %d bytes exceeds maximum of %d bytes"
                       % (what, n, MAX_SOURCE_SIZE))


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    limit = MAX_BYTES if MAX_SOURCE_SIZE is None else min(MAX_BYTES, MAX_SOURCE_SIZE)
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(limit + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote server returned HTTP %d" % e.code)
    except Exception as e:
        raise ApiError(404, "Source unreachable: %s" % (getattr(e, "reason", None) or e))
    return data, ctype


def resolve_charset(charset):
    if charset is None:
        return None
    name = charset.strip()
    if not name or not re.match(r"^[A-Za-z0-9._:\-]+$", name):
        raise ApiError(400, "Malformed charset")
    try:
        info = codecs.lookup(name)
    except LookupError:
        raise ApiError(400, "Unsupported charset: %s" % name)
    # Only text encodings are acceptable.
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported charset: %s" % name)
    return info.name


# Single-byte Latin-script encodings: ambiguous among each other, so prefer
# the most common one (cp1252, a superset of printable latin-1).
LATIN_FAMILY = {
    "cp1250", "cp1252", "cp1254", "cp1257", "cp1258", "latin-1", "iso8859-1",
    "iso8859-2", "iso8859-3", "iso8859-4", "iso8859-9", "iso8859-10",
    "iso8859-13", "iso8859-14", "iso8859-15", "iso8859-16", "mac-roman",
    "mac-latin2", "mac-turkish", "mac-iceland", "cp437", "cp850", "cp852",
    "cp858", "cp1125", "ascii",
}


def decode(data, charset):
    if charset:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, "Content cannot be decoded with charset %s" % charset)
        return text.lstrip("﻿")
    # BOM detection
    for bom, enc in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF32_LE, "utf-32"),
                     (codecs.BOM_UTF32_BE, "utf-32"), (codecs.BOM_UTF16_LE, "utf-16"),
                     (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(bom):
            try:
                return data.decode(enc).lstrip("﻿")
            except UnicodeDecodeError:
                break
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if _cn_from_bytes is not None:
        try:
            best = _cn_from_bytes(data).best()
            if best is not None and best.encoding:
                enc = codecs.lookup(best.encoding).name
                if enc not in LATIN_FAMILY:
                    return data.decode(enc).lstrip("﻿")
        except Exception:
            pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


# --------------------------------------------------------------------------
# CSV parsing
# --------------------------------------------------------------------------

CANDIDATE_DELIMS = [",", ";", "\t", "|"]


def sniff_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:50]
    sample = "\n".join(lines)
    best, best_score = ",", None
    for d in CANDIDATE_DELIMS:
        try:
            rows = list(csv.reader(io.StringIO(sample), delimiter=d))
        except csv.Error:
            continue
        rows = [r for r in rows if r]
        if not rows:
            continue
        counts = [len(r) for r in rows]
        header = counts[0]
        if header < 2:
            continue
        consistent = sum(1 for c in counts if c == header)
        # score: prefer consistency, then more columns
        score = (consistent / len(counts), header)
        if best_score is None or score > best_score:
            best, best_score = d, score
    return best


def looks_non_tabular(text, ctype):
    ct = ctype.split(";")[0].strip().lower()
    if ct in ("text/html", "application/xhtml+xml", "application/json",
              "application/xml", "text/xml") or ct.startswith("image/") \
            or ct.startswith("audio/") or ct.startswith("video/"):
        return True
    if "\x00" in text:
        return True
    stripped = text.lstrip()
    if stripped.startswith("<"):
        return True
    if stripped[:1] in ("{", "["):
        try:
            json.loads(stripped)
            return True
        except ValueError:
            pass
    # Many control characters => binary
    ctrl = sum(1 for ch in text[:4096] if ord(ch) < 32 and ch not in "\r\n\t")
    if ctrl > 0:
        return True
    return False


INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(\d+\.\d+|\.\d+|\d+\.)([eE][+-]?\d+)?$|^[+-]?\d+[eE][+-]?\d+$")


def convert_value(v):
    s = v.strip()
    if INT_RE.match(s):
        return int(s)
    if DEC_RE.match(s):
        try:
            f = float(s)
        except ValueError:
            return v
        if f != f or f in (float("inf"), float("-inf")):
            return v
        return f
    return v


def parse_csv(data, ctype, charset):
    if not data or not data.strip():
        raise ApiError(400, "Empty content is not tabular")
    text = decode(data, charset)
    if looks_non_tabular(text, ctype):
        raise ApiError(400, "Content is not tabular CSV data")
    delim = sniff_delimiter(text)
    try:
        rows = [r for r in csv.reader(io.StringIO(text, newline=""), delimiter=delim, strict=False)]
    except csv.Error as e:
        raise ApiError(400, "Malformed CSV: %s" % e)
    rows = [r for r in rows if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise ApiError(400, "CSV requires a header row and at least one data row")
    columns = [c.strip() for c in rows[0]]
    ncols = len(columns)
    body = rows[1:]
    if ncols >= 2:
        matching = sum(1 for r in body if len(r) == ncols)
        if matching == 0:
            raise ApiError(400, "Content is not tabular CSV data")
    out = []
    raw = []
    for r in body:
        if len(r) < ncols:
            r = r + [""] * (ncols - len(r))
        elif len(r) > ncols:
            r = r[:ncols]
        out.append([convert_value(v) for v in r])
        raw.append(list(r))
    return columns, out, raw


def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def upload_id(data):
    return hashlib.sha256(b"upload:" + data).hexdigest()[:16]


ZIP_MAGIC = b"PK\x03\x04"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def cell_values(v):
    """Return (typed, raw-string) for a spreadsheet cell value."""
    if v is None:
        return "", ""
    if isinstance(v, bool):
        return v, "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v), str(v)
        if v.is_integer() and abs(v) < 2 ** 53:
            return int(v), str(int(v))
        return v, repr(v)
    if isinstance(v, int):
        return v, str(v)
    if isinstance(v, datetime.datetime):
        if v.time() == datetime.time(0, 0):
            s = v.date().isoformat()
        else:
            s = v.isoformat(sep=" ")
        return s, s
    if isinstance(v, (datetime.date, datetime.time)):
        s = v.isoformat()
        return s, s
    if isinstance(v, datetime.timedelta):
        s = str(v)
        return s, s
    s = str(v)
    return convert_value(s), s


def table_from_grid(grid):
    grid = [list(r) for r in grid]
    grid = [r for r in grid if any(c is not None and str(c).strip() != "" for c in r)]
    if len(grid) < 2:
        raise ApiError(400, "First worksheet requires a header row and at least one data row")
    width = max(len(r) for r in grid)
    # trim trailing completely empty columns
    def empty(c):
        return c is None or str(c).strip() == ""
    while width > 0 and all(len(r) < width or empty(r[width - 1]) for r in grid):
        width -= 1
    if width == 0:
        raise ApiError(400, "First worksheet is not tabular")
    header = grid[0] + [None] * (width - len(grid[0]))
    columns = [cell_values(c)[1].strip() for c in header[:width]]
    rows, raw = [], []
    for r in grid[1:]:
        r = (r + [None] * (width - len(r)))[:width]
        pairs = [cell_values(c) for c in r]
        rows.append([p[0] for p in pairs])
        raw.append([p[1] for p in pairs])
    return columns, rows, raw


def parse_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "XLSX support unavailable")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ApiError(400, "Unrecognized or corrupt spreadsheet format")
    try:
        if not wb.worksheets:
            raise ApiError(400, "Workbook has no worksheets")
        ws = wb.worksheets[0]
        try:
            grid = [list(r) for r in ws.iter_rows(values_only=True)]
        except ApiError:
            raise
        except Exception:
            raise ApiError(400, "Unreadable worksheet")
    finally:
        try:
            wb.close()
        except Exception:
            pass
    return table_from_grid(grid)


def parse_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ApiError(400, "XLS support unavailable")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except Exception:
        raise ApiError(400, "Unrecognized or corrupt spreadsheet format")
    try:
        if book.nsheets < 1:
            raise ApiError(400, "Workbook has no worksheets")
        sh = book.sheet_by_index(0)
        grid = []
        for ri in range(sh.nrows):
            row = []
            for ci in range(sh.ncols):
                cell = sh.cell(ri, ci)
                t, v = cell.ctype, cell.value
                if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    v = None
                elif t == xlrd.XL_CELL_BOOLEAN:
                    v = bool(v)
                elif t == xlrd.XL_CELL_ERROR:
                    v = None
                elif t == xlrd.XL_CELL_DATE:
                    try:
                        v = xlrd.xldate.xldate_as_datetime(v, book.datemode)
                    except Exception:
                        pass
                row.append(v)
            grid.append(row)
    except ApiError:
        raise
    except Exception:
        raise ApiError(400, "Unreadable worksheet")
    finally:
        try:
            book.release_resources()
        except Exception:
            pass
    return table_from_grid(grid)


def detect_filetype(data):
    if data.startswith(ZIP_MAGIC) or data.startswith(OLE_MAGIC):
        return "excel"
    return "csv"


def ingest(data, ctype, charset):
    """Detect the format of ``data`` and parse it into a table."""
    if data.startswith(ZIP_MAGIC):
        return parse_xlsx(data)
    if data.startswith(OLE_MAGIC):
        return parse_xls(data)
    return parse_csv(data, ctype, charset)


def column_type(values):
    """Classify typed, non-missing values of a column."""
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
    if has_int:
        return "integer"
    if has_float:
        return "float"
    return "text"


def compute_enrichment(filetype, columns, rows, raw):
    """Return enrichment metadata for a parsed table."""
    try:
        summary = {"filetype": filetype, "row_count": len(rows), "column_count": len(columns)}
        meta = {"dataset_summary": summary}
        if filetype != "csv":
            return meta
        details = {}
        for ci, name in enumerate(columns):
            if name in details:
                continue
            typed, distinct, missing = [], set(), 0
            for r, rr in zip(rows, raw):
                rv = rr[ci] if ci < len(rr) else ""
                s = "" if rv is None else str(rv).strip()
                if s == "":
                    missing += 1
                    continue
                distinct.add(s)
                typed.append(r[ci] if ci < len(r) else rv)
            details[name] = {"type": column_type(typed), "distinct_count": len(distinct),
                             "missing_count": missing}
        meta["column_details"] = details
        json.dumps(meta)
        return meta
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(500, "Enrichment failed: %s" % e)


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

    def _error(self, status, msg):
        self._send(status, {"ok": False, "error": msg})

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
            self._route()
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self._error(500, "Internal error: %s" % e)

    def do_HEAD(self):
        self.do_GET()

    def _other(self):
        if not self._check_origin():
            return
        self._error(405 if self._known_path() else 404,
                    "Method not allowed" if self._known_path() else "Not found")

    do_PUT = do_DELETE = do_PATCH = _other

    def do_POST(self):
        if not self._check_origin():
            return
        path = urlsplit(self.path).path
        if len(path) > 1:
            path = path.rstrip("/")
        if path != "/upload":
            return self._error(405 if self._known_path() else 404,
                               "Method not allowed" if self._known_path() else "Not found")
        try:
            self._upload(parse_qs(urlsplit(self.path).query, keep_blank_values=True))
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self._error(500, "Internal error: %s" % e)

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            total = 0
            while True:
                line = self.rfile.readline(65537)
                try:
                    n = int(line.split(b";")[0].strip(), 16)
                except ValueError:
                    raise ApiError(400, "Malformed chunked body")
                if n == 0:
                    while self.rfile.readline(65537).strip():
                        pass
                    break
                total += n
                if total > MAX_BYTES:
                    raise ApiError(400, "Upload too large")
                chunks.append(self.rfile.read(n))
                self.rfile.readline(65537)
            return b"".join(chunks)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "Invalid Content-Length")
        if length < 0:
            raise ApiError(400, "Invalid Content-Length")
        if length > MAX_BYTES:
            raise ApiError(400, "Upload too large")
        return self.rfile.read(length) if length else b""

    def _upload(self, qs):
        ctype = self.headers.get("Content-Type") or ""
        mtype = ctype.split(";")[0].strip().lower()
        body = self._read_body()
        if mtype != "multipart/form-data":
            self.close_connection = True
            raise ApiError(415, "Upload requires multipart/form-data")
        charset = qs.get("charset", [None])[0]
        try:
            msg = email.message_from_bytes(
                b"MIME-Version: 1.0\r\nContent-Type: " + ctype.encode("latin-1") + b"\r\n\r\n" + body,
                policy=email.policy.HTTP)
        except Exception:
            raise ApiError(400, "Malformed multipart body")
        if not msg.is_multipart() or not msg.get_boundary() or msg.defects:
            raise ApiError(400, "Malformed multipart body")
        parts = msg.get_payload()
        if not isinstance(parts, list) or not parts:
            raise ApiError(400, "Malformed multipart body")
        fields = {}
        for part in parts:
            if part.get_content_disposition() != "form-data":
                continue
            name = part.get_param("name", header="content-disposition")
            if name is None or name in fields:
                if name is not None:
                    continue
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                payload = b""
            fields[name] = (payload, part.get("Content-Type") or "",
                            part.get_filename())
        if charset is None and "charset" in fields:
            try:
                charset = fields["charset"][0].decode("utf-8")
            except UnicodeDecodeError:
                raise ApiError(400, "Malformed charset")
        field = fields.get("file") or fields.get("attachment")
        if field is None:
            raise ApiError(400, "Missing file field: expected 'file' or 'attachment'")
        data, part_ctype, _ = field
        if charset is not None:
            charset = resolve_charset(charset)
        if len(data) > MAX_BYTES:
            raise ApiError(400, "Upload too large")
        check_size(len(data), "File")
        columns, rows, raw = ingest(data, part_ctype, charset)
        did = upload_id(data)
        store_dataset(did, {"columns": columns, "rows": rows, "raw": raw})
        self._send(200, {"ok": True, "endpoint": self._endpoint(did)})

    def _endpoint(self, did):
        rel = "/datasets/%s" % did
        if not REQUIRE_TLS:
            return rel
        host = (self.headers.get("Host") or "").strip()
        if not host:
            addr = self.server.server_address
            host = "%s:%d" % (addr[0], addr[1])
        return "https://%s%s" % (host, rel)

    def _check_origin(self):
        """Return True if the request may proceed; otherwise send 403."""
        if not ORIGIN_ALLOWLIST:
            return True
        referer = self.headers.get("Referer")
        if referer is None or not referer.strip():
            msg = "Missing Referer header"
        else:
            try:
                host = urlsplit(referer.strip()).hostname
            except Exception:
                host = None
            if host and host_allowed(host, ORIGIN_ALLOWLIST):
                return True
            msg = "Referer not allowed" if host else "Invalid Referer header"
        if self.command == "POST" or self.headers.get("Content-Length") or \
                self.headers.get("Transfer-Encoding"):
            self.close_connection = True
        self._error(403, msg)
        return False

    def _known_path(self):
        path = urlsplit(self.path).path.rstrip("/") or "/"
        return path in ("/convert", "/upload") or path.startswith("/datasets/")

    def _route(self):
        parts = urlsplit(self.path)
        path = parts.path
        if len(path) > 1:
            path = path.rstrip("/")
        if path == "/upload":
            raise ApiError(405, "Method not allowed")
        if path == "/convert":
            return self._convert(parse_qs(parts.query, keep_blank_values=True))
        m = re.match(r"^/datasets/([^/]+)$", path)
        if m:
            return self._dataset(m.group(1), parse_qs(parts.query, keep_blank_values=True))
        m = re.match(r"^/datasets/([^/]+)/export$", path)
        if m:
            return self._export(m.group(1), parse_qs(parts.query, keep_blank_values=True))
        raise ApiError(404, "Not found")

    def _convert(self, qs):
        source = qs.get("source", [None])[0]
        if source is None or not source.strip():
            raise ApiError(400, "Missing required parameter: source")
        validate_url(source)
        force_values = qs.get("force", [])
        if len(force_values) > 1:
            raise ApiError(400, "Parameter force may only be specified once")
        force = len(force_values) == 1
        enrich = qs.get("enrich", []) == ["yes"]
        charset = qs.get("charset", [None])[0]
        if charset is not None:
            charset = resolve_charset(charset)
        if CACHE_ENABLED and not force:
            with LOCK:
                cached = CACHE.get(source)
                if cached is not None and cached not in DATASETS:
                    cached = None
                if cached is not None and enrich and \
                        "dataset_summary" not in DATASETS[cached]:
                    cached = None
            if cached is not None:
                self._send(200, {"ok": True, "endpoint": self._endpoint(cached)})
                return
        data, ctype = fetch(source)
        if len(data) > MAX_BYTES:
            raise ApiError(400, "Source too large")
        check_size(len(data), "Source")
        columns, rows, raw = ingest(data, ctype, charset)
        ds = {"columns": columns, "rows": rows, "raw": raw}
        did = dataset_id(source)
        if not enrich:
            with LOCK:
                prev = DATASETS.get(did)
            enrich = prev is not None and "dataset_summary" in prev
        if enrich:
            ds.update(compute_enrichment(detect_filetype(data), columns, rows, raw))
        did = dataset_id(source)
        store_dataset(did, ds, source)
        self._send(200, {"ok": True, "endpoint": self._endpoint(did)})

    def _export(self, did, qs):
        columns, page, ds, _, _ = self._query(did, qs, render=False)
        raw_rows = ds.get("raw") or ds["rows"]
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(columns)
        for rid, _r in page:
            w.writerow(["" if v is None else v for v in raw_rows[rid - 1]])
        body = buf.getvalue().encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv")
        self.send_header("Content-Disposition", 'attachment; filename="%s.csv"' % did)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _dataset(self, did, qs):
        start = time.perf_counter()
        columns, page, ds, total, one = self._query(did, qs)
        shape = one("_shape") or "lists"
        hide_rowid = one("_rowid") == "hide"
        if shape == "objects":
            rows = []
            for rid, r in page:
                obj = {} if hide_rowid else {"rowid": rid}
                for c, v in zip(columns, r):
                    obj[c] = v
                rows.append(obj)
        else:
            rows = [list(r) for _, r in page]
        payload = {"ok": True, "columns": columns, "rows": rows}
        if one("_total") != "hide":
            payload["total"] = total
        for k in META_KEYS:
            if k in ds:
                payload[k] = ds[k]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        payload["query_ms"] = round(elapsed, 3)
        self._send(200, payload)

    def _query(self, did, qs, render=True):
        start = time.perf_counter()
        for name in CONTROL_PARAMS:
            if not render and name in ("_shape", "_rowid", "_total"):
                continue
            if len(qs.get(name, [])) > 1:
                raise ApiError(400, "Parameter %s may only be specified once" % name)

        def one(n):
            return qs[n][0] if n in qs else None

        size = parse_int(one("_size"), "_size", 1, DEFAULT_SIZE)
        offset = parse_int(one("_offset"), "_offset", 0, 0)
        if render:
            shape = one("_shape")
            if shape is None:
                shape = "lists"
            if shape not in ("lists", "objects"):
                raise ApiError(400, "Invalid _shape: must be 'lists' or 'objects'")
            for n in ("_rowid", "_total"):
                v = one(n)
                if v is not None and v != "hide":
                    raise ApiError(400, "Invalid %s: only 'hide' is allowed" % n)
        sort_asc, sort_desc = one("_sort"), one("_sort_desc")
        for n, v in (("_sort", sort_asc), ("_sort_desc", sort_desc)):
            if v is not None and v == "":
                raise ApiError(400, "Parameter %s requires a column name" % n)
        filters = parse_filters(qs)
        with LOCK:
            ds = DATASETS.get(did)
        if ds is None:
            raise ApiError(404, "Unknown dataset: %s" % did)
        columns = list(ds["columns"])
        for n, v in (("_sort", sort_asc), ("_sort_desc", sort_desc)):
            if v is not None and v not in columns:
                raise ApiError(400, "Unknown column for %s: %s" % (n, v))
        for col, _, _, _ in filters:
            if col not in columns:
                raise ApiError(400, "Unknown filter column: %s" % col)
        deadline = start + QUERY_TIMEOUT
        indexed = list(enumerate(ds["rows"], 1))
        if filters:
            raw_rows = ds.get("raw") or ds["rows"]
            compiled = [(columns.index(c), op, val, num) for c, op, val, num in filters]
            kept = []
            for n, (rid, r) in enumerate(indexed):
                if n % 1024 == 0 and time.perf_counter() > deadline:
                    raise ApiError(400, "Query timed out")
                raw_r = raw_rows[rid - 1]
                if all(match_filter(raw_r[ci], op, val, num) for ci, op, val, num in compiled):
                    kept.append((rid, r))
            indexed = kept
        if sort_desc is not None:
            ci = columns.index(sort_desc)
            indexed.sort(key=lambda t: sort_key(t[1][ci]), reverse=True)
        elif sort_asc is not None:
            ci = columns.index(sort_asc)
            indexed.sort(key=lambda t: sort_key(t[1][ci]))
        if time.perf_counter() > deadline:
            raise ApiError(400, "Query timed out")
        total = len(indexed)
        page = indexed[offset:offset + size]
        return columns, page, ds, total, one


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
DEFAULT_SIZE = 100


def parse_int(value, name, minimum, default):
    if value is None:
        return default
    if not re.fullmatch(r"[0-9]+", value) or int(value) < minimum:
        kind = "a positive" if minimum > 0 else "a non-negative"
        raise ApiError(400, "Parameter %s must be %s integer" % (name, kind))
    return int(value)


QUERY_TIMEOUT = 10.0
COMPARATORS = ("exact", "contains", "less", "greater")


def parse_filters(qs):
    filters = []
    for key, values in qs.items():
        if key.startswith("_") or "__" not in key:
            continue
        col, op = key.rsplit("__", 1)
        if op not in COMPARATORS:
            raise ApiError(400, "Invalid comparator '%s' in filter %s: must be one of %s"
                           % (op, key, ", ".join(COMPARATORS)))
        if len(values) > 1:
            raise ApiError(400, "Duplicate filter key: %s" % key)
        val = values[0]
        num = None
        if op in ("less", "greater"):
            num = to_float(val)
            if num is None:
                raise ApiError(400, "Filter %s requires a numeric value, got '%s'" % (key, val))
        filters.append((col, op, val, num))
    return filters


def to_float(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:
        return None
    return f


def match_filter(stored, op, val, num):
    s = stored if isinstance(stored, str) else str(stored)
    if op == "exact":
        return s == val
    if op == "contains":
        return val in s
    f = to_float(s)
    if f is None:
        return False
    return f < num if op == "less" else f > num


def sort_key(v):
    # Numbers sort before text; within each group natural ordering applies.
    if isinstance(v, (int, float)):
        return (0, v, "")
    return (1, 0, v)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="cmd")
    sp = sub.add_parser("start")
    sp.add_argument("--port", type=int, default=8001)
    sp.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.cmd != "start":
        parser.print_help()
        return 2
    global CACHE_ENABLED, MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST, REQUIRE_TLS, STORAGE_DIR
    try:
        cfg = load_config()
        CACHE_ENABLED = cfg["CACHE_ENABLED"]
        MAX_SOURCE_SIZE = cfg["MAX_SOURCE_SIZE"]
        ORIGIN_ALLOWLIST = cfg["ORIGIN_ALLOWLIST"]
        REQUIRE_TLS = cfg["REQUIRE_TLS"]
        STORAGE_DIR = cfg["STORAGE_DIR"]
        init_storage(STORAGE_DIR)
    except ConfigError as e:
        print("datagate: %s" % e, file=sys.stderr, flush=True)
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
