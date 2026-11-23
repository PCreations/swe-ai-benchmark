"""datagate: ingest remote CSV files and serve them as JSON datasets."""

import argparse
import codecs
import csv
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import zipfile
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROW_LIMIT = 100
FETCH_TIMEOUT = 15
MAX_BYTES = 50 * 1024 * 1024
CANDIDATE_DELIMITERS = (",", ";", "\t", "|")

_INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
_DEC_RE = re.compile(r"^[+-]?(\d+\.\d+|\.\d+|\d+\.)([eE][+-]?\d+)?$|^[+-]?\d+[eE][+-]?\d+$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- storage

_ID_RE = re.compile(r"\A[0-9a-f]{1,64}\Z")


class Store:
    """Datasets kept in memory and persisted as JSON files in a directory."""

    def __init__(self, directory=None):
        self._lock = threading.Lock()
        self._datasets = {}
        self._dir = directory
        if directory is not None:
            os.makedirs(directory, exist_ok=True)

    def _path(self, ds_id):
        return os.path.join(self._dir, f"{ds_id}.json")

    def put(self, ds_id, columns, rows, texts, meta=None):
        with self._lock:
            self._datasets[ds_id] = (columns, rows, texts, meta)
            if self._dir is None or not _ID_RE.match(ds_id):
                return
            path = self._path(ds_id)
            tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"columns": columns, "rows": rows, "texts": texts,
                               "meta": meta},
                              fh, ensure_ascii=False)
                os.replace(tmp, path)
            except OSError:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def get(self, ds_id):
        with self._lock:
            entry = self._datasets.get(ds_id)
            if entry is not None or self._dir is None or not _ID_RE.match(ds_id):
                return entry
            try:
                with open(self._path(ds_id), encoding="utf-8") as fh:
                    doc = json.load(fh)
                meta = doc.get("meta")
                if meta is not None and not isinstance(meta, dict):
                    meta = None
                entry = (doc["columns"], doc["rows"], doc["texts"], meta)
            except (OSError, ValueError, KeyError, TypeError):
                return None
            self._datasets[ds_id] = entry
            return entry


def dataset_id(source):
    """Deterministic id derived from the source URL only.

    The same URL always maps to the same endpoint (also across restarts);
    a re-ingestion replaces the data behind that endpoint.
    """
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def refresh_dataset_id(source, content):
    """Id of the snapshot endpoint returned by a forced refresh."""
    digest = hashlib.sha256(b"refresh\x00" + source.encode("utf-8") + b"\x00"
                            + content)
    return digest.hexdigest()[:16]


def upload_dataset_id(content):
    return hashlib.sha256(b"upload\x00" + content).hexdigest()[:16]


# ---------------------------------------------------------------- fetching

def validate_source(source):
    if source is None:
        raise ApiError(400, "missing required parameter 'source'")
    source = source.strip()
    if not source:
        raise ApiError(400, "missing required parameter 'source'")
    try:
        parts = urllib.parse.urlsplit(source)
        port = parts.port  # may raise ValueError
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ApiError(400, "invalid source URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")
    del port
    return source


def validate_charset(charset):
    if charset is None:
        return None
    name = charset.strip()
    if not name or not re.fullmatch(r"[A-Za-z0-9._:\-]+", name):
        raise ApiError(400, f"malformed charset '{charset}'")
    try:
        info = codecs.lookup(name)
    except LookupError:
        raise ApiError(400, f"unsupported charset '{charset}'")
    # Only text encodings are acceptable.
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, f"unsupported charset '{charset}'")
    return info.name


def fetch(source):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, f"remote server returned HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, f"source unreachable: {getattr(e, 'reason', e)}")
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, f"source unreachable: {e}")
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source file too large")
    return data


# ---------------------------------------------------------------- decoding

def decode(data, charset):
    if charset is not None:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, f"content cannot be decoded as '{charset}'")
        return text.lstrip("﻿")
    if data.startswith(codecs.BOM_UTF8):
        try:
            return data[len(codecs.BOM_UTF8):].decode("utf-8")
        except UnicodeDecodeError:
            raise ApiError(400, "content is not valid text")
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        try:
            return data.decode("utf-16").lstrip("﻿")
        except UnicodeDecodeError:
            raise ApiError(400, "content is not valid text")
    if b"\x00" in data:
        raise ApiError(400, "content is not tabular text")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def looks_binary(text):
    if "\x00" in text:
        return True
    if not text:
        return False
    bad = sum(1 for c in text if ord(c) < 32 and c not in "\r\n\t\f\v")
    return bad / len(text) > 0.01


# ---------------------------------------------------------------- parsing

def _read(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    for row in reader:
        if not row or all(not cell.strip() for cell in row):
            continue
        rows.append(row)
    return rows


def infer_delimiter(text):
    lines = [ln for ln in text.splitlines() if ln.strip()][:50]
    sample = "\n".join(lines)
    best = None
    best_score = None
    for index, delim in enumerate(CANDIDATE_DELIMITERS):
        try:
            rows = _read(sample, delim)
        except csv.Error:
            continue
        if not rows:
            continue
        width = len(rows[0])
        if width < 2:
            continue
        consistent = sum(1 for r in rows if len(r) == width)
        score = (consistent / len(rows), width, -index)
        if best_score is None or score > best_score:
            best, best_score = delim, score
    return best or ","


def convert_value(value):
    v = value.strip()
    if _INT_RE.match(v):
        return int(v)
    if _DEC_RE.match(v):
        try:
            f = float(v)
        except ValueError:
            return value
        if f != f or f in (float("inf"), float("-inf")):
            return value
        return f
    return value


def parse_csv(text):
    if looks_binary(text):
        raise ApiError(400, "content is not tabular text")
    text = text.lstrip("﻿")
    if not text.strip():
        raise ApiError(400, "content is empty")
    delimiter = infer_delimiter(text)
    try:
        rows = _read(text, delimiter)
    except csv.Error as e:
        raise ApiError(400, f"content is not valid CSV: {e}")
    if len(rows) < 2:
        raise ApiError(400, "content needs a header row and at least one data row")
    columns = list(rows[0])
    width = len(columns)
    data = []
    texts = []
    for row in rows[1:]:
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        converted = [convert_value(cell) for cell in row]
        data.append(converted)
        # Textual form of each stored value, used by string comparators.
        texts.append([c if isinstance(c, str) else cell.strip()
                      for cell, c in zip(row, converted)])
    return columns, data, texts


# ---------------------------------------------------------------- spreadsheets

XLSX_MAGIC = b"PK\x03\x04"
XLS_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _cell_value(value):
    """Normalize a spreadsheet cell to (stored value, textual form)."""
    if value is None:
        return "", ""
    if isinstance(value, bool):
        text = "TRUE" if value else "FALSE"
        return text, text
    if isinstance(value, int):
        return value, str(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value), str(value)
        if value.is_integer() and abs(value) < 2 ** 53:
            return int(value), str(int(value))
        return value, repr(value)
    if hasattr(value, "isoformat"):
        text = value.isoformat()
        return text, text
    text = str(value)
    return text, text


def _table_from_cells(raw_rows):
    rows = []
    for row in raw_rows:
        cells = list(row)
        if all(c is None or (isinstance(c, str) and not c.strip()) for c in cells):
            continue
        rows.append(cells)
    if len(rows) < 2:
        raise ApiError(400, "first worksheet needs a header row and at least one data row")
    header = [_cell_value(c)[1] for c in rows[0]]
    while header and not header[-1].strip():
        header.pop()
    if not header:
        raise ApiError(400, "first worksheet has no header row")
    width = len(header)
    data, texts = [], []
    for row in rows[1:]:
        row = (row + [None] * width)[:width]
        pairs = [_cell_value(c) for c in row]
        data.append([v for v, _ in pairs])
        texts.append([t for _, t in pairs])
    if not data:
        raise ApiError(400, "first worksheet needs a header row and at least one data row")
    return header, data, texts


def parse_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xlsx support is not available")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ApiError(400, "unsupported or corrupt spreadsheet")
    try:
        if not wb.worksheets:
            raise ApiError(400, "spreadsheet has no worksheet")
        ws = wb.worksheets[0]
        try:
            raw = [list(r) for r in ws.iter_rows(values_only=True)]
        except ApiError:
            raise
        except Exception:
            raise ApiError(400, "unsupported or corrupt spreadsheet")
    finally:
        try:
            wb.close()
        except Exception:
            pass
    return _table_from_cells(raw)


def parse_xls(data):
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ApiError(400, "xls support is not available")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
        if book.nsheets < 1:
            raise ApiError(400, "spreadsheet has no worksheet")
        sheet = book.sheet_by_index(0)
        raw = []
        for r in range(sheet.nrows):
            row = []
            for c in range(sheet.ncols):
                cell = sheet.cell(r, c)
                ctype = cell.ctype
                if ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    row.append(None)
                elif ctype == xlrd.XL_CELL_BOOLEAN:
                    row.append(bool(cell.value))
                elif ctype == xlrd.XL_CELL_ERROR:
                    row.append(None)
                elif ctype == xlrd.XL_CELL_DATE:
                    try:
                        row.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode))
                    except Exception:
                        row.append(cell.value)
                else:
                    row.append(cell.value)
            raw.append(row)
    except ApiError:
        raise
    except Exception:
        raise ApiError(400, "unsupported or corrupt spreadsheet")
    return _table_from_cells(raw)


def source_filetype(data):
    if data.startswith(XLSX_MAGIC) or data.startswith(XLS_MAGIC):
        return "excel"
    return "csv"


def _column_type(values):
    kinds = set()
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return "text"
        kinds.add("integer" if isinstance(v, int) else "float")
    if not kinds:
        return "text"
    if len(kinds) == 1:
        return kinds.pop()
    return "number"


def enrichment(filetype, columns, rows, texts):
    """Compute dataset metadata for an enriched dataset."""
    summary = {"filetype": filetype, "row_count": len(rows),
               "column_count": len(columns)}
    meta = {"dataset_summary": summary}
    if filetype != "csv":
        return meta
    details = {}
    for i, name in enumerate(columns):
        present = []
        distinct = set()
        missing = 0
        for row, text in zip(rows, texts):
            value = row[i]
            if isinstance(value, str) and not value.strip():
                missing += 1
                continue
            present.append(value)
            distinct.add(text[i] if isinstance(value, str) else (type(value).__name__, value))
        details[name] = {"type": _column_type(present),
                         "distinct_count": len(distinct),
                         "missing_count": missing}
    meta["column_details"] = details
    return meta


def ingest(data, charset=None):
    """Parse raw source bytes (CSV, xls or xlsx) into (columns, rows, texts)."""
    if data.startswith(XLSX_MAGIC):
        if not zipfile.is_zipfile(io.BytesIO(data)):
            raise ApiError(400, "unsupported file format")
        return parse_xlsx(data)
    if data.startswith(XLS_MAGIC):
        return parse_xls(data)
    # charset applies only to text CSV sources.
    return parse_csv(decode(data, validate_charset(charset)))


# ---------------------------------------------------------------- query controls

CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_UINT_RE = re.compile(r"\A[0-9]+\Z")


def _sort_key(value):
    # Numbers sort before text; within each group, natural ordering.
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    return (1, 0, str(value))


def parse_controls(params, columns):
    for name in CONTROL_PARAMS:
        if len(params.get(name, [])) > 1:
            raise ApiError(400, f"parameter '{name}' must not be repeated")

    def single(name):
        values = params.get(name)
        return values[0] if values else None

    size = ROW_LIMIT
    raw = single("_size")
    if raw is not None:
        if not _UINT_RE.match(raw) or int(raw) <= 0:
            raise ApiError(400, "'_size' must be a positive integer")
        size = int(raw)

    offset = 0
    raw = single("_offset")
    if raw is not None:
        if not _UINT_RE.match(raw):
            raise ApiError(400, "'_offset' must be a non-negative integer")
        offset = int(raw)

    shape = single("_shape")
    if shape is None:
        shape = "lists"
    elif shape not in ("lists", "objects"):
        raise ApiError(400, "'_shape' must be 'lists' or 'objects'")

    for name in ("_sort", "_sort_desc"):
        value = single(name)
        if value is not None and value not in columns:
            raise ApiError(400, f"'{name}': unknown column '{value}'")
    sort_col, sort_desc = None, False
    if single("_sort_desc") is not None:
        sort_col, sort_desc = single("_sort_desc"), True
    elif single("_sort") is not None:
        sort_col = single("_sort")

    hidden = {}
    for name in ("_rowid", "_total"):
        value = single(name)
        if value is not None and value != "hide":
            raise ApiError(400, f"'{name}' only accepts the value 'hide'")
        hidden[name] = value == "hide"

    return {
        "size": size,
        "offset": offset,
        "shape": shape,
        "sort_col": sort_col,
        "sort_desc": sort_desc,
        "hide_rowid": hidden["_rowid"],
        "hide_total": hidden["_total"],
    }


# ---------------------------------------------------------------- filters

COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 10.0  # seconds


def _to_float(text):
    try:
        f = float(text)
    except (TypeError, ValueError):
        return None
    if f != f:
        return None
    return f


def parse_filters(params, columns):
    """Return a list of (column_index, comparator, value) filters."""
    filters = []
    for key, values in params.items():
        if key.startswith("_") or "__" not in key:
            continue
        column, comparator = key.rsplit("__", 1)
        if len(values) > 1:
            raise ApiError(400, f"filter '{key}' must not be repeated")
        if comparator not in COMPARATORS:
            raise ApiError(400, f"invalid comparator '{comparator}' in filter '{key}'; "
                                f"expected one of {', '.join(COMPARATORS)}")
        if column not in columns:
            raise ApiError(400, f"filter '{key}': unknown column '{column}'")
        value = values[0]
        if comparator in ("less", "greater"):
            number = _to_float(value)
            if number is None:
                raise ApiError(400, f"filter '{key}': value '{value}' is not numeric")
            value = number
        filters.append((columns.index(column), comparator, value))
    return filters


def _matches(text, comparator, target):
    if comparator == "exact":
        return text == target
    if comparator == "contains":
        return target in text
    number = _to_float(text)
    if number is None:
        return False
    if comparator == "less":
        return number < target
    return number > target


def apply_filters(indexed, texts, filters, deadline):
    if not filters:
        return indexed
    result = []
    for n, item in enumerate(indexed):
        if n % 1024 == 0 and time.monotonic() > deadline:
            raise ApiError(400, "query timed out")
        row_texts = texts[item[0] - 2]
        if all(_matches(row_texts[col], comp, target) for col, comp, target in filters):
            result.append(item)
    return result


# ---------------------------------------------------------------- multipart

UPLOAD_FIELDS = ("file", "attachment")


def _header_params(value):
    """Split 'type; a=b; c="d"' into (type, {a: b, c: d})."""
    parts = []
    buf, quoted, i = "", False, 0
    while i < len(value):
        ch = value[i]
        if ch == '"':
            quoted = not quoted
        elif ch == "\\" and quoted and i + 1 < len(value):
            buf += ch + value[i + 1]
            i += 2
            continue
        if ch == ";" and not quoted:
            parts.append(buf)
            buf = ""
        else:
            buf += ch
        i += 1
    parts.append(buf)
    main = parts[0].strip().lower()
    params = {}
    for item in parts[1:]:
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] == '"':
            v = v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        params[k.strip().lower()] = v
    return main, params


def parse_multipart(body, boundary):
    """Return a dict field name -> list of content bytes. Raises ApiError(400)."""
    if not boundary or len(boundary) > 200:
        raise ApiError(400, "malformed multipart body")
    delim = b"--" + boundary.encode("latin-1")
    if not body.startswith(delim):
        idx = body.find(b"\r\n" + delim)
        if idx < 0:
            idx = body.find(b"\n" + delim)
        if idx < 0:
            raise ApiError(400, "malformed multipart body")
        body = body[body.index(delim, idx):]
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
        sep = seg.find(b"\r\n\r\n")
        sep_len = 4
        if sep < 0:
            sep = seg.find(b"\n\n")
            sep_len = 2
        if sep < 0:
            raise ApiError(400, "malformed multipart body")
        head = seg[:sep].decode("utf-8", "replace")
        content = seg[sep + sep_len:]
        if content.endswith(b"\r\n"):
            content = content[:-2]
        elif content.endswith(b"\n"):
            content = content[:-1]
        name = None
        for line in head.replace("\r\n", "\n").split("\n"):
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            if key.strip().lower() == "content-disposition":
                disp, params = _header_params(value)
                if disp != "form-data":
                    raise ApiError(400, "malformed multipart body")
                name = params.get("name")
        if name is None:
            raise ApiError(400, "malformed multipart body")
        fields.setdefault(name, []).append(content)
    if not closed:
        raise ApiError(400, "malformed multipart body")
    return fields


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")

    def _error(self, status, message):
        self._send(status, {"ok": False, "error": message})

    def _check_size(self, size, message):
        limit = self.server.config.max_source_size
        if limit is not None and size > limit:
            raise ApiError(400, f"{message} (limit is {limit} bytes)")

    def _endpoint(self, ds_id):
        path = f"/datasets/{ds_id}"
        if not self.server.config.require_tls:
            return path
        host = (self.headers.get("Host") or "").strip()
        if not host:
            addr, port = self.server.server_address[:2]
            host = f"{addr}:{port}"
        return f"https://{host}{path}"

    def _origin_allowed(self):
        allow = self.server.config.origin_allowlist
        if allow is None:
            return True, None
        referer = self.headers.get("Referer")
        if referer is None or not referer.strip():
            return False, "missing Referer header"
        try:
            host = urllib.parse.urlsplit(referer.strip()).hostname
        except ValueError:
            host = None
        if not host:
            return False, "invalid Referer header"
        host = host.lower().rstrip(".")
        for suffix in allow:
            if host == suffix or host.endswith("." + suffix):
                return True, None
        return False, f"origin '{host}' is not allowed"

    def _guard(self):
        ok, message = self._origin_allowed()
        if ok:
            return True
        if self.command not in ("GET", "HEAD", "OPTIONS"):
            self.close_connection = True
        self._error(403, message)
        return False

    def do_OPTIONS(self):
        if not self._guard():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._guard():
            return
        try:
            self._route()
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, f"internal error: {e}")

    def _not_allowed(self):
        if not self._guard():
            return
        self._drain()
        self._error(404, "route not found")

    do_PUT = do_DELETE = do_PATCH = _not_allowed

    def do_POST(self):
        if not self._guard():
            return
        try:
            path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
            if path != "/upload":
                self._drain()
                raise ApiError(404, "route not found")
            self._upload()
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - defensive
            self._error(500, f"internal error: {e}")

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                return self._read_chunked()
            return b""
        try:
            n = int(length)
        except ValueError:
            self.close_connection = True
            raise ApiError(400, "invalid Content-Length")
        if n < 0:
            self.close_connection = True
            raise ApiError(400, "invalid Content-Length")
        if n > MAX_BYTES + 1024 * 1024:
            self.close_connection = True
            raise ApiError(400, "upload too large")
        return self.rfile.read(n)

    def _read_chunked(self):
        out = bytearray()
        while True:
            line = self.rfile.readline(1024)
            try:
                size = int(line.split(b";")[0].strip(), 16)
            except ValueError:
                self.close_connection = True
                raise ApiError(400, "malformed chunked body")
            if size == 0:
                while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):
                    pass
                return bytes(out)
            out += self.rfile.read(size)
            self.rfile.readline(1024)
            if len(out) > MAX_BYTES + 1024 * 1024:
                self.close_connection = True
                raise ApiError(400, "upload too large")

    def _drain(self):
        try:
            self._read_body()
        except ApiError:
            pass

    def _upload(self):
        body = self._read_body()
        ctype, params = _header_params(self.headers.get("Content-Type") or "")
        if not ctype.startswith("multipart/"):
            raise ApiError(415, "upload must be multipart/form-data")
        if ctype != "multipart/form-data":
            raise ApiError(415, "upload must be multipart/form-data")
        fields = parse_multipart(body, params.get("boundary"))
        content = None
        for name in UPLOAD_FIELDS:
            if name in fields:
                content = fields[name][0]
                break
        if content is None:
            raise ApiError(400, "missing form field 'file' or 'attachment'")
        if len(content) > MAX_BYTES:
            raise ApiError(400, "uploaded file too large")
        self._check_size(len(content), "uploaded file too large")
        columns, rows, texts = ingest(content)
        ds_id = upload_dataset_id(content)
        self.server.store.put(ds_id, columns, rows, texts)
        self._send(200, {"ok": True, "endpoint": self._endpoint(ds_id)})

    def _route(self):
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        params = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        if path == "/convert":
            self._convert(params)
            return
        m = re.fullmatch(r"/datasets/([^/]+)/export", path)
        if m:
            self._export(urllib.parse.unquote(m.group(1)), params)
            return
        m = re.fullmatch(r"/datasets/([^/]+)", path)
        if m:
            self._dataset(urllib.parse.unquote(m.group(1)), params)
            return
        raise ApiError(404, "route not found")

    def _convert(self, params):
        source = params.get("source", [None])[0]
        source = validate_source(source)
        charset = params.get("charset", [None])[0]
        forces = params.get("force", [])
        if len(forces) > 1:
            raise ApiError(400, "parameter 'force' may be given at most once")
        force = len(forces) == 1
        # Only the exact value "yes" (given once) enables enrichment.
        enrich = params.get("enrich", []) == ["yes"]
        cache_enabled = self.server.cache_enabled
        if cache_enabled and not force:
            cached_id = self.server.cached_id(source, charset)
            if cached_id is not None and enrich:
                entry = self.server.store.get(cached_id)
                if entry is None or entry[3] is None:
                    # Cached but not enriched: re-ingest to upgrade.
                    cached_id = None
            if cached_id is not None:
                self._send(200, {"ok": True, "endpoint": self._endpoint(cached_id)})
                return
        try:
            data = fetch(source)
        except ApiError:
            # Preserve error precedence: a bad charset is reported first.
            validate_charset(charset)
            raise
        self._check_size(len(data), "source file too large")
        columns, rows, texts = ingest(data, charset)
        meta = None
        if enrich:
            try:
                meta = enrichment(source_filetype(data), columns, rows, texts)
            except ApiError:
                raise
            except Exception:
                raise ApiError(400, "dataset enrichment failed")
        # The dataset id is deterministic per source URL; a re-ingestion
        # replaces the dataset behind the same endpoint.
        # A forced refresh replaces data (and metadata) in place.
        ds_id = dataset_id(source)
        refreshed = (cache_enabled and force
                     and self.server.store.get(ds_id) is not None)
        self.server.store.put(ds_id, columns, rows, texts, meta)
        if cache_enabled:
            self.server.mark_cached(source, charset, ds_id)
        response_id = ds_id
        if refreshed:
            # A forced refresh of an existing dataset is observable: the
            # response names a fresh endpoint holding the refreshed data,
            # while the original endpoint is updated in place too.
            response_id = refresh_dataset_id(source, data)
            self.server.store.put(response_id, columns, rows, texts, meta)
        self._send(200, {"ok": True, "endpoint": self._endpoint(response_id)})

    def _query(self, ds_id, params):
        entry = self.server.store.get(ds_id)
        if entry is None:
            raise ApiError(404, f"dataset '{ds_id}' not found")
        columns, rows, texts, meta = entry
        opts = parse_controls(params, columns)
        filters = parse_filters(params, columns)
        # rowid is the 1-based source-file row number: the header is row 1,
        # so the first data row is row 2.
        indexed = list(enumerate(rows, start=2))
        indexed = apply_filters(indexed, texts, filters,
                                time.monotonic() + QUERY_TIMEOUT)
        if opts["sort_col"] is not None:
            col = columns.index(opts["sort_col"])
            indexed.sort(key=lambda item: _sort_key(item[1][col]),
                         reverse=opts["sort_desc"])
        total = len(indexed)
        off, size = opts["offset"], opts["size"]
        return columns, texts, opts, total, indexed[off:off + size], meta

    def _export(self, ds_id, params):
        columns, texts, _opts, _total, page, _meta = self._query(ds_id, params)
        buf = io.StringIO(newline="")
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(columns)
        for rowid, _row in page:
            writer.writerow(texts[rowid - 2])
        body = buf.getvalue().encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{ds_id}.csv"')
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _dataset(self, ds_id, params):
        start = time.perf_counter()
        columns, _texts, opts, total, page, meta = self._query(ds_id, params)
        if opts["shape"] == "objects":
            result_rows = []
            for rowid, row in page:
                obj = {}
                if not opts["hide_rowid"]:
                    obj["rowid"] = rowid
                for name, value in zip(columns, row):
                    obj[name] = value
                result_rows.append(obj)
        else:
            result_rows = [list(row) for _, row in page]
        elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
        payload = {
            "ok": True,
            "columns": list(columns),
            "rows": result_rows,
        }
        if not opts["hide_total"]:
            payload["total"] = total
        payload["query_ms"] = round(elapsed, 3)
        if meta is not None:
            for key in ("dataset_summary", "column_details"):
                if key in meta:
                    payload[key] = meta[key]
        self._send(200, payload)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, config):
        super().__init__(addr, Handler)
        self.config = config
        self.store = Store(config.storage_dir)
        self.cache_enabled = config.cache_enabled
        self._cache_lock = threading.Lock()
        # source -> (charset, dataset id) of the currently cached dataset
        self._cached = {}

    def cached_id(self, source, charset):
        # The charset changes how CSV bytes are decoded, so it is part of the key.
        with self._cache_lock:
            entry = self._cached.get(source)
        if entry is not None and entry[0] == charset:
            return entry[1]
        return None

    def mark_cached(self, source, charset, ds_id):
        with self._cache_lock:
            self._cached[source] = (charset, ds_id)


_TRUE_VALUES = ("1", "true", "yes", "on")
_FALSE_VALUES = ("0", "false", "no", "off")
SETTINGS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")


class ConfigError(Exception):
    pass


def parse_bool(name, value):
    low = value.strip().lower()
    if low in _TRUE_VALUES:
        return True
    if low in _FALSE_VALUES:
        return False
    raise ConfigError(f"invalid boolean value {value!r} for {name}")


class Config:
    def __init__(self):
        self.max_source_size = None
        self.origin_allowlist = None
        self.require_tls = False
        self.storage_dir = os.path.join(tempfile.gettempdir(), "datagate-storage")
        self.cache_enabled = True

    def apply(self, key, value):
        if key == "MAX_SOURCE_SIZE":
            v = value.strip()
            if not v:
                self.max_source_size = None
            elif not _UINT_RE.match(v):
                raise ConfigError(f"invalid MAX_SOURCE_SIZE {value!r}: "
                                  "expected a non-negative integer")
            else:
                self.max_source_size = int(v)
        elif key == "ORIGIN_ALLOWLIST":
            items = [p.strip().strip(".").lower() for p in value.split(",")]
            items = [p for p in items if p]
            self.origin_allowlist = items or None
        elif key == "REQUIRE_TLS":
            self.require_tls = parse_bool(key, value)
        elif key == "CACHE_ENABLED":
            self.cache_enabled = parse_bool(key, value)
        elif key == "STORAGE_DIR":
            v = value.strip()
            if not v:
                raise ConfigError("STORAGE_DIR must not be empty")
            self.storage_dir = os.path.expanduser(v)


def read_config_file(path):
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read config file {path!r}: {e}")
    values = {}
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        if "=" not in stripped:
            raise ConfigError(f"{path}:{lineno}: expected KEY=VALUE")
        key, value = stripped.split("=", 1)
        key = key.strip()
        if not key:
            raise ConfigError(f"{path}:{lineno}: missing key")
        values[key.upper()] = value.strip()
    return values


def load_config(environ):
    """Defaults, then the DATAGATE_CONFIG file, then direct environment variables."""
    config = Config()
    path = environ.get("DATAGATE_CONFIG")
    if path is not None and path.strip():
        for key, value in read_config_file(path.strip()).items():
            config.apply(key, value)
    for key in SETTINGS:
        if key in environ:
            config.apply(key, environ[key])
    try:
        os.makedirs(config.storage_dir, exist_ok=True)
    except OSError as e:
        raise ConfigError(f"cannot create STORAGE_DIR {config.storage_dir!r}: {e}")
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(prog="datagate")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="start the HTTP server")
    start.add_argument("--port", type=int, default=8001)
    start.add_argument("--address", default="127.0.0.1")
    args = parser.parse_args(argv)
    if args.command == "start":
        try:
            config = load_config(os.environ)
        except ConfigError as e:
            print(f"datagate: {e}", file=sys.stderr)
            return 2
        server = Server((args.address, args.port), config)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
