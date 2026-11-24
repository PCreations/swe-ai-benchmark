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
MAX_BYTES = 64 * 1024 * 1024
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))

DATASETS = {}
DATASETS_LOCK = threading.Lock()
CACHE_ENABLED = True
# source URL -> {"id": ds_id, "charset": charset, "spreadsheet": bool}
CONVERT_CACHE = {}

TRUE_VALUES = ("1", "true", "yes", "on")
FALSE_VALUES = ("0", "false", "no", "off")


def parse_bool_env(name, value):
    v = value.lower()
    if v in TRUE_VALUES:
        return True
    if v in FALSE_VALUES:
        return False
    raise ValueError("invalid value for %s: %r (expected one of %s)"
                     % (name, value, ", ".join(TRUE_VALUES + FALSE_VALUES)))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# helpers

def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def validate_url(source):
    if not source or source.strip() != source or any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")
    try:
        parsed = urllib.parse.urlsplit(source)
        _ = parsed.port  # raises ValueError for bad ports
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ApiError(400, "invalid source URL: only http and https URLs are supported")


def validate_charset(charset):
    if not charset or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]*$", charset):
        raise ApiError(400, "malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "unsupported charset: %s" % charset)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "unsupported charset: %s" % charset)
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0",
                                                  "Accept": "text/csv, text/plain, */*"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "source returned HTTP error %d" % e.code)
    except Exception as e:  # URLError, timeouts, connection errors, ...
        raise ApiError(404, "source unreachable: %s" % (getattr(e, "reason", None) or e))
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source file too large")
    return data, ctype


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
    # UTF-16 without BOM: many NUL bytes at alternating positions
    if len(data) >= 4 and data.count(b"\x00") > len(data) // 4:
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
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def decode(data, charset):
    if charset is None:
        return detect_and_decode(data)
    try:
        text = data.decode(charset)
    except (UnicodeDecodeError, LookupError):
        raise ApiError(400, "could not decode source with charset %s" % charset)
    if text.startswith("﻿"):
        text = text[1:]
    return text


def _parse(text, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim, quotechar='"',
                        skipinitialspace=False, strict=False)
    rows = _Rows()
    for num, row in enumerate(reader, start=1):
        if not row or all(c.strip() == "" for c in row):
            continue
        rows.append(row)
        rows.nums.append(num)
    return rows


class _Rows(list):
    """List of parsed records that also remembers each record's 1-based
    row number in the source file (the header is row 1)."""

    def __init__(self):
        super().__init__()
        self.nums = []


def _score(rows):
    """Return a score tuple for a parse; higher is better, None if unusable."""
    if len(rows) < 2:
        return None
    width = len(rows[0])
    if width < 2:
        return None
    sample = rows[: 200]
    consistent = sum(1 for r in sample if len(r) == width)
    ratio = consistent / len(sample)
    return (ratio, width)


def looks_non_tabular(text, ctype):
    head = text.lstrip()[:2048].lower()
    if "\x00" in text:
        return True
    if "html" in ctype.lower() or head.startswith("<!doctype") or head.startswith("<html") \
            or head.startswith("<?xml") or (head.startswith("<") and ">" in head):
        return True
    if head.startswith("{") or head.startswith("["):
        try:
            json.loads(text)
            return True
        except ValueError:
            pass
    return False


def parse_csv(text, ctype):
    if looks_non_tabular(text, ctype):
        raise ApiError(400, "source content is not tabular")
    best = None
    for delim in CANDIDATE_DELIMITERS:
        try:
            rows = _parse(text, delim)
        except csv.Error:
            continue
        score = _score(rows)
        if score is None or score[0] < 0.8:
            continue
        if best is None or score > best[0]:
            best = (score, delim, rows)
    if best is None:
        # Fall back to a single-column file: no delimiter in the header.
        single = False
        for cand in CANDIDATE_DELIMITERS:
            try:
                cand_rows = _parse(text, cand)
            except csv.Error:
                continue
            if len(cand_rows) >= 2 and len(cand_rows[0]) == 1:
                single = True
                break
        if not single:
            raise ApiError(400, "source content is not tabular (need a header row and at least one data row)")
        delim = "\x1f"
        rows = _parse(text, delim)
        if len(rows) < 2:
            raise ApiError(400, "source content is not tabular (need a header row and at least one data row)")
    else:
        _, delim, rows = best
    header = list(rows[0])
    width = len(header)
    data = []
    raw = []
    rownums = list(rows.nums[1:])
    for r in rows[1:]:
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width]
        raw.append(list(r))
        data.append([convert_value(v, delim) for v in r])
    return header, data, rownums, raw


INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(\d+\.\d+|\.\d+|\d+\.)([eE][+-]?\d+)?$|^[+-]?\d+[eE][+-]?\d+$")
COMMA_DEC_RE = re.compile(r"^[+-]?\d+,\d+$")


def convert_value(value, delim):
    s = value.strip()
    if INT_RE.match(s):
        return int(s)
    if DEC_RE.match(s):
        # reject decimals with leading zeros like 00.5 -> keep text
        intpart = s.lstrip("+-").split(".")[0].split("e")[0].split("E")[0]
        if len(intpart) > 1 and intpart.startswith("0"):
            return value
        f = float(s)
        if f != f or f in (float("inf"), float("-inf")):
            return value
        return f
    if delim != "," and COMMA_DEC_RE.match(s):
        intpart = s.lstrip("+-").split(",")[0]
        if len(intpart) > 1 and intpart.startswith("0"):
            return value
        return float(s.replace(",", "."))
    return value


# --------------------------------------------------------------------------
# multi-format ingestion

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"
BINARY_MAGICS = (b"%PDF", b"\x89PNG", b"GIF8", b"\xff\xd8\xff", b"\x1f\x8b", b"BZh",
                 b"7z\xbc\xaf", b"PK\x05\x06", b"PK\x07\x08", b"Rar!", b"\x7fELF", b"MZ",
                 b"OggS", b"ID3", b"RIFF", b"\x00\x00\x01\x00", b"wOFF", b"SQLite format")
NOT_TABULAR = "source content is not tabular (need a header row and at least one data row)"


def _cell_text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(v)
    return str(v)


def _norm_cell(v):
    """Normalise a spreadsheet cell value to a JSON-friendly value."""
    import datetime
    if v is None:
        return ""
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v)
        return v
    if isinstance(v, datetime.datetime):
        if v.time() == datetime.time(0, 0):
            return v.date().isoformat()
        return v.isoformat()
    if isinstance(v, (datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, datetime.timedelta):
        return str(v)
    return str(v)


def _header_text(v):
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return _cell_text(_norm_cell(v)) if not isinstance(v, str) else v


def _tabulate(sheet_rows):
    """sheet_rows: iterable of (rownum, [values]) with normalised values."""
    rows = []
    for num, vals in sheet_rows:
        vals = list(vals)
        if all((v == "" or (isinstance(v, str) and v.strip() == "")) for v in vals):
            continue
        rows.append((num, vals))
    if len(rows) < 2:
        raise ApiError(400, NOT_TABULAR)
    hnum, header_vals = rows[0]
    width = max(len(v) for _, v in rows)
    # drop trailing columns that are entirely empty
    while width > 0:
        col = [v[width - 1] if width - 1 < len(v) else "" for _, v in rows]
        if all(c == "" for c in col):
            width -= 1
        else:
            break
    if width == 0:
        raise ApiError(400, NOT_TABULAR)
    header = [_header_text(header_vals[i]) if i < len(header_vals) else "" for i in range(width)]
    data, raw, nums = [], [], []
    for num, vals in rows[1:]:
        vals = (vals + [""] * width)[:width]
        data.append(vals)
        raw.append([_cell_text(v) for v in vals])
        nums.append(num)
    return header, data, nums, raw


def parse_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xlsx support is not available")
    import warnings
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ApiError(400, "unsupported or corrupt file format")
    try:
        sheets = wb.worksheets
        if not sheets:
            raise ApiError(400, NOT_TABULAR)
        ws = sheets[0]
        try:
            ws.reset_dimensions()
        except Exception:
            pass
        out = []
        for num, row in enumerate(ws.iter_rows(values_only=True), start=1):
            out.append((num, [_norm_cell(v) for v in row]))
    except ApiError:
        raise
    except Exception:
        raise ApiError(400, "could not read xlsx workbook")
    finally:
        try:
            wb.close()
        except Exception:
            pass
    return _tabulate(out)


def parse_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xls support is not available")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True, logfile=io.StringIO())
    except Exception:
        raise ApiError(400, "unsupported or corrupt file format")
    try:
        if book.nsheets < 1:
            raise ApiError(400, NOT_TABULAR)
        sh = book.sheet_by_index(0)
        out = []
        for r in range(sh.nrows):
            vals = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                t, v = cell.ctype, cell.value
                if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    vals.append("")
                elif t == xlrd.XL_CELL_NUMBER:
                    if float(v).is_integer() and abs(v) < 2 ** 53:
                        vals.append(int(v))
                    else:
                        vals.append(float(v))
                elif t == xlrd.XL_CELL_BOOLEAN:
                    vals.append(bool(v))
                elif t == xlrd.XL_CELL_DATE:
                    try:
                        vals.append(_norm_cell(xlrd.xldate.xldate_as_datetime(v, book.datemode)))
                    except Exception:
                        vals.append(v)
                elif t == xlrd.XL_CELL_ERROR:
                    vals.append(xlrd.error_text_from_code.get(v, "#ERR"))
                else:
                    vals.append(str(v))
            out.append((r + 1, vals))
    except ApiError:
        raise
    except Exception:
        raise ApiError(400, "could not read xls workbook")
    finally:
        try:
            book.release_resources()
        except Exception:
            pass
    return _tabulate(out)


def is_spreadsheet(data):
    return data.startswith(ZIP_MAGIC) or data.startswith(OLE_MAGIC)


def ingest(data, ctype, charset, filename=""):
    ext = ""
    base = (filename or "").lower().rsplit("/", 1)[-1]
    if "." in base:
        ext = base.rsplit(".", 1)[1]
    if data.startswith(ZIP_MAGIC):
        return parse_xlsx(data)
    if data.startswith(OLE_MAGIC):
        return parse_xls(data)
    if any(data.startswith(m) for m in BINARY_MAGICS):
        raise ApiError(400, "unsupported file format")
    if ext in ("xls", "xlsx", "xlsm"):
        # Some ".xls" files are actually HTML or CSV text; accept CSV text only.
        pass
    text = decode(data, charset)
    return parse_csv(text, ctype)


# --------------------------------------------------------------------------
# handlers

def handle_convert(params):
    if "source" not in params or not params["source"] or not params["source"][0].strip():
        raise ApiError(400, "missing required parameter: source")
    source = params["source"][0]
    validate_url(source)
    charset = None
    charset_err = None
    if "charset" in params:
        try:
            charset = validate_charset(params["charset"][0].strip())
        except ApiError as e:
            charset_err = e
    force = False
    if "force" in params:
        if len(params["force"]) > 1:
            raise ApiError(400, "parameter force may only be given once")
        if params["force"][0] != "":
            raise ApiError(400, "parameter force is a presence flag and takes no value")
        force = True
    ds_id = dataset_id(source)
    if CACHE_ENABLED and not force:
        with DATASETS_LOCK:
            entry = CONVERT_CACHE.get(source)
            hit = entry is not None and entry["id"] in DATASETS
        if hit:
            if charset_err is not None and not entry["spreadsheet"]:
                raise charset_err
            if entry["spreadsheet"] or entry["charset"] == charset:
                return 200, {"ok": True, "endpoint": "/datasets/%s" % entry["id"]}
    try:
        data, ctype = fetch(source)
    except ApiError:
        # Preserve precedence: a bad charset is reported before fetch errors.
        if charset_err is not None:
            raise charset_err
        raise
    if charset_err is not None and not is_spreadsheet(data):
        raise charset_err
    store_dataset(ds_id, source, data, ctype, charset,
                  filename=urllib.parse.urlsplit(source).path)
    with DATASETS_LOCK:
        CONVERT_CACHE[source] = {"id": ds_id, "charset": charset,
                                 "spreadsheet": is_spreadsheet(data)}
    return 200, {"ok": True, "endpoint": "/datasets/%s" % ds_id}


def store_dataset(ds_id, source, data, ctype, charset, filename=""):
    columns, rows, rownums, raw = ingest(data, ctype, charset, filename)
    with DATASETS_LOCK:
        DATASETS[ds_id] = {"source": source, "columns": columns, "rows": rows, "rownums": rownums,
                           "raw": raw}


def handle_upload(headers, body, params):
    ctype = headers.get("Content-Type", "") or ""
    if not ctype.lower().strip().startswith("multipart/form-data"):
        raise ApiError(415, "upload requires multipart/form-data")
    fields, files = parse_multipart(ctype, body)
    part = files.get("file") or files.get("attachment")
    if part is None:
        for name in ("file", "attachment"):
            if name in fields:
                part = ("", fields[name], "")
                break
    if part is None:
        raise ApiError(400, "missing file field (expected 'file' or 'attachment')")
    filename, data, part_ctype = part
    charset = None
    cs = None
    if "charset" in params:
        cs = params["charset"][0]
    elif "charset" in fields:
        cs = fields["charset"].decode("utf-8", "replace")
    if cs is not None and not is_spreadsheet(data):
        # charset only applies to text CSV sources; ignored for spreadsheets.
        charset = validate_charset(cs.strip())
    if len(data) > MAX_BYTES:
        raise ApiError(400, "uploaded file too large")
    ds_id = hashlib.sha256(b"upload:" + data).hexdigest()[:16]
    store_dataset(ds_id, "upload:%s" % filename, data, part_ctype, charset, filename=filename)
    return 200, {"ok": True, "endpoint": "/datasets/%s" % ds_id}


def parse_multipart(ctype, body):
    """Return (fields, files): fields maps name -> bytes for every part,
    files maps name -> (filename, bytes, content_type) for parts with a filename."""
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ctype, re.I)
    if not m:
        raise ApiError(400, "malformed multipart body: missing boundary")
    boundary = (m.group(1) or m.group(2)).encode("latin-1", "replace")
    delim = b"--" + boundary
    if delim not in body:
        raise ApiError(400, "malformed multipart body")
    chunks = body.split(delim)
    fields, files = {}, {}
    closed = False
    for chunk in chunks[1:]:
        if chunk.startswith(b"--"):
            closed = True
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        elif chunk.startswith(b"\n"):
            chunk = chunk[1:]
        else:
            raise ApiError(400, "malformed multipart body")
        sep = chunk.find(b"\r\n\r\n")
        seplen = 4
        if sep < 0:
            sep = chunk.find(b"\n\n")
            seplen = 2
        if sep < 0:
            raise ApiError(400, "malformed multipart body: missing part headers")
        head = chunk[:sep].decode("utf-8", "replace")
        content = chunk[sep + seplen:]
        if content.endswith(b"\r\n"):
            content = content[:-2]
        elif content.endswith(b"\n"):
            content = content[:-1]
        hdrs = {}
        for line in re.split(r"\r?\n", head):
            if ":" in line:
                k, v = line.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        disp = hdrs.get("content-disposition", "")
        if not disp.lower().startswith("form-data"):
            raise ApiError(400, "malformed multipart body: bad Content-Disposition")
        nm = re.search(r'(?<![a-z*])name="([^"]*)"|(?<![a-z*])name=([^;\s]+)', disp, re.I)
        if not nm:
            raise ApiError(400, "malformed multipart body: part without name")
        name = nm.group(1) if nm.group(1) is not None else nm.group(2)
        fn = re.search(r'filename="([^"]*)"|filename=([^;\s]+)', disp, re.I)
        fields.setdefault(name, content)
        if fn:
            filename = fn.group(1) if fn.group(1) is not None else fn.group(2)
            files.setdefault(name, (filename, content, hdrs.get("content-type", "")))
    if not closed:
        raise ApiError(400, "malformed multipart body: missing closing boundary")
    return fields, files


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
DIGITS_RE = re.compile(r"^[0-9]+$")


def _sort_key(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    if value is None:
        return (-1, 0, "")
    return (1, 0, str(value))


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def _num(s):
    try:
        f = float(s.strip())
    except (ValueError, AttributeError):
        return None
    if f != f:  # NaN never compares meaningfully
        return None
    return f


def parse_filters(params, columns):
    filters = []
    for key, values in params.items():
        if key.startswith("_") or "__" not in key:
            continue
        column, comp = key.rsplit("__", 1)
        if len(values) > 1:
            raise ApiError(400, "duplicate filter key: %s" % key)
        if comp not in COMPARATORS:
            raise ApiError(400, "invalid comparator: %s (expected exact, contains, less or greater)"
                           % comp)
        if column not in columns:
            raise ApiError(400, "unknown filter column: %s" % column)
        value = values[0]
        if comp in ("less", "greater"):
            num = _num(value)
            if num is None:
                raise ApiError(400, "filter value for %s must be numeric" % key)
            value = num
        filters.append((columns.index(column), comp, value))
    return filters


def _stored_num(conv, raw):
    if isinstance(conv, (int, float)) and not isinstance(conv, bool):
        return float(conv)
    return _num(raw)


def apply_filters(ds, filters, start):
    rows, rownums = ds["rows"], ds["rownums"]
    if not filters:
        return list(zip(rownums, rows))
    raws = ds.get("raw")
    deadline = start + QUERY_TIMEOUT
    out = []
    for n, (rowid, r) in enumerate(zip(rownums, rows)):
        if n % 1024 == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "query timed out")
        raw = raws[n] if raws is not None else None
        ok = True
        for ci, comp, value in filters:
            conv = r[ci] if ci < len(r) else ""
            if raw is not None and ci < len(raw):
                rv = raw[ci]
            else:
                rv = conv if isinstance(conv, str) else str(conv)
            if comp == "exact":
                ok = rv == value
            elif comp == "contains":
                ok = value in rv
            else:
                sv = _stored_num(conv, rv)
                if sv is None:
                    ok = False
                elif comp == "less":
                    ok = sv < value
                else:
                    ok = sv > value
            if not ok:
                break
        if ok:
            out.append((rowid, r))
    return out


def query_dataset(ds_id, params, start):
    params = params or {}
    for name in CONTROL_PARAMS:
        if name in params and len(params[name]) > 1:
            raise ApiError(400, "parameter %s may only be given once" % name)
    p = {name: params[name][0] for name in CONTROL_PARAMS if name in params}

    size = ROW_LIMIT
    if "_size" in p:
        v = p["_size"]
        if not DIGITS_RE.match(v) or int(v) <= 0:
            raise ApiError(400, "_size must be a positive integer")
        size = int(v)
    offset = 0
    if "_offset" in p:
        v = p["_offset"]
        if not DIGITS_RE.match(v):
            raise ApiError(400, "_offset must be a non-negative integer")
        offset = int(v)
    shape = p.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "_shape must be 'lists' or 'objects'")
    for name in ("_rowid", "_total"):
        if name in p and p[name] != "hide":
            raise ApiError(400, "%s only accepts the value 'hide'" % name)

    with DATASETS_LOCK:
        ds = DATASETS.get(ds_id)
    if ds is None:
        raise ApiError(404, "dataset not found")
    columns = list(ds["columns"])

    for name in ("_sort", "_sort_desc"):
        if name in p:
            v = p[name]
            if v == "":
                raise ApiError(400, "%s requires a column name" % name)
            if v not in columns:
                raise ApiError(400, "unknown sort column: %s" % v)
    sort_col, desc = None, False
    if "_sort_desc" in p:
        sort_col, desc = p["_sort_desc"], True
    elif "_sort" in p:
        sort_col = p["_sort"]

    filters = parse_filters(params, columns)
    indexed = apply_filters(ds, filters, start)
    if sort_col is not None:
        ci = columns.index(sort_col)
        # Python's sort is stable, also with reverse=True.
        indexed = sorted(indexed, key=lambda t: _sort_key(t[1][ci] if ci < len(t[1]) else None),
                         reverse=desc)
    total = len(indexed)
    page = indexed[offset:offset + size]
    return ds, columns, page, total, p


def handle_export(ds_id, params=None):
    start = time.perf_counter()
    ds, columns, page, total, p = query_dataset(ds_id, params or {}, start)
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    index = {id(r): n for n, r in enumerate(ds["rows"])}
    raws = ds.get("raw")
    for _, r in page:
        n = index.get(id(r))
        if raws is not None and n is not None:
            out = list(raws[n])
        else:
            out = [_cell_text(v) for v in r]
        if len(out) < len(columns):
            out += [""] * (len(columns) - len(out))
        writer.writerow(out[:len(columns)])
    return 200, buf.getvalue().encode("utf-8"), {
        "Content-Type": "text/csv",
        "Content-Disposition": 'attachment; filename="%s.csv"' % ds_id,
    }


def handle_dataset(ds_id, params=None):
    start = time.perf_counter()
    params = params or {}
    ds, columns, page, total, p = query_dataset(ds_id, params, start)
    shape = p.get("_shape", "lists")
    if shape == "objects":
        show_rowid = p.get("_rowid") != "hide"
        out_rows = []
        for rowid, r in page:
            obj = {}
            if show_rowid:
                obj["rowid"] = rowid
            for i, c in enumerate(columns):
                if c not in obj:
                    obj[c] = r[i] if i < len(r) else ""
            out_rows.append(obj)
    else:
        out_rows = [list(r) for _, r in page]

    result = {"ok": True, "columns": columns, "rows": out_rows}
    if p.get("_total") != "hide":
        result["total"] = total
    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    result["query_ms"] = round(elapsed, 3)
    return 200, result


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

    def _route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/")
        params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if path == "/convert":
            return handle_convert(params)
        m = re.match(r"^/datasets/([^/]+)/export$", path)
        if m:
            return handle_export(urllib.parse.unquote(m.group(1)), params)
        m = re.match(r"^/datasets/([^/]+)$", path)
        if m:
            return handle_dataset(urllib.parse.unquote(m.group(1)), params)
        raise ApiError(404, "route not found")

    def _send_raw(self, status, body, headers):
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _dispatch(self, fn):
        try:
            result = fn()
        except ApiError as e:
            result = (e.status, {"ok": False, "error": e.message})
        except Exception as e:  # pragma: no cover
            result = (500, {"ok": False, "error": "internal error: %s" % e})
        if len(result) == 3:
            self._send_raw(*result)
        else:
            self._send(*result)

    def do_GET(self):
        self._dispatch(self._route)

    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            total = 0
            while True:
                line = self.rfile.readline()
                try:
                    n = int(line.split(b";")[0].strip(), 16)
                except ValueError:
                    raise ApiError(400, "malformed chunked body")
                if n == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass
                    break
                total += n
                if total > MAX_BYTES:
                    self.close_connection = True
                    raise ApiError(400, "uploaded file too large")
                chunks.append(self.rfile.read(n))
                self.rfile.readline()
            return b"".join(chunks)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            raise ApiError(400, "invalid Content-Length")
        if length < 0:
            self.close_connection = True
            raise ApiError(400, "invalid Content-Length")
        if length > MAX_BYTES + 1024 * 1024:
            self.close_connection = True
            raise ApiError(400, "uploaded file too large")
        return self.rfile.read(length) if length else b""

    def _post(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/")
        if path != "/upload":
            try:
                self._read_body()
            except ApiError:
                pass
            raise ApiError(405, "method not allowed")
        params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        body = self._read_body()
        return handle_upload(self.headers, body, params)

    def do_POST(self):
        self._dispatch(self._post)

    do_HEAD = do_GET

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _not_allowed(self):
        self._send(405, {"ok": False, "error": "method not allowed"})

    do_PUT = do_DELETE = do_PATCH = _not_allowed


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command")
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    global CACHE_ENABLED
    raw = os.environ.get("CACHE_ENABLED")
    if raw is not None:
        try:
            CACHE_ENABLED = parse_bool_env("CACHE_ENABLED", raw)
        except ValueError as e:
            print("datagate: %s" % e, file=sys.stderr, flush=True)
            return 2
    args = parser.parse_args(argv)
    if args.command != "start":
        parser.print_help()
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
