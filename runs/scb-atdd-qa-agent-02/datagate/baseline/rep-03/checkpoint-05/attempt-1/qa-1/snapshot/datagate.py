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
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

_INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
_DEC_RE = re.compile(r"^[+-]?((0|[1-9]\d*)\.\d+|\.\d+|(0|[1-9]\d*)(\.\d+)?[eE][+-]?\d+)$")

_DATASETS = {}
_LOCK = threading.Lock()
CACHE_ENABLED = True

_TRUE_VALUES = ("1", "true", "yes", "on")
_FALSE_VALUES = ("0", "false", "no", "off")


def parse_bool_env(name, value):
    low = value.lower()
    if low in _TRUE_VALUES:
        return True
    if low in _FALSE_VALUES:
        return False
    raise ValueError("Invalid value for %s: %r (expected one of %s)"
                     % (name, value, ", ".join(_TRUE_VALUES + _FALSE_VALUES)))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- helpers

def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def validate_url(source):
    if not source or not source.strip():
        raise ApiError(400, "Invalid URL")
    try:
        parsed = urllib.parse.urlsplit(source)
        _ = parsed.port  # raises on invalid port
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ApiError(400, "Invalid URL: only absolute http(s) URLs are supported")
    if any(c.isspace() for c in source):
        raise ApiError(400, "Invalid URL")


def validate_charset(charset):
    if charset is None:
        return None
    name = charset.strip()
    if not name or not re.match(r"^[A-Za-z0-9._:\-]+$", name):
        raise ApiError(400, "Malformed charset: %r" % charset)
    try:
        info = codecs.lookup(name)
    except LookupError:
        raise ApiError(400, "Unsupported charset: %r" % charset)
    # Reject non-text codecs (e.g. base64, rot13, zlib).
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported charset: %r" % charset)
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "Source unreachable: %s" % getattr(e, "reason", e))
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, "Source unreachable: %s" % e)
    if len(data) > MAX_BYTES:
        raise ApiError(400, "Source too large")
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
    # UTF-16 without BOM: many NUL bytes in alternating positions.
    if len(data) >= 4 and data.count(b"\x00") >= len(data) // 4:
        even = data[0::2].count(b"\x00")
        odd = data[1::2].count(b"\x00")
        enc = None
        if odd > even * 3:
            enc = "utf-16-le"
        elif even > odd * 3:
            enc = "utf-16-be"
        if enc:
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
    if charset:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, "Content cannot be decoded with charset %r" % charset)
        if text.startswith("\ufeff"):
            text = text[1:]
        return text
    return detect_and_decode(data)


def looks_non_tabular(text, ctype):
    stripped = text.strip()
    if not stripped:
        return True
    if "\x00" in text:
        return True
    # Control characters other than whitespace => binary content.
    sample = text[:8192]
    bad = sum(1 for c in sample if ord(c) < 32 and c not in "\t\r\n\f\v")
    if bad > max(1, len(sample) // 100):
        return True
    low = stripped[:200].lower()
    if low.startswith("<!doctype") or low.startswith("<html") or low.startswith("<?xml"):
        return True
    if stripped[0] in "{[":
        try:
            obj = json.loads(stripped)
            if isinstance(obj, (dict, list)):
                return True
        except ValueError:
            pass
    ct = ctype.lower()
    if "text/html" in ct or "application/json" in ct or ct.startswith("image/"):
        return True
    return False


def _parse(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    try:
        for row in reader:
            if not row or all(not c.strip() for c in row):
                continue
            rows.append(row)
    except csv.Error:
        return None
    return rows


def infer_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:50]
    sample = "\n".join(lines)
    best = None
    best_score = None
    for idx, d in enumerate(CANDIDATE_DELIMITERS):
        rows = _parse(sample, d)
        if not rows:
            continue
        counts = [len(r) for r in rows]
        header = counts[0]
        if header < 2:
            continue
        consistent = sum(1 for c in counts if c == header) / float(len(counts))
        score = (consistent, header, -idx)
        if best_score is None or score > best_score:
            best_score = score
            best = d
    return best or ","


def convert_value(v):
    s = v.strip()
    if _INT_RE.match(s):
        try:
            return int(s)
        except ValueError:
            return v
    if _DEC_RE.match(s):
        try:
            f = float(s)
        except ValueError:
            return v
        if f != f or f in (float("inf"), float("-inf")):
            return v
        return f
    return v


def parse_csv(text):
    if text.startswith("\ufeff"):
        text = text[1:]
    delimiter = infer_delimiter(text)
    rows = _parse(text, delimiter)
    if rows is None:
        raise ApiError(400, "Content is not valid tabular data")
    if len(rows) < 2:
        raise ApiError(400, "Content is not tabular: need a header row and at least one data row")
    columns = list(rows[0])
    width = len(columns)
    out = []
    raw = []
    for r in rows[1:]:
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width]
        raw.append(list(r))
        out.append([convert_value(c) for c in r])
    return columns, out, raw


OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"


def detect_format(data):
    if data.startswith(OLE_MAGIC):
        return "xls"
    if data.startswith(ZIP_MAGIC) or data.startswith(b"PK\x05\x06"):
        try:
            import zipfile
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = zf.namelist()
        except Exception:
            raise ApiError(400, "Unsupported format: unreadable archive")
        if any(n.startswith("xl/") for n in names):
            return "xlsx"
        raise ApiError(400, "Unsupported format")
    # Other well-known binary formats are not supported.
    for magic in (b"%PDF", b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"\x1f\x8b",
                  b"BZh", b"7z\xbc\xaf", b"Rar!", b"SQLite format"):
        if data.startswith(magic):
            raise ApiError(400, "Unsupported format")
    return "csv"


def _cell_value(v):
    """Return (converted, raw_string) for a spreadsheet cell."""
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
        if v.time() == datetime.time(0, 0):
            s = v.date().isoformat()
        else:
            s = v.isoformat()
        return s, s
    if isinstance(v, (datetime.date, datetime.time)):
        s = v.isoformat()
        return s, s
    s = str(v)
    return convert_value(s), s


def _sheet_rows_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "Spreadsheet support unavailable")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ApiError(400, "Content is not a readable spreadsheet")
    try:
        sheets = wb.worksheets
        if not sheets:
            raise ApiError(400, "Spreadsheet has no worksheets")
        ws = sheets[0]
        try:
            return [list(r) for r in ws.iter_rows(values_only=True)]
        except Exception:
            raise ApiError(400, "Content is not a readable spreadsheet")
    finally:
        try:
            wb.close()
        except Exception:
            pass


def _sheet_rows_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ApiError(400, "Spreadsheet support unavailable")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except Exception:
        raise ApiError(400, "Content is not a readable spreadsheet")
    try:
        if book.nsheets < 1:
            raise ApiError(400, "Spreadsheet has no worksheets")
        sh = book.sheet_by_index(0)
        out = []
        for r in range(sh.nrows):
            row = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                t = cell.ctype
                if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    row.append(None)
                elif t == xlrd.XL_CELL_BOOLEAN:
                    row.append(bool(cell.value))
                elif t == xlrd.XL_CELL_ERROR:
                    row.append(xlrd.error_text_from_code.get(cell.value, "#ERR"))
                elif t == xlrd.XL_CELL_DATE:
                    try:
                        row.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode))
                    except Exception:
                        row.append(cell.value)
                else:
                    row.append(cell.value)
            out.append(row)
        return out
    finally:
        try:
            book.release_resources()
        except Exception:
            pass


def parse_spreadsheet(data, fmt):
    cells = _sheet_rows_xlsx(data) if fmt == "xlsx" else _sheet_rows_xls(data)
    rows = [r for r in cells
            if r and any(v is not None and str(v).strip() != "" for v in r)]
    if len(rows) < 2:
        raise ApiError(400, "Content is not tabular: need a header row and at least one data row")
    width = 0
    for r in rows:
        for i in range(len(r) - 1, -1, -1):
            v = r[i]
            if v is not None and str(v).strip() != "":
                width = max(width, i + 1)
                break
    columns = [_cell_value(v)[1] for v in (list(rows[0]) + [None] * width)[:width]]
    out, raw = [], []
    for r in rows[1:]:
        r = (list(r) + [None] * width)[:width]
        pairs = [_cell_value(v) for v in r]
        out.append([p[0] for p in pairs])
        raw.append([p[1] for p in pairs])
    return columns, out, raw


def ingest(data, ctype, charset):
    fmt = detect_format(data)
    if fmt in ("xls", "xlsx"):
        return parse_spreadsheet(data, fmt)
    # charset is validated only for text (CSV) sources.
    charset = validate_charset(charset) if charset is not None else None
    text = decode(data, charset)
    if looks_non_tabular(text, ctype):
        raise ApiError(400, "Content is not tabular")
    return parse_csv(text)


def store(did, source, parsed, cache_key=None):
    columns, rows, raw = parsed
    with _LOCK:
        _DATASETS[did] = {"source": source, "columns": columns, "rows": rows,
                          "raw": raw, "cache_key": cache_key}
    return {"ok": True, "endpoint": "/datasets/%s" % did}


def do_convert(params, pairs=None):
    if pairs is not None:
        if sum(1 for k, _ in pairs if k == "force") > 1:
            raise ApiError(400, "Parameter force may only be given once")
        if any(k == "force" and v != "" for k, v in pairs):
            raise ApiError(400, "Parameter force is a presence flag and takes no value")
    elif params.get("force") not in (None, ""):
        raise ApiError(400, "Parameter force is a presence flag and takes no value")
    force = "force" in params
    source = params.get("source")
    if source is None or source == "":
        raise ApiError(400, "Missing required parameter: source")
    validate_url(source)
    charset = params.get("charset") if "charset" in params else None
    did = dataset_id(source)
    cache_key = (source, charset)
    if CACHE_ENABLED and not force:
        with _LOCK:
            ds = _DATASETS.get(did)
        if ds is not None and ds.get("cache_key") == cache_key:
            return {"ok": True, "endpoint": "/datasets/%s" % did}
    try:
        data, ctype = fetch(source)
    except ApiError:
        # Keep earlier precedence: an invalid charset is reported as 400
        # even when the source cannot be fetched.
        if charset is not None:
            validate_charset(charset)
        raise
    return store(did, source, ingest(data, ctype, charset), cache_key)


def parse_multipart(ctype_header, body):
    """Return dict name -> (filename, bytes, part_content_type)."""
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ctype_header, re.I)
    if not m:
        raise ApiError(400, "Malformed multipart body: missing boundary")
    boundary = (m.group(1) or m.group(2)).encode("latin-1")
    delim = b"--" + boundary
    if delim not in body:
        raise ApiError(400, "Malformed multipart body")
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
            raise ApiError(400, "Malformed multipart body")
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
            raise ApiError(400, "Malformed multipart part")
        head = seg[:sep].decode("utf-8", "replace")
        content = seg[sep + sl:]
        headers = {}
        for line in re.split(r"\r?\n", head):
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        disp = headers.get("content-disposition", "")
        if not disp.lower().startswith("form-data"):
            raise ApiError(400, "Malformed multipart part")
        nm = re.search(r'(?:^|;)\s*name="([^"]*)"', disp) or \
            re.search(r'(?:^|;)\s*name=([^;\s]+)', disp)
        if not nm:
            raise ApiError(400, "Malformed multipart part: missing name")
        fn = re.search(r'filename="([^"]*)"', disp)
        fields.setdefault(nm.group(1), (fn.group(1) if fn else None, content,
                                        headers.get("content-type", "")))
    if not closed:
        raise ApiError(400, "Malformed multipart body")
    return fields


def do_upload(ctype_header, body, params):
    if not ctype_header.lower().split(";")[0].strip() == "multipart/form-data":
        raise ApiError(415, "Unsupported media type: expected multipart/form-data")
    fields = parse_multipart(ctype_header, body)
    part = fields.get("file") or fields.get("attachment")
    if part is None:
        raise ApiError(400, "Missing file field: expected 'file' or 'attachment'")
    filename, data, part_ctype = part
    charset = params.get("charset")
    if charset is None and "charset" in fields and fields["charset"][0] is None:
        charset = fields["charset"][1].decode("utf-8", "replace")
    if not data:
        raise ApiError(400, "Uploaded file is empty")
    did = "u" + hashlib.sha256(data).hexdigest()[:15]
    return store(did, "upload:%s" % (filename or ""), ingest(data, part_ctype, charset))


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_UINT_RE = re.compile(r"^[0-9]+$")
COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 10.0  # seconds


def _to_float(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        f = float(str(v).strip())
    except (ValueError, TypeError):
        return None
    if f != f:
        return None
    return f


def parse_filters(pairs, columns):
    """Return a list of (column_index, comparator, target) from query pairs."""
    filters = []
    seen = set()
    for k, v in pairs:
        if k.startswith("_") or "__" not in k:
            continue
        if k in seen:
            raise ApiError(400, "Duplicate filter: %s" % k)
        seen.add(k)
        col, comp = k.rsplit("__", 1)
        if comp not in COMPARATORS:
            raise ApiError(400, "Invalid comparator %r: must be one of %s"
                           % (comp, ", ".join(COMPARATORS)))
        if col not in columns:
            raise ApiError(400, "Unknown filter column: %r" % col)
        target = v
        if comp in ("less", "greater"):
            target = _to_float(v)
            if target is None:
                raise ApiError(400, "Invalid filter value for %s: %r is not numeric" % (k, v))
        filters.append((columns.index(col), comp, target))
    return filters


def _match(raw_row, conv_row, filters):
    for idx, comp, target in filters:
        sv = raw_row[idx]
        if comp == "exact":
            if sv != target:
                return False
        elif comp == "contains":
            if target not in sv:
                return False
        else:
            n = _to_float(conv_row[idx])
            if n is None:
                return False
            if comp == "less":
                if not n < target:
                    return False
            elif not n > target:
                return False
    return True


def _sort_key(index):
    def key(item):
        v = item[1][index]
        if isinstance(v, (int, float)):
            return (1, v, "")
        if v == "":
            return (0, 0, "")
        return (2, 0, v)
    return key


def do_dataset(did, params, pairs=None, export=False):
    start = time.perf_counter()
    if pairs is not None:
        seen = set()
        for k, _ in pairs:
            if k in CONTROL_PARAMS:
                if k in seen:
                    raise ApiError(400, "Parameter %s may only be given once" % k)
                seen.add(k)
    with _LOCK:
        ds = _DATASETS.get(did)
    if ds is None:
        raise ApiError(404, "Dataset not found")

    size = DEFAULT_LIMIT
    if "_size" in params:
        v = params["_size"].strip()
        if not _UINT_RE.match(v) or int(v) <= 0:
            raise ApiError(400, "Invalid _size: must be a positive integer")
        size = int(v)
    elif "limit" in params:
        try:
            size = int(params["limit"])
            if size < 0:
                raise ValueError
        except ValueError:
            raise ApiError(400, "Invalid limit")

    offset = 0
    if "_offset" in params:
        v = params["_offset"].strip()
        if not _UINT_RE.match(v):
            raise ApiError(400, "Invalid _offset: must be a non-negative integer")
        offset = int(v)

    shape = params.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "Invalid _shape: must be 'lists' or 'objects'")

    for toggle in ("_rowid", "_total"):
        if toggle in params and params[toggle] != "hide":
            raise ApiError(400, "Invalid %s: only 'hide' is supported" % toggle)
    hide_rowid = params.get("_rowid") == "hide"
    hide_total = params.get("_total") == "hide"

    columns = list(ds["columns"])
    sort_col = None
    descending = False
    for name, desc in (("_sort", False), ("_sort_desc", True)):
        if name in params:
            col = params[name]
            if col == "":
                raise ApiError(400, "Invalid %s: column name required" % name)
            if col not in columns:
                raise ApiError(400, "Invalid %s: unknown column %r" % (name, col))
            sort_col, descending = col, desc  # _sort_desc processed last, wins

    # rowid is the 1-based source-file row number: the header is row 1,
    # so the first data row is rowid 2.
    filters = parse_filters(pairs if pairs is not None else list(params.items()), columns)
    if filters:
        raw_rows = ds.get("raw") or [[str(c) for c in r] for r in ds["rows"]]
        deadline = start + QUERY_TIMEOUT
        items = []
        for i, (raw_row, row) in enumerate(zip(raw_rows, ds["rows"])):
            if (i & 1023) == 0 and time.perf_counter() > deadline:
                raise ApiError(400, "Query timed out")
            if _match(raw_row, row, filters):
                items.append((i + 2, row))
    else:
        items = list(enumerate(ds["rows"], start=2))
    if sort_col is not None:
        items.sort(key=_sort_key(columns.index(sort_col)), reverse=descending)
    if time.perf_counter() > start + QUERY_TIMEOUT:
        raise ApiError(400, "Query timed out")
    total = len(items)
    page = items[offset:offset + size]

    if export:
        raw_rows = ds.get("raw") or [[str(c) for c in r] for r in ds["rows"]]
        buf = io.StringIO(newline="")
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(columns)
        for rowid, _ in page:
            w.writerow(raw_rows[rowid - 2])
        return buf.getvalue().encode("utf-8")

    if shape == "objects":
        rows = []
        for rowid, row in page:
            obj = {}
            if not hide_rowid:
                obj["rowid"] = rowid
            for c, v in zip(columns, row):
                obj.setdefault(c, v)
            rows.append(obj)
    else:
        rows = [list(r) for _, r in page]

    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    result = {"ok": True, "columns": columns, "rows": rows}
    if not hide_total:
        result["total"] = total
    result["query_ms"] = round(elapsed, 3)
    return result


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

    def _error(self, status, msg):
        self._send(status, {"ok": False, "error": msg})

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if len(path) > 1:
                path = path.rstrip("/")
            params = {}
            pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            for k, v in pairs:
                params.setdefault(k, v)
            if path == "/convert":
                self._send(200, do_convert(params, pairs))
                return
            if path == "/upload":
                self._error(405, "Method not allowed")
                return
            m = re.match(r"^/datasets/([^/]+)/export$", path)
            if m:
                did = urllib.parse.unquote(m.group(1))
                body = do_dataset(did, params, pairs, export=True)
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Disposition",
                                 'attachment; filename="%s.csv"' % did)
                self.send_header("Content-Length", str(len(body)))
                self._cors()
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
                return
            m = re.match(r"^/datasets/([^/]+)$", path)
            if m:
                self._send(200, do_dataset(urllib.parse.unquote(m.group(1)), params, pairs))
                return
            self._error(404, "Not found")
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self._error(500, "Internal error: %s" % e)

    do_HEAD = do_GET

    def do_POST(self):
        p = urllib.parse.urlsplit(self.path)
        path = p.path.rstrip("/") if len(p.path) > 1 else p.path
        if path != "/upload":
            return self._not_allowed()
        try:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                body = self._read_chunked()
            else:
                if length > MAX_BYTES:
                    raise ApiError(400, "Upload too large")
                body = self.rfile.read(length) if length > 0 else b""
            params = {}
            for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True):
                params.setdefault(k, v)
            self._send(200, do_upload(self.headers.get("Content-Type", "") or "", body, params))
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover
            self._error(500, "Internal error: %s" % e)

    def _read_chunked(self):
        out = []
        while True:
            line = self.rfile.readline().strip()
            n = int(line.split(b";")[0], 16) if line else 0
            if n == 0:
                self.rfile.readline()
                break
            out.append(self.rfile.read(n))
            self.rfile.readline()
        return b"".join(out)

    def _not_allowed(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self._error(405 if self._known_route() else 404, "Method not allowed")

    def _known_route(self):
        p = urllib.parse.urlsplit(self.path).path.rstrip("/")
        return (p in ("/convert", "/upload")
                or re.match(r"^/datasets/[^/]+(/export)?$", p) is not None)

    do_PUT = do_DELETE = do_PATCH = _not_allowed


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command")
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    start.add_argument("--query-timeout", type=float, default=None,
                       help="query time limit in seconds")
    args = parser.parse_args(argv)
    global CACHE_ENABLED
    raw_cache = os.environ.get("CACHE_ENABLED")
    if raw_cache is not None:
        try:
            CACHE_ENABLED = parse_bool_env("CACHE_ENABLED", raw_cache)
        except ValueError as e:
            print("datagate: %s" % e, file=sys.stderr, flush=True)
            return 2
    global QUERY_TIMEOUT
    if getattr(args, "query_timeout", None):
        QUERY_TIMEOUT = args.query_timeout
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
