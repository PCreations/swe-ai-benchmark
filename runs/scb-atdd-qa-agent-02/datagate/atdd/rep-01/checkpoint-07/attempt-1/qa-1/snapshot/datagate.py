"""datagate: fetch remote CSV files and expose them as JSON datasets."""

import argparse
import codecs
import csv
import email.message
import email.parser
import email.policy
import hashlib
import io
import json
import os
import posixpath
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROW_LIMIT = 100
FETCH_TIMEOUT = 20
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------- decoding

_BOMS = [
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
]


def validate_charset(charset):
    if not charset or not re.match(r"^[A-Za-z0-9._:-]+$", charset):
        raise ApiError(400, "Malformed charset: %r" % charset)
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "Unsupported charset: %s" % charset)
    # Only text encodings are acceptable.
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported charset: %s" % charset)
    return info.name


def decode_bytes(data, charset=None):
    if charset is not None:
        name = validate_charset(charset)
        try:
            text = data.decode(name)
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "Content could not be decoded as %s" % charset)
        return text.lstrip("\ufeff")
    for bom, enc in _BOMS:
        if data.startswith(bom):
            try:
                return data[len(bom):].decode(enc)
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


# --------------------------------------------------------------- parsing

def _non_empty_rows(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    try:
        for row in reader:
            if not row or all(cell.strip() == "" for cell in row):
                continue
            rows.append(row)
    except csv.Error:
        return None
    return rows


def detect_delimiter(text):
    sample = "\n".join(text.splitlines()[:50])
    best = None
    best_score = None
    for index, delim in enumerate(CANDIDATE_DELIMITERS):
        rows = _non_empty_rows(sample, delim)
        if not rows:
            continue
        width = len(rows[0])
        if width < 2:
            continue
        consistent = sum(1 for r in rows if len(r) == width)
        score = (consistent / len(rows), width, -index)
        if best_score is None or score > best_score:
            best, best_score = delim, score
    return best


def convert_value(cell):
    s = cell.strip()
    if _INT_RE.match(s):
        digits = s.lstrip("+-")
        if len(digits) > 1 and digits.startswith("0"):
            return cell
        return int(s)
    if _DEC_RE.match(s):
        try:
            value = float(s)
        except ValueError:
            return cell
        if value != value or value in (float("inf"), float("-inf")):
            return cell
        return value
    return cell


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "Content is not tabular (binary data)")
    stripped = text.strip()
    if not stripped:
        raise ApiError(400, "Content is empty")
    delimiter = detect_delimiter(text)
    if delimiter is None:
        if stripped[:1] in ("<", "{", "["):
            raise ApiError(400, "Content is not tabular")
        delimiter = ","
    rows = _non_empty_rows(text, delimiter)
    if rows is None:
        raise ApiError(400, "Content is not valid CSV")
    if len(rows) < 2:
        raise ApiError(400, "CSV requires a header row and at least one data row")
    # Header cells are stored exactly as in the source (no trimming),
    # consistent with how data cells are preserved.
    header = list(rows[0])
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


# --------------------------------------------------------------- spreadsheets

XLSX_MAGIC = b"PK\x03\x04"
XLS_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")


def _normalize_number(value):
    """Return (typed, raw) for a numeric spreadsheet value."""
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE",) * 2
    value = float(value)
    if value != value or value in (float("inf"), float("-inf")):
        return (str(value),) * 2
    if value.is_integer() and abs(value) < 2 ** 53:
        number = int(value)
        return number, str(number)
    return value, repr(value)


def _table_from_cells(grid):
    """grid: list of rows; each cell is None, str, bool, int or float."""
    rows = []
    for row in grid:
        cells = []
        for value in row:
            if value is None:
                cells.append(("", ""))
            elif isinstance(value, str):
                cells.append((value, value))
            else:
                cells.append(_normalize_number(value))
        if not cells or all(raw.strip() == "" for _, raw in cells):
            continue
        rows.append(cells)
    if len(rows) < 2:
        raise ApiError(400, "First worksheet requires a header row and at least one data row")
    header = [raw for _, raw in rows[0]]
    while header and header[-1].strip() == "":
        header.pop()
    if not header:
        raise ApiError(400, "First worksheet has no header row")
    width = len(header)
    data, raw_rows = [], []
    for cells in rows[1:]:
        cells = (cells + [("", "")] * width)[:width]
        data.append([typed for typed, _ in cells])
        raw_rows.append([raw for _, raw in cells])
    return header, data, raw_rows


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _col_index(ref):
    letters = ""
    for ch in ref:
        if ch.isalpha():
            letters += ch.upper()
        else:
            break
    if not letters:
        return None
    index = 0
    for ch in letters:
        index = index * 26 + (ord(ch) - 64)
    return index - 1


def _text_of(elem):
    """Concatenate <t> text of a shared/inline string, skipping phonetics."""
    parts = []
    for child in elem:
        name = _local(child.tag)
        if name == "t":
            parts.append(child.text or "")
        elif name == "r":
            for sub in child:
                if _local(sub.tag) == "t":
                    parts.append(sub.text or "")
    return "".join(parts)


def _first_sheet_path(zf):
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        raise ApiError(400, "Unrecognized format: zip archive is not an xlsx workbook")
    wb = ET.fromstring(zf.read("xl/workbook.xml"))
    rid = None
    for elem in wb.iter():
        if _local(elem.tag) == "sheet":
            for key, value in elem.attrib.items():
                if _local(key) == "id":
                    rid = value
            break
    if rid is None:
        raise ApiError(400, "Workbook contains no worksheets")
    target = None
    if "xl/_rels/workbook.xml.rels" in names:
        rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        for rel in rels.iter():
            if _local(rel.tag) == "Relationship" and rel.get("Id") == rid:
                target = rel.get("Target")
                break
    if target is None:
        target = "worksheets/sheet1.xml"
    if target.startswith("/"):
        path = target.lstrip("/")
    else:
        path = posixpath.normpath(posixpath.join("xl", target))
    if path not in names:
        raise ApiError(400, "Worksheet part missing: %s" % path)
    return path


def parse_xlsx(data):
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, OSError):
        raise ApiError(400, "Invalid xlsx file")
    try:
        with zf:
            sheet_path = _first_sheet_path(zf)
            shared = []
            if "xl/sharedStrings.xml" in zf.namelist():
                sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                shared = [_text_of(si) for si in sst if _local(si.tag) == "si"]
            sheet = ET.fromstring(zf.read(sheet_path))
    except ApiError:
        raise
    except (zipfile.BadZipFile, ET.ParseError, KeyError, ValueError, OSError,
            EOFError, RuntimeError) as e:
        raise ApiError(400, "Invalid xlsx file: %s" % e)
    grid = []
    for row in sheet.iter():
        if _local(row.tag) != "row":
            continue
        cells = {}
        next_col = 0
        for cell in row:
            if _local(cell.tag) != "c":
                continue
            col = _col_index(cell.get("r", "")) if cell.get("r") else None
            if col is None:
                col = next_col
            next_col = col + 1
            ctype = cell.get("t", "n")
            v = None
            for child in cell:
                name = _local(child.tag)
                if name == "v":
                    v = child.text or ""
                elif name == "is":
                    v = _text_of(child)
            if v is None:
                value = None
            elif ctype == "s":
                try:
                    value = shared[int(v)]
                except (ValueError, IndexError):
                    raise ApiError(400, "Invalid xlsx shared string reference")
            elif ctype in ("inlineStr", "str", "e"):
                value = v
            elif ctype == "b":
                value = v.strip() in ("1", "true")
            else:
                try:
                    value = float(v)
                except ValueError:
                    value = v
            cells[col] = value
        if cells:
            width = max(cells) + 1
            grid.append([cells.get(i) for i in range(width)])
        else:
            grid.append([])
    return _table_from_cells(grid)


def parse_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover - dependency declared
        raise ApiError(400, "xls support is not available")
    try:
        with open(os.devnull, "w") as devnull:
            book = xlrd.open_workbook(file_contents=data, logfile=devnull,
                                      on_demand=True)
            try:
                if book.nsheets < 1:
                    raise ApiError(400, "Workbook contains no worksheets")
                sheet = book.sheet_by_index(0)
                grid = []
                for r in range(sheet.nrows):
                    row = []
                    for cell in sheet.row(r):
                        t = cell.ctype
                        if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                            row.append(None)
                        elif t in (xlrd.XL_CELL_NUMBER, xlrd.XL_CELL_DATE):
                            row.append(float(cell.value))
                        elif t == xlrd.XL_CELL_BOOLEAN:
                            row.append(bool(cell.value))
                        elif t == xlrd.XL_CELL_ERROR:
                            row.append(xlrd.error_text_from_code.get(cell.value, "#ERR"))
                        else:
                            row.append(str(cell.value))
                    grid.append(row)
            finally:
                book.release_resources()
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(400, "Invalid xls file: %s" % e)
    return _table_from_cells(grid)


def ingest(data, charset=None):
    """Parse CSV, xls or xlsx bytes into (columns, rows, raw)."""
    if data.startswith(XLSX_MAGIC):
        return parse_xlsx(data)
    if data.startswith(XLS_MAGIC):
        return parse_xls(data)
    text = decode_bytes(data, charset)
    try:
        return parse_csv(text)
    except ApiError as e:
        raise ApiError(400, "Unrecognized or invalid format: %s" % e.message)


# --------------------------------------------------------------- fetching

def validate_source(source):
    if source is None:
        raise ApiError(400, "Missing required parameter: source")
    try:
        parsed = urllib.parse.urlparse(source)
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ApiError(400, "Invalid URL: %s" % source)
    if any(ch.isspace() for ch in source):
        raise ApiError(400, "Invalid URL: %s" % source)
    return source


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            if MAX_SOURCE_SIZE is None:
                return resp.read()
            data = resp.read(MAX_SOURCE_SIZE + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "Source unreachable: %s" % e)
    check_size(len(data))
    return data


def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------- store

class Store:
    """Datasets kept in memory and, when a directory is set, on disk."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}
        self._meta = {}
        self._dir = None

    def set_dir(self, path):
        self._dir = path

    def _path(self, ident):
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", ident)
        return os.path.join(self._dir, safe + ".json")

    def put(self, ident, columns, rows, raw, meta=None):
        with self._lock:
            self._data[ident] = (columns, rows, raw)
            self._meta[ident] = meta
        if self._dir is None:
            return
        target = self._path(ident)
        tmp = "%s.%d.%d.tmp" % (target, os.getpid(), threading.get_ident())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"columns": list(columns), "rows": [list(r) for r in rows],
                           "raw": [list(r) for r in raw], "meta": meta},
                          fh, ensure_ascii=False)
            os.replace(tmp, target)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def get(self, ident):
        with self._lock:
            entry = self._data.get(ident)
        if entry is not None or self._dir is None:
            return entry
        if not re.match(r"^[A-Za-z0-9_-]+$", ident):
            return None
        try:
            with open(self._path(ident), "r", encoding="utf-8") as fh:
                stored = json.load(fh)
            entry = (list(stored["columns"]), [list(r) for r in stored["rows"]],
                     [list(r) for r in stored["raw"]])
            meta = stored.get("meta")
            if meta is not None and not isinstance(meta, dict):
                meta = None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        with self._lock:
            if ident not in self._data:
                self._data[ident] = entry
                self._meta[ident] = meta
            return self._data[ident]

    def get_meta(self, ident):
        """Enrichment metadata for a stored dataset (None if not enriched)."""
        if self.get(ident) is None:
            return None
        with self._lock:
            return self._meta.get(ident)


STORE = Store()


# --------------------------------------------------------------- config

_TRUE_VALUES = ("1", "true", "yes", "on")
_FALSE_VALUES = ("0", "false", "no", "off")

CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS",
               "STORAGE_DIR", "CACHE_ENABLED")


class ConfigError(Exception):
    pass


def parse_bool(name, value):
    lowered = value.strip().lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    raise ConfigError("Invalid %s value: %r (expected one of %s)"
                      % (name, value, ", ".join(_TRUE_VALUES + _FALSE_VALUES)))


def parse_bool_env(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    return parse_bool(name, value)


def read_config_file(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("Cannot read config file %s: %s" % (path, e))
    values = {}
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            raise ConfigError("Invalid config line %d in %s: %r"
                              % (lineno, path, line))
        key, _, value = stripped.partition("=")
        key = key.strip()
        if not key:
            raise ConfigError("Invalid config line %d in %s: %r"
                              % (lineno, path, line))
        values[key] = value.strip()
    return values


def default_storage_dir():
    import tempfile
    return os.path.join(tempfile.gettempdir(), "datagate-storage")


def load_config(environ=None):
    environ = os.environ if environ is None else environ
    raw = {}
    cfg_path = environ.get("DATAGATE_CONFIG")
    if cfg_path:
        raw.update(read_config_file(cfg_path))
    for key in CONFIG_KEYS:
        if key in environ:
            raw[key] = environ[key]

    config = {"MAX_SOURCE_SIZE": None, "ORIGIN_ALLOWLIST": None,
              "REQUIRE_TLS": False, "STORAGE_DIR": default_storage_dir(),
              "CACHE_ENABLED": True}
    if "MAX_SOURCE_SIZE" in raw:
        value = raw["MAX_SOURCE_SIZE"].strip()
        if value:
            if not re.match(r"^[0-9]+$", value):
                raise ConfigError("Invalid MAX_SOURCE_SIZE value: %r "
                                  "(expected a non-negative integer)" % value)
            config["MAX_SOURCE_SIZE"] = int(value)
    if "ORIGIN_ALLOWLIST" in raw:
        suffixes = []
        for item in raw["ORIGIN_ALLOWLIST"].split(","):
            item = item.strip().strip(".").lower()
            if item:
                suffixes.append(item)
        config["ORIGIN_ALLOWLIST"] = suffixes or None
    for key in ("REQUIRE_TLS", "CACHE_ENABLED"):
        if key in raw:
            config[key] = parse_bool(key, raw[key])
    if "STORAGE_DIR" in raw:
        value = raw["STORAGE_DIR"].strip()
        if not value:
            raise ConfigError("Invalid STORAGE_DIR: empty path")
        config["STORAGE_DIR"] = os.path.expanduser(value)
    return config


MAX_SOURCE_SIZE = None
ORIGIN_ALLOWLIST = None
REQUIRE_TLS = False
CACHE_ENABLED = True


def origin_allowed(referer):
    """Return None when allowed, otherwise an error message."""
    if not ORIGIN_ALLOWLIST:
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


def check_size(size):
    if MAX_SOURCE_SIZE is not None and size > MAX_SOURCE_SIZE:
        raise ApiError(400, "Source exceeds maximum size of %d bytes"
                       % MAX_SOURCE_SIZE)


class ConvertCache:
    """Maps a dataset id to the downloaded bytes and how they were parsed."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}

    def get(self, ident):
        with self._lock:
            return self._data.get(ident)

    def put(self, ident, data, charset_key):
        with self._lock:
            self._data[ident] = (data, charset_key)


CACHE = ConvertCache()


def _is_spreadsheet(data):
    return data.startswith(XLSX_MAGIC) or data.startswith(XLS_MAGIC)


def _charset_key(data, charset):
    """Normalized charset that affects parsing (None for spreadsheets)."""
    if _is_spreadsheet(data) or charset is None:
        return None
    return validate_charset(charset)


def _column_type(values):
    kinds = set()
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return "text"
        kinds.add("integer" if isinstance(v, int) else "float")
    if kinds == {"integer"}:
        return "integer"
    if kinds == {"float"}:
        return "float"
    if kinds:
        return "number"
    return "text"


def compute_metadata(data, columns, rows, raw):
    """Build enrichment metadata from freshly ingested data."""
    try:
        if _is_spreadsheet(data):
            return {"dataset_summary": {"filetype": "excel",
                                        "row_count": len(rows),
                                        "column_count": len(columns)}}
        details = {}
        for idx, name in enumerate(columns):
            present, missing = [], 0
            for row, raw_row in zip(rows, raw):
                cell = raw_row[idx] if idx < len(raw_row) else ""
                if cell is None or str(cell).strip() == "":
                    missing += 1
                else:
                    present.append(row[idx])
            distinct = set()
            for v in present:
                distinct.add(v if isinstance(v, (int, float)) and not isinstance(v, bool)
                             else str(v))
            details[name] = {"type": _column_type(present),
                             "distinct_count": len(distinct),
                             "missing_count": missing}
        return {"dataset_summary": {"filetype": "csv",
                                    "row_count": len(rows),
                                    "column_count": len(columns)},
                "column_details": details}
    except Exception:
        raise ApiError(500, "Dataset enrichment failed")


def _ingest_and_store(ident, data, charset, enrich):
    columns, rows, raw = ingest(data, charset)
    meta = compute_metadata(data, columns, rows, raw) if enrich else None
    STORE.put(ident, columns, rows, raw, meta)


def handle_convert(pairs, base=""):
    params = dict(pairs)
    source = params.get("source")
    validate_source(source)
    force_count = sum(1 for key, _ in pairs if key == "force")
    if force_count > 1:
        raise ApiError(400, "Parameter force may only be given once")
    if any(key == "force" and value != "" for key, value in pairs):
        raise ApiError(400, "Parameter force is a presence flag and "
                            "does not accept a value")
    force = force_count == 1
    # Only a single, exact enrich=yes enables enrichment; a repeated
    # enrich parameter (in any order) leaves enrichment off.
    enrich_values = [value for key, value in pairs if key == "enrich"]
    enrich = enrich_values == ["yes"]
    # charset only applies to text CSV sources; it is validated while
    # decoding CSV in ingest() and ignored for xls/xlsx.
    charset = params.get("charset")
    ident = dataset_id(source)
    endpoint = {"ok": True, "endpoint": "%s/datasets/%s" % (base, ident)}

    if CACHE_ENABLED and not force:
        cached = CACHE.get(ident)
        upgrade = enrich and STORE.get_meta(ident) is None
        if cached is not None and STORE.get(ident) is not None and not upgrade:
            data, cached_key = cached
            key = _charset_key(data, charset)
            if key == cached_key:
                return 200, endpoint
            # Different decoding requested: re-parse the cached bytes,
            # keeping the dataset's enrichment state.
            keep = enrich or STORE.get_meta(ident) is not None
            _ingest_and_store(ident, data, charset, keep)
            CACHE.put(ident, data, key)
            return 200, endpoint

    data = fetch(source)
    _ingest_and_store(ident, data, charset, enrich)
    if CACHE_ENABLED:
        CACHE.put(ident, data, _charset_key(data, charset))
    return 200, endpoint


# --------------------------------------------------------------- upload

UPLOAD_FIELDS = ("file", "attachment")
MAX_UPLOAD = 200 * 1024 * 1024


def _parse_header_block(block):
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        block + b"\r\n\r\n", headersonly=True)
    return msg


def parse_multipart(content_type, body):
    """Return {field_name: bytes} (first occurrence wins)."""
    ctype_msg = email.message.Message()
    ctype_msg["Content-Type"] = content_type
    boundary = ctype_msg.get_param("boundary")
    if not boundary or not isinstance(boundary, str):
        raise ApiError(400, "Malformed multipart request: missing boundary")
    delim = b"--" + boundary.encode("latin-1")
    if body.startswith(delim):
        pos = 0
    else:
        pos = body.find(b"\r\n" + delim)
        if pos < 0:
            raise ApiError(400, "Malformed multipart request: no boundary found")
        pos += 2
    fields = {}
    closed = False
    while True:
        pos += len(delim)
        if body[pos:pos + 2] == b"--":
            closed = True
            break
        # skip transport padding and the line break after the delimiter
        eol = body.find(b"\r\n", pos)
        if eol < 0 or body[pos:eol].strip(b" \t"):
            raise ApiError(400, "Malformed multipart request: bad delimiter line")
        part_start = eol + 2
        nxt = body.find(b"\r\n" + delim, part_start)
        if nxt < 0:
            raise ApiError(400, "Malformed multipart request: unterminated part")
        part = body[part_start:nxt]
        sep = part.find(b"\r\n\r\n")
        if sep < 0:
            if part.startswith(b"\r\n"):
                headers, content = b"", part[2:]
            else:
                raise ApiError(400, "Malformed multipart request: bad part headers")
        else:
            headers, content = part[:sep], part[sep + 4:]
        msg = _parse_header_block(headers)
        disp = msg.get("Content-Disposition")
        name = None
        if disp is not None:
            dmsg = email.message.Message()
            dmsg["Content-Disposition"] = str(disp)
            name = dmsg.get_param("name", header="content-disposition")
        if isinstance(name, str) and name not in fields:
            fields[name] = content
        pos = nxt + 2
    if not closed:
        raise ApiError(400, "Malformed multipart request")
    return fields


def handle_upload(content_type, body, base=""):
    if content_type is None or content_type.split(";")[0].strip().lower() != "multipart/form-data":
        raise ApiError(415, "Upload requires multipart/form-data")
    fields = parse_multipart(content_type, body)
    for name in UPLOAD_FIELDS:
        if name in fields:
            data = fields[name]
            break
    else:
        raise ApiError(400, "Missing file field (expected 'file' or 'attachment')")
    check_size(len(data))
    columns, rows, raw = ingest(data)
    ident = hashlib.sha256(data).hexdigest()[:16]
    STORE.put(ident, columns, rows, raw)
    return 200, {"ok": True, "endpoint": "%s/datasets/%s" % (base, ident)}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc",
                  "_rowid", "_total")
_UINT_RE = re.compile(r"^[0-9]+$")


def _parse_controls(pairs):
    controls = {}
    for key, value in pairs:
        if key in CONTROL_PARAMS:
            if key in controls:
                raise ApiError(400, "Parameter %s may only be given once" % key)
            controls[key] = value
    return controls


QUERY_TIMEOUT = 10.0
COMPARATORS = ("exact", "contains", "less", "greater")


def _to_float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _parse_filters(pairs):
    """Return [(column, comparator, value)] for filter params, validated."""
    seen = set()
    filters = []
    for key, value in pairs:
        if key.startswith("_") or "__" not in key:
            continue
        if key in seen:
            raise ApiError(400, "Duplicate filter: %s" % key)
        seen.add(key)
        column, _, comparator = key.rpartition("__")
        if comparator not in COMPARATORS:
            raise ApiError(400, "Invalid comparator %r in %s (expected one of %s)"
                           % (comparator, key, "|".join(COMPARATORS)))
        if comparator in ("less", "greater"):
            number = _to_float(value)
            if number is None:
                raise ApiError(400, "Filter %s requires a numeric value, got %r"
                               % (key, value))
            value = number
        filters.append((column, comparator, value))
    return filters


def _make_predicate(index, comparator, value):
    if comparator == "exact":
        return lambda row: row[index] == value
    if comparator == "contains":
        return lambda row: value in row[index]

    def numeric(row):
        stored = _to_float(row[index])
        if stored is None or stored != stored:
            return False
        return stored < value if comparator == "less" else stored > value
    return numeric


def _resolve_filters(filters, columns):
    predicates = []
    for column, comparator, value in filters:
        if column not in columns:
            raise ApiError(400, "Unknown filter column: %s" % column)
        predicates.append(_make_predicate(columns.index(column), comparator, value))
    return predicates


def _parse_int(name, value, minimum):
    if not _UINT_RE.match(value):
        raise ApiError(400, "Invalid %s: %r" % (name, value))
    number = int(value)
    if number < minimum:
        raise ApiError(400, "Invalid %s: %r" % (name, value))
    return number


def _sort_key(index):
    def key(item):
        value = item[1][index]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return (0, value, "")
        return (1, 0, str(value))
    return key


def _query(ident, pairs, export=False):
    start = time.perf_counter()
    controls = _parse_controls(pairs)
    filters = _parse_filters(pairs)
    size = ROW_LIMIT
    if "_size" in controls:
        size = _parse_int("_size", controls["_size"], 1)
    offset = 0
    if "_offset" in controls:
        offset = _parse_int("_offset", controls["_offset"], 0)
    if not export:
        shape = controls.get("_shape", "lists")
        if shape not in ("lists", "objects"):
            raise ApiError(400, "Invalid _shape: %r (expected lists or objects)" % shape)
        for toggle in ("_rowid", "_total"):
            if toggle in controls and controls[toggle] != "hide":
                raise ApiError(400, "Invalid %s: %r (only 'hide' is allowed)"
                               % (toggle, controls[toggle]))
    for name in ("_sort", "_sort_desc"):
        if name in controls and controls[name] == "":
            raise ApiError(400, "Empty value for %s" % name)

    entry = STORE.get(ident)
    if entry is None:
        raise ApiError(404, "Unknown dataset: %s" % ident)
    columns, rows, raw = entry
    predicates = _resolve_filters(filters, columns)

    sort_col, descending = None, False
    if "_sort_desc" in controls:
        sort_col, descending = controls["_sort_desc"], True
    elif "_sort" in controls:
        sort_col = controls["_sort"]
    if sort_col is not None and sort_col not in columns:
        raise ApiError(400, "Unknown sort column: %s" % sort_col)

    # rowid is the 1-based source-file row number; the header is row 1,
    # so the first data row is row 2.
    indexed = []
    deadline = start + QUERY_TIMEOUT
    for position, (row, raw_row) in enumerate(zip(rows, raw)):
        if predicates and position % 1024 == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "Query timed out")
        if all(pred(raw_row) for pred in predicates):
            indexed.append((position + 2, row, raw_row))
    if sort_col is not None:
        idx = columns.index(sort_col)
        # sorted() is stable for both directions when reverse=True is used.
        indexed = sorted(indexed, key=_sort_key(idx), reverse=descending)
    total = len(indexed)
    page = indexed[offset:offset + size]
    return start, controls, columns, total, page


def handle_export(ident, pairs=()):
    _, _, columns, _, page = _query(ident, pairs, export=True)
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    for _, _, raw_row in page:
        writer.writerow(raw_row)
    return buf.getvalue().encode("utf-8")


def handle_dataset(ident, pairs=()):
    start, controls, columns, total, page = _query(ident, pairs)
    shape = controls.get("_shape", "lists")
    show_rowid = controls.get("_rowid") != "hide"
    if shape == "objects":
        result_rows = []
        for rowid, row, _ in page:
            obj = {}
            if show_rowid:
                obj["rowid"] = rowid
            obj.update(zip(columns, row))
            result_rows.append(obj)
    else:
        result_rows = [list(row) for _, row, _ in page]

    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    payload = {
        "ok": True,
        "columns": list(columns),
        "rows": result_rows,
    }
    if controls.get("_total") != "hide":
        payload["total"] = total
    meta = STORE.get_meta(ident)
    if meta:
        for key in ("dataset_summary", "column_details"):
            if key in meta:
                payload[key] = json.loads(json.dumps(meta[key]))
    payload["query_ms"] = round(elapsed, 3)
    return 200, payload


# --------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _endpoint_base(self):
        if not REQUIRE_TLS:
            return ""
        host = (self.headers.get("Host") or "").strip()
        if not host:
            addr, port = self.server.server_address[:2]
            host = "%s:%d" % (addr, port)
        return "https://" + host

    def _guard(self):
        """Apply the origin allowlist; return True if the request was rejected."""
        message = origin_allowed(self.headers.get("Referer"))
        if message is None:
            return False
        if self.command not in ("GET", "HEAD", "OPTIONS"):
            self.close_connection = True
        self._send(403, {"ok": False, "error": message})
        return True

    def do_OPTIONS(self):
        if self._guard():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self._guard():
            return
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            params = dict(pairs)
            if path in ("/convert", "/convert/"):
                status, payload = handle_convert(pairs, self._endpoint_base())
            elif path.startswith("/datasets/") and path.count("/") == 2 and len(path) > len("/datasets/"):
                status, payload = handle_dataset(path[len("/datasets/"):], pairs)
            elif (path.startswith("/datasets/") and path.endswith("/export")
                  and path.count("/") == 3 and len(path) > len("/datasets//export")):
                ident = path[len("/datasets/"):-len("/export")]
                self._send_csv(ident, handle_export(ident, pairs))
                return
            else:
                raise ApiError(404, "Not found: %s" % path)
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover - safety net
            status, payload = 500, {"ok": False, "error": "Internal error: %s" % e}
        self._send(status, payload)

    def _send_csv(self, ident, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="%s.csv"' % ident)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _read_body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            chunks = []
            while True:
                line = self.rfile.readline(65537)
                try:
                    length = int(line.split(b";")[0].strip(), 16)
                except ValueError:
                    raise ApiError(400, "Malformed chunked body")
                if length == 0:
                    while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                        pass
                    break
                chunks.append(self.rfile.read(length))
                self.rfile.readline(65537)
            return b"".join(chunks)
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "Invalid Content-Length")
        if n < 0 or n > MAX_UPLOAD:
            self.close_connection = True
            raise ApiError(400, "Invalid Content-Length")
        return self.rfile.read(n)

    def do_POST(self):
        if self._guard():
            return
        try:
            path = urllib.parse.urlsplit(self.path).path
            body = self._read_body()
            if path in ("/upload", "/upload/"):
                status, payload = handle_upload(self.headers.get("Content-Type"), body,
                                               self._endpoint_base())
            else:
                raise ApiError(405, "Method not allowed")
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover - safety net
            status, payload = 500, {"ok": False, "error": "Internal error: %s" % e}
        self._send(status, payload)

    def _not_allowed(self):
        if self._guard():
            return
        self._send(405, {"ok": False, "error": "Method not allowed"})

    do_PUT = do_DELETE = do_PATCH = _not_allowed

    def do_HEAD(self):
        self.do_GET()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command == "start":
        global CACHE_ENABLED, MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST, REQUIRE_TLS
        try:
            config = load_config()
            os.makedirs(config["STORAGE_DIR"], exist_ok=True)
            if not os.path.isdir(config["STORAGE_DIR"]):
                raise ConfigError("STORAGE_DIR is not a directory: %s"
                                  % config["STORAGE_DIR"])
        except (ConfigError, OSError) as e:
            print("datagate: %s" % e, file=sys.stderr)
            return 2
        CACHE_ENABLED = config["CACHE_ENABLED"]
        MAX_SOURCE_SIZE = config["MAX_SOURCE_SIZE"]
        ORIGIN_ALLOWLIST = config["ORIGIN_ALLOWLIST"]
        REQUIRE_TLS = config["REQUIRE_TLS"]
        STORE.set_dir(config["STORAGE_DIR"])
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
