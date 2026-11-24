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
MAX_BYTES = 50 * 1024 * 1024

DATASETS = {}
LOCK = threading.Lock()

# /convert cache: source URL -> charset key used when it was ingested
CACHE = {}
CACHE_ENABLED = True
# source URL -> dataset ids issued for it (last is current)
SOURCE_IDS = {}
FORCE_GEN = {}

TRUE_VALUES = ("1", "true", "yes", "on")
FALSE_VALUES = ("0", "false", "no", "off")


def parse_bool_env(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    v = raw.strip().lower()
    if v in TRUE_VALUES:
        return True
    if v in FALSE_VALUES:
        return False
    raise ValueError("invalid value for %s: %r (expected one of: %s)"
                     % (name, raw, ", ".join(TRUE_VALUES + FALSE_VALUES)))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# URL / fetching
# --------------------------------------------------------------------------

def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(400, "invalid source URL")
    try:
        host = parsed.hostname
        parsed.port  # raises ValueError on bad port
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "remote source returned HTTP %d" % e.code)
    except Exception as e:  # URLError, timeouts, connection errors...
        raise ApiError(404, "source unreachable: %s" % (getattr(e, "reason", None) or e))
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source too large")
    return data, ctype


# --------------------------------------------------------------------------
# Decoding
# --------------------------------------------------------------------------

def resolve_charset(charset):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:\-]*", charset or ""):
        raise ApiError(400, "malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "unsupported charset: %s" % charset)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "unsupported charset: %s" % charset)
    return info.name


def decode_with(data, charset):
    try:
        text = data.decode(charset)
    except (UnicodeDecodeError, LookupError):
        raise ApiError(400, "content cannot be decoded with charset %s" % charset)
    return text.lstrip("﻿")


def detect_decode(data):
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
                return data.decode(enc).lstrip("﻿")
            except UnicodeDecodeError:
                break
    # UTF-16 without BOM: many NUL bytes in alternating positions
    if len(data) >= 4 and data.count(b"\x00") > len(data) // 4:
        even = data[0::2].count(b"\x00")
        odd = data[1::2].count(b"\x00")
        enc = "utf-16-le" if odd > even else "utf-16-be"
        try:
            return data.decode(enc)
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

CANDIDATES = [",", ";", "\t", "|"]


class _Rows(list):
    """List of parsed records that also remembers each record's 1-based
    row number in the source file (header is row 1)."""

    def __init__(self):
        super().__init__()
        self.nums = []


def split_rows(text, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim,
                        quotechar='"', doublequote=True, strict=False)
    rows = _Rows()
    try:
        for recno, row in enumerate(reader, start=1):
            if not row or all(c.strip() == "" for c in row):
                continue
            rows.append(row)
            rows.nums.append(recno)
    except csv.Error:
        return None
    return rows


def score_delim(text, delim):
    rows = split_rows(text, delim)
    if not rows or len(rows) < 1:
        return None, (0, 0, 0)
    sample = rows[:200]
    ncols = len(sample[0])
    consistent = sum(1 for r in sample if len(r) == ncols)
    ratio = consistent / len(sample)
    if ncols < 2:
        # single-column candidate: lowest priority, valid only if every row
        # has exactly one field
        return rows, (1 if ratio == 1.0 else 0, ratio, ncols)
    return rows, (2 if ratio >= 0.8 else 0, ratio, ncols)


def looks_non_tabular(text, ctype):
    ct = ctype.lower().split(";")[0].strip()
    if ct in ("text/html", "application/xhtml+xml", "application/json",
              "application/xml", "text/xml", "application/javascript",
              "image/png", "image/jpeg", "image/gif", "application/pdf",
              "application/zip", "application/octet-stream+binary"):
        return True
    s = text.lstrip()[:512].lower()
    if s.startswith("<") and ("<html" in s or "<!doctype" in s or "<?xml" in s or "<body" in s or "<div" in s):
        return True
    if s[:1] in ("{", "["):
        try:
            json.loads(text)
            return True
        except ValueError:
            pass
    if "\x00" in text[:4096]:
        return True
    return False


def parse_csv(text, ctype):
    if not text.strip():
        raise ApiError(400, "empty content is not tabular")
    if looks_non_tabular(text, ctype):
        raise ApiError(400, "content is not tabular")
    best = None
    best_score = None
    for d in CANDIDATES:
        rows, score = score_delim(text, d)
        if rows is None:
            continue
        if best_score is None or score > best_score:
            best, best_score, best_delim = rows, score, d
    if best is None or best_score[0] == 0:
        raise ApiError(400, "content is not tabular (no delimiter detected)")
    rows = best
    if len(rows) < 2:
        raise ApiError(400, "a header row and at least one data row are required")
    header = list(rows[0])
    n = len(header)
    data = []
    raw = []
    rowids = list(rows.nums[1:])
    for r in rows[1:]:
        if len(r) < n:
            r = r + [""] * (n - len(r))
        elif len(r) > n:
            extra = r[n:]
            if any(c.strip() for c in extra):
                # tolerate only trailing empty fields
                r = r[:n]
            else:
                r = r[:n]
        raw.append(list(r))
        data.append([convert_value(v, best_delim) for v in r])
    return header, data, rowids, raw


INT_RE = re.compile(r"[+-]?(?:0|[1-9]\d*)")
DEC_RE = re.compile(r"[+-]?(?:\d+\.\d+|\.\d+|\d+\.)(?:[eE][+-]?\d+)?|[+-]?\d+[eE][+-]?\d+")
DEC_COMMA_RE = re.compile(r"[+-]?\d+,\d+")


def convert_value(v, delim):
    s = v.strip()
    if not s:
        return v
    if INT_RE.fullmatch(s):
        return int(s)
    if DEC_RE.fullmatch(s):
        f = float(s)
        if f != f or f in (float("inf"), float("-inf")):
            return v
        return f
    if delim != "," and DEC_COMMA_RE.fullmatch(s):
        return float(s.replace(",", "."))
    return v


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# Spreadsheets
# --------------------------------------------------------------------------

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"

BINARY_MAGICS = (
    b"%PDF", b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"PK\x05\x06", b"PK\x07\x08",
    b"\x1f\x8b", b"BZh", b"7z\xbc\xaf", b"Rar!", b"\x7fELF", b"MZ",
    b"\x00\x00\x01\x00", b"RIFF", b"OggS", b"ID3", b"fLaC", b"wOF",
    b"SQLite format 3",
)


def detect_format(data):
    if data.startswith(OLE_MAGIC):
        return "xls"
    if data.startswith(ZIP_MAGIC):
        try:
            import zipfile
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except Exception:
            raise ApiError(400, "unrecognized or corrupt file format")
        if "xl/workbook.xml" in names or any(n.startswith("xl/") for n in names):
            return "xlsx"
        raise ApiError(400, "unsupported file format")
    for m in BINARY_MAGICS:
        if data.startswith(m):
            raise ApiError(400, "unsupported file format")
    return "csv"


def _num_to_text(v):
    if isinstance(v, int):
        return str(v)
    if v == int(v) and abs(v) < 1e16:
        return str(int(v))
    return repr(v)


def _cell(v):
    """Return (converted, raw_text) for a spreadsheet cell value."""
    import datetime
    if v is None:
        return "", ""
    if isinstance(v, bool):
        s = "TRUE" if v else "FALSE"
        return s, s
    if isinstance(v, int):
        return v, str(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v), str(v)
        if v == int(v) and abs(v) < 1e16:
            return int(v), str(int(v))
        return v, repr(v)
    if isinstance(v, datetime.datetime):
        if v.time() == datetime.time(0, 0):
            s = v.date().isoformat()
        else:
            s = v.isoformat()
        return s, s
    if isinstance(v, (datetime.date, datetime.time)):
        s = v.isoformat()
        return s, s
    if isinstance(v, datetime.timedelta):
        s = str(v)
        return s, s
    s = str(v)
    return s, s


def _read_xlsx(data):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True,
                                    data_only=True)
    except Exception:
        raise ApiError(400, "could not read xlsx workbook")
    try:
        if not wb.worksheets:
            raise ApiError(400, "workbook has no worksheets")
        ws = wb.worksheets[0]
        out = []
        for rnum, row in enumerate(ws.iter_rows(values_only=True), start=1):
            out.append((rnum, list(row)))
        return out
    except ApiError:
        raise
    except Exception:
        raise ApiError(400, "could not read xlsx workbook")
    finally:
        try:
            wb.close()
        except Exception:
            pass


def _read_xls(data):
    import xlrd
    try:
        book = xlrd.open_workbook(file_contents=data)
    except Exception:
        raise ApiError(400, "could not read xls workbook")
    try:
        if book.nsheets < 1:
            raise ApiError(400, "workbook has no worksheets")
        sh = book.sheet_by_index(0)
        out = []
        for r in range(sh.nrows):
            vals = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                t = cell.ctype
                v = cell.value
                if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    v = None
                elif t == xlrd.XL_CELL_BOOLEAN:
                    v = bool(v)
                elif t == xlrd.XL_CELL_ERROR:
                    v = xlrd.error_text_from_code.get(v, "#ERR")
                elif t == xlrd.XL_CELL_DATE:
                    try:
                        v = xlrd.xldate.xldate_as_datetime(v, book.datemode)
                    except Exception:
                        pass
                vals.append(v)
            out.append((r + 1, vals))
        return out
    except ApiError:
        raise
    except Exception:
        raise ApiError(400, "could not read xls workbook")


def parse_spreadsheet(data, fmt):
    raw_rows = _read_xlsx(data) if fmt == "xlsx" else _read_xls(data)
    rows = []
    for rnum, vals in raw_rows:
        cells = [_cell(v) for v in vals]
        if not cells or all(raw.strip() == "" for _, raw in cells):
            continue
        rows.append((rnum, cells))
    if len(rows) < 2:
        raise ApiError(400, "a header row and at least one data row are required")
    # determine the width: last column with any content
    width = 0
    for _, cells in rows:
        for i in range(len(cells) - 1, -1, -1):
            if cells[i][1].strip() != "":
                width = max(width, i + 1)
                break
    if width < 1:
        raise ApiError(400, "content is not tabular")
    header = []
    first = rows[0][1]
    for i in range(width):
        header.append(first[i][1] if i < len(first) else "")
    data_rows, rowids, raw = [], [], []
    for rnum, cells in rows[1:]:
        cells = cells[:width] + [("", "")] * (width - len(cells))
        data_rows.append([c for c, _ in cells])
        raw.append([r for _, r in cells])
        rowids.append(rnum)
    return header, data_rows, rowids, raw


def ingest(data, ctype, charset, charset_err=None):
    fmt = detect_format(data)
    if fmt in ("xls", "xlsx"):
        # charset applies only to text CSV sources; ignore it here
        return parse_spreadsheet(data, fmt)
    if charset_err is not None:
        raise charset_err
    text = decode_with(data, charset) if charset else detect_decode(data)
    return parse_csv(text, ctype)


def _charset_param(params):
    """Resolve the charset parameter; return (charset, deferred_error).

    Errors are deferred because charset applies only to text CSV sources and
    must be ignored for spreadsheets."""
    if "charset" not in params:
        return None, None
    try:
        return resolve_charset(params["charset"][0].strip()), None
    except ApiError as e:
        return None, e


def store(did, parsed):
    columns, rows, rowids, raw = parsed
    with LOCK:
        DATASETS[did] = {"columns": columns, "rows": rows, "rowids": rowids,
                         "raw": raw}


def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def handle_convert(params):
    sources = params.get("source")
    if not sources or not sources[0].strip():
        raise ApiError(400, "missing required parameter: source")
    source = sources[0]
    force_vals = params.get("force")
    if force_vals is not None and len(force_vals) > 1:
        raise ApiError(400, "parameter force may only be specified once")
    force = force_vals is not None
    validate_url(source)
    charset, charset_err = _charset_param(params)
    ckey = (charset, charset_err.message if charset_err else None)
    with LOCK:
        did = SOURCE_IDS.get(source, [dataset_id(source)])[-1]
    if CACHE_ENABLED:
        with LOCK:
            entry = CACHE.get(source)
        if entry is not None and entry[0] == ckey and entry[1] in DATASETS:
            if not force:
                return 200, {"ok": True, "endpoint": "/datasets/%s" % entry[1]}
        if force:
            # Forced re-ingestion mints a fresh dataset id; data is stored
            # only after a successful fetch/parse, so a failure keeps the
            # prior dataset queryable.
            with LOCK:
                FORCE_GEN[source] = FORCE_GEN.get(source, 0) + 1
                did = dataset_id("%s\x00force:%d:%d" % (
                    source, FORCE_GEN[source], time.time_ns()))
    try:
        data, ctype = fetch(source)
    except ApiError:
        if charset_err is not None:
            raise charset_err
        raise
    parsed = ingest(data, ctype, charset, charset_err)
    with LOCK:
        ids = SOURCE_IDS.setdefault(source, [])
        if did not in ids:
            ids.append(did)
        all_ids = list(ids)
    # older ids of this source are replaced with the refreshed data
    for i in all_ids:
        store(i, parsed)
    with LOCK:
        if CACHE_ENABLED:
            CACHE[source] = (ckey, did)
        else:
            CACHE.pop(source, None)
    return 200, {"ok": True, "endpoint": "/datasets/%s" % did}


# --------------------------------------------------------------------------
# Upload (multipart/form-data)
# --------------------------------------------------------------------------

def _parse_header_params(value):
    """Parse 'type; a=b; c="d"' into (type, {a: b, c: d})."""
    parts = []
    cur, inq, esc = [], False, False
    for ch in value:
        if esc:
            cur.append(ch)
            esc = False
        elif inq and ch == "\\":
            esc = True
        elif ch == '"':
            inq = not inq
            cur.append(ch)
        elif ch == ";" and not inq:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    main = parts[0].strip().lower()
    params = {}
    for p in parts[1:]:
        if "=" not in p:
            continue
        k, v = p.split("=", 1)
        k = k.strip().lower()
        v = v.strip()
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1]
        params[k] = v
    return main, params


def parse_multipart(body, boundary):
    """Return list of (name, filename, content_type, data). Raises ApiError
    400 on malformed input."""
    if not boundary or len(boundary) > 200:
        raise ApiError(400, "malformed multipart body: bad boundary")
    delim = b"--" + boundary.encode("latin-1")
    pos = body.find(delim)
    if pos < 0:
        raise ApiError(400, "malformed multipart body")
    parts = []
    pos += len(delim)
    closed = False
    while True:
        if body[pos:pos + 2] == b"--":
            closed = True
            break
        # skip optional whitespace then CRLF
        eol = body.find(b"\n", pos)
        if eol < 0:
            break
        if body[pos:eol].strip(b" \t\r") != b"":
            raise ApiError(400, "malformed multipart body")
        pos = eol + 1
        hend = body.find(b"\r\n\r\n", pos)
        sep_len = 4
        alt = body.find(b"\n\n", pos)
        if hend < 0 or (0 <= alt < hend):
            hend, sep_len = alt, 2
        if hend < 0:
            raise ApiError(400, "malformed multipart body: bad part headers")
        raw_headers = body[pos:hend].decode("utf-8", "replace")
        pos = hend + sep_len
        nxt = body.find(b"\r\n" + delim, pos)
        nlen = 2
        if nxt < 0:
            nxt = body.find(b"\n" + delim, pos)
            nlen = 1
        if nxt < 0:
            raise ApiError(400, "malformed multipart body: unterminated part")
        content = body[pos:nxt]
        pos = nxt + nlen + len(delim)
        headers = {}
        for line in re.split(r"\r?\n", raw_headers):
            if not line.strip():
                continue
            if ":" not in line:
                raise ApiError(400, "malformed multipart body: bad part header")
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
        disp = headers.get("content-disposition")
        if not disp:
            raise ApiError(400, "malformed multipart body: missing Content-Disposition")
        dtype, dparams = _parse_header_params(disp)
        if dtype != "form-data" or "name" not in dparams:
            raise ApiError(400, "malformed multipart body: bad Content-Disposition")
        parts.append((dparams["name"], dparams.get("filename"),
                      headers.get("content-type", ""), content))
    if not closed:
        raise ApiError(400, "malformed multipart body: missing closing boundary")
    return parts


def handle_upload(handler, params):
    ctype = handler.headers.get("Content-Type", "") or ""
    main, cparams = _parse_header_params(ctype)
    if main != "multipart/form-data":
        raise ApiError(415, "request must be multipart/form-data")
    length = handler.headers.get("Content-Length")
    if length is None:
        if "chunked" in (handler.headers.get("Transfer-Encoding", "") or "").lower():
            body = handler._read_chunked()
        else:
            raise ApiError(400, "malformed multipart body: missing Content-Length")
    else:
        try:
            n = int(length)
            if n < 0:
                raise ValueError
        except ValueError:
            raise ApiError(400, "invalid Content-Length")
        if n > MAX_BYTES + 1024 * 1024:
            raise ApiError(400, "upload too large")
        body = handler.rfile.read(n)
        if len(body) < n:
            raise ApiError(400, "malformed multipart body: truncated")
    handler._body_consumed = True
    parts = parse_multipart(body, cparams.get("boundary"))
    chosen = None
    for wanted in ("file", "attachment"):
        for name, filename, pctype, content in parts:
            if name == wanted:
                chosen = (filename, pctype, content)
                break
        if chosen:
            break
    if chosen is None:
        raise ApiError(400, "missing file field: expected 'file' or 'attachment'")
    filename, pctype, data = chosen
    if len(data) > MAX_BYTES:
        raise ApiError(400, "file too large")
    charset, charset_err = _charset_param(params)
    parsed = ingest(data, pctype, charset, charset_err)
    did = hashlib.sha256(b"upload:" + data).hexdigest()[:16]
    store(did, parsed)
    return 200, {"ok": True, "endpoint": "/datasets/%s" % did}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc",
                  "_rowid", "_total")
UINT_RE = re.compile(r"[0-9]+")


def _single(params, name):
    vals = params.get(name)
    if vals is None:
        return None
    if len(vals) > 1:
        raise ApiError(400, "parameter %s may only be specified once" % name)
    return vals[0]


def _parse_int(value, name, minimum):
    if value is None:
        return None
    kind = "positive" if minimum > 0 else "non-negative"
    if not UINT_RE.fullmatch(value) or int(value) < minimum:
        raise ApiError(400, "%s must be a %s integer" % (name, kind))
    return int(value)


def sort_key(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (1, value, "")
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return (0, 0, "")
    return (2, 0, str(value))


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = float(os.environ.get("DATAGATE_QUERY_TIMEOUT", "10"))


def parse_filters(params):
    """Return a list of (column, comparator, value, numeric_value)."""
    filters = []
    for key, vals in params.items():
        if key.startswith("_") or "__" not in key:
            continue
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, "invalid comparator '%s' in filter %s "
                           "(expected one of: exact, contains, less, greater)"
                           % (comparator, key))
        if len(vals) > 1:
            raise ApiError(400, "duplicate filter key: %s" % key)
        value = vals[0]
        num = None
        if comparator in ("less", "greater"):
            num = _to_float(value)
            if num is None:
                raise ApiError(400, "filter %s requires a numeric value, got '%s'"
                               % (key, value))
        filters.append((column, comparator, value, num))
    return filters


def _to_float(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
    else:
        try:
            f = float(str(value).strip())
        except (ValueError, OverflowError):
            return None
    if f != f:
        return None
    return f


def _text_forms(raw, conv):
    forms = [raw]
    if isinstance(conv, (int, float)) and not isinstance(conv, bool):
        alt = json.dumps(conv)
        if alt != raw:
            forms.append(alt)
    return forms


def _match(comparator, value, num, raw, conv):
    if comparator == "exact":
        return value in _text_forms(raw, conv)
    if comparator == "contains":
        return any(value in f for f in _text_forms(raw, conv))
    stored = _to_float(conv)
    if stored is None:
        stored = _to_float(raw)
    if stored is None:
        return False
    if comparator == "less":
        return stored < num
    return stored > num


def run_query(did, params):
    start = time.perf_counter()
    for name in CONTROL_PARAMS:
        _single(params, name)
    size = _parse_int(_single(params, "_size"), "_size", 1)
    offset = _parse_int(_single(params, "_offset"), "_offset", 0)
    size = DEFAULT_LIMIT if size is None else size
    offset = 0 if offset is None else offset
    shape = _single(params, "_shape")
    if shape is None:
        shape = "lists"
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects'")
    hide = {}
    for name in ("_rowid", "_total"):
        v = _single(params, name)
        if v is not None and v != "hide":
            raise ApiError(400, "%s only accepts the value 'hide'" % name)
        hide[name] = v == "hide"
    filters = parse_filters(params)
    sort_asc = _single(params, "_sort")
    sort_desc = _single(params, "_sort_desc")
    for pname, val in (("_sort", sort_asc), ("_sort_desc", sort_desc)):
        if val is not None and val == "":
            raise ApiError(400, "%s requires a column name" % pname)

    with LOCK:
        ds = DATASETS.get(did)
    if ds is None:
        raise ApiError(404, "dataset not found")
    columns = list(ds["columns"])

    def col_index(name, pname):
        if name is None:
            return None
        if name not in columns:
            raise ApiError(400, "%s: unknown column: %s" % (pname, name))
        return columns.index(name)

    asc_idx = col_index(sort_asc, "_sort")
    desc_idx = col_index(sort_desc, "_sort_desc")

    compiled = []
    for column, comparator, value, num in filters:
        if column not in columns:
            raise ApiError(400, "unknown filter column: %s" % column)
        compiled.append((columns.index(column), comparator, value, num))

    raw_rows = ds.get("raw") or ds["rows"]
    indexed = []
    deadline = start + QUERY_TIMEOUT
    for i, (rowid, row) in enumerate(zip(ds["rowids"], ds["rows"])):
        if compiled and (i & 1023) == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "query timed out")
        if compiled:
            raw = raw_rows[i]
            ok = True
            for idx, comparator, value, num in compiled:
                rv = raw[idx]
                if not isinstance(rv, str):
                    rv = "" if rv is None else str(rv)
                if not _match(comparator, value, num, rv, row[idx]):
                    ok = False
                    break
            if not ok:
                continue
        indexed.append((rowid, row, i))
    if time.perf_counter() > deadline:
        raise ApiError(400, "query timed out")
    if desc_idx is not None:
        # Python's sort with reverse=True preserves the order of equal items
        indexed.sort(key=lambda t: sort_key(t[1][desc_idx]), reverse=True)
    elif asc_idx is not None:
        indexed.sort(key=lambda t: sort_key(t[1][asc_idx]))
    total = len(indexed)
    page = indexed[offset:offset + size]
    return {"start": start, "columns": columns, "page": page, "total": total,
            "shape": shape, "hide": hide, "raw": raw_rows}


def handle_dataset(did, params):
    q = run_query(did, params)
    start, columns, page = q["start"], q["columns"], q["page"]
    total, shape, hide = q["total"], q["shape"], q["hide"]
    if shape == "objects":
        out_rows = []
        for rowid, r, _ in page:
            obj = {}
            if not hide["_rowid"]:
                obj["rowid"] = rowid
            for c, v in zip(columns, r):
                if c not in obj:
                    obj[c] = v
            out_rows.append(obj)
    else:
        out_rows = [list(r) for _, r, _ in page]

    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    payload = {"ok": True, "columns": columns, "rows": out_rows}
    if not hide["_total"]:
        payload["total"] = total
    payload["query_ms"] = round(elapsed, 3)
    return 200, payload


def _export_text(v):
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, float):
        return _num_to_text(v)
    return str(v)


def handle_export(did, params):
    q = run_query(did, params)
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(q["columns"])
    raw = q["raw"]
    for _, _, i in q["page"]:
        w.writerow([_export_text(v) for v in raw[i]])
    return buf.getvalue().encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_bytes(self, status, body, headers):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _read_chunked(self):
        chunks = []
        total = 0
        while True:
            line = self.rfile.readline(65537)
            try:
                n = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                raise ApiError(400, "malformed chunked body")
            if n == 0:
                while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                    pass
                break
            total += n
            if total > MAX_BYTES + 1024 * 1024:
                raise ApiError(400, "upload too large")
            chunks.append(self.rfile.read(n))
            self.rfile.readline(65537)
        return b"".join(chunks)

    def _dispatch(self, method):
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path
        params = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        if path.rstrip("/") == "/upload":
            if method != "POST":
                raise ApiError(405, "method not allowed")
            return handle_upload(self, params)
        if method == "POST":
            raise ApiError(405, "method not allowed")
        if path.rstrip("/") == "/convert":
            return handle_convert(params)
        m = re.fullmatch(r"/datasets/([^/]+)/export/?", path)
        if m:
            did = m.group(1)
            body = handle_export(did, params)
            return 200, ("csv", body, did)
        m = re.fullmatch(r"/datasets/([^/]+)/?", path)
        if m:
            return handle_dataset(m.group(1), params)
        raise ApiError(404, "route not found")

    def _handle(self, method):
        self._body_consumed = False
        try:
            status, payload = self._dispatch(method)
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "internal error: %s" % e}
        if method == "POST" and not self._body_consumed:
            self.close_connection = True
        if isinstance(payload, tuple) and payload[0] == "csv":
            _, body, did = payload
            self.send_bytes(status, body, [
                ("Content-Type", "text/csv"),
                ("Content-Disposition", 'attachment; filename="%s.csv"' % did),
            ])
        else:
            self.send_json(status, payload)

    def do_GET(self):
        self._handle("GET")

    def do_HEAD(self):
        self._handle("HEAD")

    def do_POST(self):
        self._handle("POST")

    def _not_allowed(self):
        self.close_connection = True
        self.send_json(405, {"ok": False, "error": "method not allowed"})

    do_PUT = do_DELETE = do_PATCH = _not_allowed


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="cmd")
    start = sub.add_parser("start")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.cmd != "start":
        parser.print_help()
        return 2
    global CACHE_ENABLED
    try:
        CACHE_ENABLED = parse_bool_env("CACHE_ENABLED", True)
    except ValueError as e:
        print("datagate: %s" % e, file=sys.stderr)
        return 1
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
