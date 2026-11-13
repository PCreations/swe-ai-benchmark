"""datagate: fetch remote CSV files and expose them as JSON datasets."""

import argparse
import codecs
import csv
import datetime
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
FETCH_TIMEOUT = 20
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- storage

class Store:
    """Dataset store backed by JSON files in a storage directory."""

    def __init__(self, directory=None):
        self._lock = threading.Lock()
        self._data = {}
        self.directory = directory

    def set_directory(self, directory):
        os.makedirs(directory, exist_ok=True)
        with self._lock:
            self.directory = directory
            self._data = {}

    def _path(self, dataset_id):
        if not re.match(r"^[A-Za-z0-9_-]+$", dataset_id or ""):
            return None
        return os.path.join(self.directory, dataset_id + ".json")

    def put(self, dataset_id, dataset):
        with self._lock:
            self._data[dataset_id] = dataset
            if self.directory is None:
                return
            path = self._path(dataset_id)
            if path is None:
                return
            tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(dataset, f, ensure_ascii=False)
            os.replace(tmp, path)

    def get(self, dataset_id):
        with self._lock:
            dataset = self._data.get(dataset_id)
            if dataset is not None or self.directory is None:
                return dataset
            path = self._path(dataset_id)
            if path is None or not os.path.isfile(path):
                return None
            try:
                with open(path, "r", encoding="utf-8") as f:
                    dataset = json.load(f)
            except (OSError, ValueError):
                return None
            self._data[dataset_id] = dataset
            return dataset


STORE = Store()


def dataset_id_for(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- parsing

def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ApiError(400, "invalid source URL")
    if any(c.isspace() for c in source):
        raise ApiError(400, "invalid source URL")


def validate_charset(charset):
    if not charset or not charset.strip():
        raise ApiError(400, "malformed charset")
    try:
        info = codecs.lookup(charset.strip())
    except (LookupError, ValueError):
        raise ApiError(400, f"unsupported charset: {charset}")
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, f"unsupported charset: {charset}")
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with _opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            limit = CONFIG["MAX_SOURCE_SIZE"]
            if limit is None:
                return resp.read()
            data = resp.read(limit + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, f"remote source returned HTTP {e.code}")
    except Exception as e:  # URLError, socket errors, timeouts, etc.
        raise ApiError(404, f"source unreachable: {e}")
    check_size(data)
    return data


def check_size(data):
    limit = CONFIG["MAX_SOURCE_SIZE"]
    if limit is not None and len(data) > limit:
        raise ApiError(400, f"source exceeds maximum size of {limit} bytes")


def decode(data, charset):
    if charset:
        try:
            return data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, f"content cannot be decoded as {charset}")
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8):].decode("utf-8", errors="replace")
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        try:
            return data.decode("utf-16")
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


def _parse_rows(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows = []
    for row in reader:
        if not row or all(cell.strip() == "" for cell in row):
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
            rows = _parse_rows(sample, delim)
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
            best_score = score
            best = delim
    return best or ","


def convert_value(cell):
    s = cell.strip()
    if _INT_RE.match(s):
        try:
            return int(s)
        except ValueError:
            return cell
    if _FLOAT_RE.match(s):
        try:
            return float(s)
        except ValueError:
            return cell
    return cell


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "content is not tabular")
    delimiter = infer_delimiter(text)
    try:
        rows = _parse_rows(text, delimiter)
    except csv.Error as e:
        raise ApiError(400, f"content is not tabular: {e}")
    return build_dataset(rows)


def build_dataset(rows):
    if len(rows) < 2:
        raise ApiError(400, "content is not tabular: need a header row and at least one data row")
    columns = [c.strip() for c in rows[0]]
    width = len(columns)
    data = []
    raw = []
    for row in rows[1:]:
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            row = row[:width]
        raw.append(list(row))
        data.append([convert_value(c) for c in row])
    return {"columns": columns, "rows": data, "raw": raw}


# ---------------------------------------------------------------- spreadsheets

ZIP_MAGIC = b"PK\x03\x04"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _cell_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value)
        if value.is_integer() and abs(value) < 1e16:
            return str(int(value))
        return repr(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        text = value.isoformat()
        if isinstance(value, datetime.datetime) and text.endswith("T00:00:00"):
            text = text[:-9]
        return text
    if isinstance(value, datetime.timedelta):
        return str(value)
    return str(value)


def _clean_sheet_rows(rows):
    out = []
    for row in rows:
        cells = [_cell_text(v) for v in row]
        while cells and cells[-1] == "":
            cells.pop()
        if not cells or all(c.strip() == "" for c in cells):
            continue
        out.append(cells)
    return out


def read_xlsx(data):
    try:
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ApiError(400, "unrecognized or corrupt spreadsheet")
    try:
        sheets = wb.worksheets
        if not sheets:
            raise ApiError(400, "spreadsheet has no worksheets")
        try:
            rows = list(sheets[0].iter_rows(values_only=True))
        except ApiError:
            raise
        except Exception:
            raise ApiError(400, "unrecognized or corrupt spreadsheet")
    finally:
        try:
            wb.close()
        except Exception:
            pass
    return _clean_sheet_rows(rows)


def read_xls(data):
    try:
        import xlrd
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except Exception:
        raise ApiError(400, "unrecognized or corrupt spreadsheet")
    try:
        if book.nsheets < 1:
            raise ApiError(400, "spreadsheet has no worksheets")
        sheet = book.sheet_by_index(0)
        rows = []
        for r in range(sheet.nrows):
            row = []
            for cell in sheet.row(r):
                value = cell.value
                if cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        value = xlrd.xldate.xldate_as_datetime(value, book.datemode)
                    except Exception:
                        pass
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    value = bool(value)
                elif cell.ctype in (xlrd.XL_CELL_ERROR, xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    value = None
                row.append(value)
            rows.append(row)
    except ApiError:
        raise
    except Exception:
        raise ApiError(400, "unrecognized or corrupt spreadsheet")
    finally:
        try:
            book.release_resources()
        except Exception:
            pass
    return _clean_sheet_rows(rows)


def _looks_binary(data):
    sample = data[:4096]
    if b"\x00" in sample and not (sample.startswith(codecs.BOM_UTF16_LE)
                                   or sample.startswith(codecs.BOM_UTF16_BE)):
        return True
    return False


def ingest(data, charset=None, enrich=False):
    """Turn raw source bytes (CSV, XLS or XLSX) into a dataset."""
    if data.startswith(ZIP_MAGIC):
        dataset, filetype = build_dataset(read_xlsx(data)), "excel"
    elif data.startswith(OLE_MAGIC):
        dataset, filetype = build_dataset(read_xls(data)), "excel"
    else:
        if charset is None and _looks_binary(data):
            raise ApiError(400, "unrecognized format")
        dataset, filetype = parse_csv(decode(data, charset)), "csv"
    if enrich:
        dataset["enrichment"] = compute_enrichment(dataset, filetype)
    return dataset


# ---------------------------------------------------------------- enrichment

def _column_detail(values, raws):
    missing = 0
    distinct = set()
    kinds = set()
    for value, raw in zip(values, raws):
        if raw is None or str(raw).strip() == "":
            missing += 1
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            kinds.add("text")
            distinct.add(("t", str(value)))
        else:
            kinds.add("integer" if isinstance(value, int) else "float")
            distinct.add(("n", value))
    if not kinds or "text" in kinds:
        ctype = "text"
    elif kinds == {"integer"}:
        ctype = "integer"
    elif kinds == {"float"}:
        ctype = "float"
    else:
        ctype = "number"
    return {"type": ctype, "distinct_count": len(distinct), "missing_count": missing}


def compute_enrichment(dataset, filetype):
    columns = dataset["columns"]
    rows = dataset["rows"]
    raw = dataset.get("raw") or rows
    meta = {
        "dataset_summary": {
            "filetype": filetype,
            "row_count": len(rows),
            "column_count": len(columns),
        }
    }
    if filetype == "csv":
        details = {}
        for idx, col in enumerate(columns):
            if col in details:
                continue
            details[col] = _column_detail([r[idx] for r in rows], [r[idx] for r in raw])
        meta["column_details"] = details
    return meta


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        req_headers = self.headers.get("Access-Control-Request-Headers")
        self.send_header("Access-Control-Allow-Headers", req_headers or "Content-Type")
        self.send_header("Access-Control-Max-Age", "86400")

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_csv(self, dataset_id, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{dataset_id}.csv"')
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "invalid Content-Length")
        if n < 0:
            raise ApiError(400, "invalid Content-Length")
        if n > MAX_UPLOAD:
            raise ApiError(413, "upload too large")
        chunks = []
        remaining = n
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 1 << 16))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _check_origin(self):
        allow = CONFIG["ORIGIN_ALLOWLIST"]
        if not allow:
            return
        referer = self.headers.get("Referer")
        if referer is None or not referer.strip():
            raise ApiError(403, "missing Referer header")
        if not origin_allowed(referer.strip(), allow):
            raise ApiError(403, "origin not allowed")

    def _endpoint(self, rel):
        if not CONFIG["REQUIRE_TLS"]:
            return rel
        host = (self.headers.get("Host") or "").strip()
        if not host:
            addr, port = self.server.server_address[:2]
            host = f"{addr}:{port}"
        return f"https://{host}{rel}"

    def do_POST(self):
        try:
            self._check_origin()
            path = urllib.parse.urlsplit(self.path).path
            if path != "/upload":
                raise ApiError(405, "method not allowed")
            body = self._read_body()
            result = handle_upload(self.headers.get("Content-Type"), body)
            result["endpoint"] = self._endpoint(result["endpoint"])
            self._send_json(200, result)
        except ApiError as e:
            self.close_connection = True
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - safety net
            self.close_connection = True
            self._error(500, f"internal error: {e}")

    def _error(self, status, message):
        self._send_json(status, {"ok": False, "error": message})

    def do_OPTIONS(self):
        try:
            self._check_origin()
        except ApiError as e:
            self._error(e.status, e.message)
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            self._check_origin()
            if path == "/convert":
                result = handle_convert(query)
                result["endpoint"] = self._endpoint(result["endpoint"])
                self._send_json(200, result)
            elif path.startswith("/datasets/") and path.count("/") == 2:
                self._send_json(200, handle_dataset(path[len("/datasets/"):], query))
            elif (path.startswith("/datasets/") and path.count("/") == 3
                  and path.endswith("/export")):
                dataset_id = path[len("/datasets/"):-len("/export")]
                self._send_csv(dataset_id, handle_export(dataset_id, query))
            else:
                raise ApiError(404, "not found")
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - safety net
            self._error(500, f"internal error: {e}")

    do_HEAD = do_GET

    def _method_not_allowed(self):
        self.close_connection = True
        try:
            self._check_origin()
        except ApiError as e:
            self._error(e.status, e.message)
            return
        self._error(405, "method not allowed")

    do_PUT = do_DELETE = do_PATCH = _method_not_allowed


def handle_convert(query):
    sources = query.get("source")
    if not sources or not sources[0].strip():
        raise ApiError(400, "missing 'source' parameter")
    source = sources[0]
    validate_url(source)
    charset = None
    if "charset" in query:
        charset = validate_charset(query["charset"][0])
    forced = query.get("force")
    if forced is not None and len(forced) > 1:
        raise ApiError(400, "parameter 'force' may only be given once")
    enrich = query.get("enrich") == ["yes"]
    dataset_id = dataset_id_for(source)
    existing = STORE.get(dataset_id)
    previously_enriched = existing is not None and "enrichment" in existing
    if (CONFIG["CACHE_ENABLED"] and forced is None and existing is not None
            and (not enrich or previously_enriched)):
        return {"ok": True, "endpoint": f"/datasets/{dataset_id}"}
    data = fetch(source)
    # Enrichment is never downgraded by a later re-ingestion.
    dataset = ingest(data, charset, enrich=enrich or previously_enriched)
    STORE.put(dataset_id, dataset)
    return {"ok": True, "endpoint": f"/datasets/{dataset_id}"}


MAX_UPLOAD = 200 * 1024 * 1024


def _parse_header_params(value):
    """Split 'type; k=v; k2="v2"' into (type, {k: v})."""
    parts = []
    buf, quoted, i = [], False, 0
    while i < len(value):
        ch = value[i]
        if ch == '"':
            quoted = not quoted
            buf.append(ch)
        elif ch == "\\" and quoted and i + 1 < len(value):
            buf.append(value[i:i + 2])
            i += 1
        elif ch == ";" and not quoted:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    main = parts[0].strip().lower()
    params = {}
    for part in parts[1:]:
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k, v = k.strip().lower(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] == '"':
            v = re.sub(r'\\(.)', r'\1', v[1:-1])
        params[k] = v
    return main, params


def parse_multipart(body, boundary):
    """Return list of (headers dict, data bytes). Raises ApiError on malformed input."""
    delim = b"--" + boundary
    pos = body.find(delim)
    if pos < 0:
        raise ApiError(400, "malformed multipart body")
    parts = []
    pos += len(delim)
    while True:
        if body[pos:pos + 2] == b"--":
            return parts
        # skip transport padding then CRLF
        eol = body.find(b"\n", pos)
        if eol < 0:
            raise ApiError(400, "malformed multipart body")
        if body[pos:eol].strip(b" \t\r"):
            raise ApiError(400, "malformed multipart body")
        start = eol + 1
        if body[start:start + 2] == b"\r\n":
            hdr_end, sep_len = start, 2  # empty header block
        elif body[start:start + 1] == b"\n":
            hdr_end, sep_len = start, 1
        else:
            hdr_end, sep_len = body.find(b"\r\n\r\n", start), 4
            alt = body.find(b"\n\n", start)
            if hdr_end < 0 or (0 <= alt < hdr_end):
                hdr_end, sep_len = alt, 2
            if hdr_end < 0:
                raise ApiError(400, "malformed multipart body")
        raw_headers = body[start:hdr_end].decode("utf-8", errors="replace")
        headers = {}
        for line in re.split(r"\r?\n", raw_headers):
            if not line.strip():
                continue
            if ":" not in line:
                raise ApiError(400, "malformed multipart body")
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
        data_start = hdr_end + sep_len
        nxt = body.find(b"\r\n" + delim, data_start)
        skip = 2
        if nxt < 0:
            nxt = body.find(b"\n" + delim, data_start)
            skip = 1
        if nxt < 0:
            raise ApiError(400, "malformed multipart body")
        parts.append((headers, body[data_start:nxt]))
        pos = nxt + skip + len(delim)


def handle_upload(content_type, body):
    if not content_type:
        raise ApiError(415, "upload requires multipart/form-data")
    ctype, params = _parse_header_params(content_type)
    if ctype != "multipart/form-data":
        raise ApiError(415, "upload requires multipart/form-data")
    boundary = params.get("boundary")
    if not boundary or len(boundary) > 200:
        raise ApiError(400, "malformed multipart: missing boundary")
    parts = parse_multipart(body, boundary.encode("latin-1", errors="replace"))
    found = {}
    for headers, data in parts:
        disp = headers.get("content-disposition")
        if not disp:
            continue
        kind, dparams = _parse_header_params(disp)
        if kind != "form-data":
            continue
        name = dparams.get("name")
        if name in ("file", "attachment") and name not in found:
            found[name] = data
    if "file" in found:
        data = found["file"]
    elif "attachment" in found:
        data = found["attachment"]
    else:
        raise ApiError(400, "missing 'file' or 'attachment' field")
    check_size(data)
    dataset = ingest(data)
    dataset_id = "u" + hashlib.sha256(data).hexdigest()[:15]
    STORE.put(dataset_id, dataset)
    return {"ok": True, "endpoint": f"/datasets/{dataset_id}"}


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
_NONNEG_RE = re.compile(r"^[0-9]+$")


def _parse_controls(query, columns):
    controls = {}
    for name in CONTROL_PARAMS:
        values = query.get(name)
        if values is None:
            continue
        if len(values) > 1:
            raise ApiError(400, f"parameter '{name}' may only be given once")
        controls[name] = values[0]

    size = ROW_LIMIT
    if "_size" in controls:
        v = controls["_size"]
        if not _NONNEG_RE.match(v) or int(v) <= 0:
            raise ApiError(400, "'_size' must be a positive integer")
        size = int(v)

    offset = 0
    if "_offset" in controls:
        v = controls["_offset"]
        if not _NONNEG_RE.match(v):
            raise ApiError(400, "'_offset' must be a non-negative integer")
        offset = int(v)

    shape = controls.get("_shape", "lists")
    if shape not in ("lists", "objects"):
        raise ApiError(400, "'_shape' must be 'lists' or 'objects'")

    for name in ("_sort", "_sort_desc"):
        if name in controls:
            v = controls[name]
            if not v:
                raise ApiError(400, f"'{name}' requires a column name")
            if v not in columns:
                raise ApiError(400, f"unknown column for '{name}': {v}")

    sort_col, descending = None, False
    if "_sort_desc" in controls:
        sort_col, descending = controls["_sort_desc"], True
    elif "_sort" in controls:
        sort_col = controls["_sort"]

    for name in ("_rowid", "_total"):
        if name in controls and controls[name] != "hide":
            raise ApiError(400, f"'{name}' only accepts the value 'hide'")

    return {
        "size": size,
        "offset": offset,
        "shape": shape,
        "sort_col": sort_col,
        "descending": descending,
        "hide_rowid": "_rowid" in controls,
        "hide_total": "_total" in controls,
    }


def _sort_key(value):
    # Numbers sort numerically and before strings; strings sort by code point.
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    return (1, 0, str(value))


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 30.0


def _parse_float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _parse_filters(query, columns):
    filters = []
    for key, values in query.items():
        if key.startswith("_") or "__" not in key:
            continue
        if len(values) > 1:
            raise ApiError(400, f"duplicate filter parameter: '{key}'")
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, f"invalid comparator '{comparator}' in '{key}'; "
                                "expected one of exact, contains, less, greater")
        if column not in columns:
            raise ApiError(400, f"unknown filter column: {column}")
        value = values[0]
        if comparator in ("less", "greater"):
            number = _parse_float(value)
            if number is None:
                raise ApiError(400, f"filter '{key}' requires a numeric value")
            value = number
        filters.append((columns.index(column), comparator, value))
    return filters


def _matches(raw_row, filters):
    for idx, comparator, target in filters:
        cell = raw_row[idx]
        if comparator == "exact":
            if cell != target:
                return False
        elif comparator == "contains":
            if target not in cell:
                return False
        else:
            number = _parse_float(cell)
            if number is None:
                return False
            if comparator == "less":
                if not number < target:
                    return False
            elif not number > target:
                return False
    return True


def _apply_filters(dataset, filters, start):
    rows = dataset["rows"]
    raw = dataset.get("raw")
    if raw is None:
        raw = [["" if v is None else str(v) for v in row] for row in rows]
    result = []
    for i, (row, raw_row) in enumerate(zip(rows, raw)):
        if i % 1024 == 0 and time.perf_counter() - start > QUERY_TIMEOUT:
            raise ApiError(400, "query timed out")
        if _matches(raw_row, filters):
            result.append((i + 1, row))
    return result


def _select(dataset_id, query, start):
    dataset = STORE.get(dataset_id)
    if dataset is None:
        raise ApiError(404, f"unknown dataset: {dataset_id}")
    columns = list(dataset["columns"])
    ctl = _parse_controls(query or {}, columns)
    filters = _parse_filters(query or {}, columns)

    if filters:
        indexed = _apply_filters(dataset, filters, start)
    else:
        indexed = list(enumerate(dataset["rows"], start=1))
    if ctl["sort_col"] is not None:
        idx = columns.index(ctl["sort_col"])
        # list.sort is stable, including with reverse=True.
        indexed.sort(key=lambda item: _sort_key(item[1][idx]), reverse=ctl["descending"])
    total = len(indexed)
    page = indexed[ctl["offset"]:ctl["offset"] + ctl["size"]]
    return dataset, columns, ctl, total, page


def handle_export(dataset_id, query=None):
    dataset, columns, _ctl, _total, page = _select(dataset_id, query, time.perf_counter())
    raw = dataset.get("raw")
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(columns)
    for rowid, row in page:
        if raw is not None:
            writer.writerow(raw[rowid - 1])
        else:
            writer.writerow(["" if v is None else v for v in row])
    return out.getvalue().encode("utf-8")


def handle_dataset(dataset_id, query=None):
    start = time.perf_counter()
    dataset, columns, ctl, total, page = _select(dataset_id, query, start)

    if ctl["shape"] == "objects":
        rows = []
        for rowid, row in page:
            obj = {} if ctl["hide_rowid"] else {"rowid": rowid}
            for col, val in zip(columns, row):
                obj[col] = val
            rows.append(obj)
    else:
        rows = [list(r) for _, r in page]

    result = {"ok": True, "columns": columns, "rows": rows}
    if not ctl["hide_total"]:
        result["total"] = total
    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    result["query_ms"] = round(elapsed, 3)
    meta = dataset.get("enrichment")
    if meta:
        for key in ("dataset_summary", "column_details"):
            if key in meta:
                result[key] = meta[key]
    return result


def origin_allowed(referer, suffixes):
    try:
        host = urllib.parse.urlsplit(referer).hostname
    except ValueError:
        return False
    if not host:
        return False
    host = host.lower().rstrip(".")
    for suffix in suffixes:
        if host == suffix or host.endswith("." + suffix):
            return True
    return False


# ---------------------------------------------------------------- configuration

class ConfigError(Exception):
    pass


_TRUE_VALUES = ("1", "true", "yes", "on")
_FALSE_VALUES = ("0", "false", "no", "off")


def _parse_bool(name, value):
    lowered = value.strip().lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    raise ConfigError(f"invalid value for {name}: {value!r} "
                      "(expected one of 1/true/yes/on or 0/false/no/off)")


def _parse_size(name, value):
    v = value.strip()
    if v == "":
        return None
    if not re.match(r"^[0-9]+$", v):
        raise ConfigError(f"invalid value for {name}: {value!r} (expected a non-negative integer)")
    return int(v)


def _parse_list(name, value):
    items = [item.strip().lower().strip(".") for item in value.split(",")]
    items = [item for item in items if item]
    return items or None


def _parse_path(name, value):
    v = value.strip()
    return os.path.abspath(os.path.expanduser(v)) if v else None


SETTINGS = {
    "MAX_SOURCE_SIZE": _parse_size,
    "ORIGIN_ALLOWLIST": _parse_list,
    "REQUIRE_TLS": _parse_bool,
    "STORAGE_DIR": _parse_path,
    "CACHE_ENABLED": _parse_bool,
}

DEFAULTS = {
    "MAX_SOURCE_SIZE": None,
    "ORIGIN_ALLOWLIST": None,
    "REQUIRE_TLS": False,
    "STORAGE_DIR": None,  # resolved to a fresh temporary directory at startup
    "CACHE_ENABLED": True,
}

CONFIG = dict(DEFAULTS)


def read_config_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read config file {path!r}: {e}")
    values = {}
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            raise ConfigError(f"{path}:{lineno}: expected KEY=VALUE")
        key, value = stripped.split("=", 1)
        key = key.strip()
        if not key:
            raise ConfigError(f"{path}:{lineno}: missing key")
        values[key] = value
    return values


def load_config(environ):
    raw = {}
    config_path = environ.get("DATAGATE_CONFIG")
    if config_path is not None and config_path.strip():
        raw.update(read_config_file(config_path.strip()))
    for key in SETTINGS:
        if key in environ:
            raw[key] = environ[key]
    config = dict(DEFAULTS)
    for key, value in raw.items():
        parser = SETTINGS.get(key)
        if parser is None:
            continue  # unknown keys are ignored
        config[key] = parser(key, value)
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
            storage = config["STORAGE_DIR"]
            if storage is None:
                import tempfile
                storage = tempfile.mkdtemp(prefix="datagate-")
                config["STORAGE_DIR"] = storage
            try:
                STORE.set_directory(storage)
            except OSError as e:
                raise ConfigError(f"cannot create storage directory {storage!r}: {e}")
        except ConfigError as e:
            print(f"datagate: {e}", file=sys.stderr)
            return 2
        CONFIG.update(config)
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
