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
CANDIDATE_DELIMITERS = [",", ";", "\t", "|"]
SINGLE_COLUMN_DELIM = "\x1f"

DATASETS = {}
DATASETS_LOCK = threading.Lock()

# /convert cache: (source, raw charset param) -> dataset id
CACHE_ENABLED = True
MAX_SOURCE_SIZE = None      # None: no limit
ORIGIN_ALLOWLIST = None     # None: every request allowed
REQUIRE_TLS = False
STORAGE_DIR = None          # set at startup; None disables persistence
DEFAULT_STORAGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "datagate_data")
CONVERT_CACHE = {}
TRUE_VALUES = ("1", "true", "yes", "on")
FALSE_VALUES = ("0", "false", "no", "off")


def parse_bool_env(name, raw, default):
    if raw is None:
        return default
    v = raw.strip().lower()
    if v in TRUE_VALUES:
        return True
    if v in FALSE_VALUES:
        return False
    raise ValueError("Invalid value for %s: %r (expected one of %s)"
                     % (name, raw, ", ".join(TRUE_VALUES + FALSE_VALUES)))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- helpers

def dataset_id(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def validate_url(source):
    try:
        parsed = urllib.parse.urlsplit(source)
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(400, "Invalid URL")
    try:
        host = parsed.hostname
        parsed.port  # may raise ValueError for bad ports
    except ValueError:
        raise ApiError(400, "Invalid URL")
    if not host or any(c.isspace() for c in source):
        raise ApiError(400, "Invalid URL")


def validate_charset(charset):
    if not charset or not re.fullmatch(r"[A-Za-z0-9._:\-]+", charset):
        raise ApiError(400, "Unsupported or malformed charset")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, "Unsupported or malformed charset: %s" % charset)
    # Reject non-text codecs (e.g. base64, rot13, zlib)
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, "Unsupported or malformed charset: %s" % charset)
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            if MAX_SOURCE_SIZE is None:
                data = resp.read()
            else:
                data = resp.read(MAX_SOURCE_SIZE + 1)
            ctype = resp.headers.get("Content-Type", "") or ""
    except urllib.error.HTTPError as e:
        raise ApiError(404, "Remote source returned HTTP %d" % e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, "Source unreachable: %s" % getattr(e, "reason", e))
    except Exception as e:  # pragma: no cover - defensive
        raise ApiError(404, "Source unreachable: %s" % e)
    check_size(data)
    return data, ctype


def check_size(data):
    if MAX_SOURCE_SIZE is not None and len(data) > MAX_SOURCE_SIZE:
        raise ApiError(400, "Source file too large: %d bytes exceeds the maximum of %d bytes"
                       % (len(data), MAX_SOURCE_SIZE))


BOMS = [
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
]


def detect_decode(data):
    for bom, enc in BOMS:
        if data.startswith(bom):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                break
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
    if charset:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError) as e:
            raise ApiError(400, "Cannot decode content with charset %s: %s" % (charset, e))
        if text.startswith("﻿"):
            text = text[1:]
        return text
    return detect_decode(data)


def looks_non_tabular(text, ctype):
    head = text.lstrip()[:512].lower()
    if head.startswith(("<!doctype", "<html", "<?xml", "<head", "<body")):
        return True
    if head.startswith(("{", "[")):
        if "json" in ctype.lower():
            return True
        try:
            json.loads(text)
            return True
        except ValueError:
            pass
    if re.search(r"<(html|head|body|div|script|table|svg)\b", head):
        return True
    if "\x00" in text:
        return True
    return False


def parse_rows(text, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim, quotechar='"', strict=False)
    rows = []
    for row in reader:
        if not row or all(c.strip() == "" for c in row):
            continue
        rows.append(row)
    return rows


def choose_delimiter(text):
    best = None
    for delim in CANDIDATE_DELIMITERS:
        try:
            rows = parse_rows(text, delim)
        except csv.Error:
            continue
        if len(rows) < 2:
            continue
        ncols = len(rows[0])
        if ncols < 2:
            continue
        sample = rows[:200]
        consistent = sum(1 for r in sample if len(r) == ncols)
        score = (consistent / len(sample), ncols)
        if best is None or score > best[0]:
            best = (score, delim, rows)
    if best is not None:
        (ratio, _), delim, rows = best
        if ratio >= 0.5:
            return delim, rows
    # Single-column fallback: each non-blank line is one cell.
    try:
        rows = parse_rows(text, SINGLE_COLUMN_DELIM)
    except csv.Error:
        return None
    if len(rows) < 2 or any(len(r) != 1 for r in rows):
        return None
    return ",", rows


INT_RE = re.compile(r"[+-]?\d+")
DEC_RE = re.compile(r"[+-]?(\d+\.\d*|\.\d+|\d+(\.\d*)?[eE][+-]?\d+|\d+\.\d*[eE][+-]?\d+)")
COMMA_DEC_RE = re.compile(r"[+-]?\d+,\d+")


def convert_value(raw, delim):
    v = raw.strip()
    if v == "":
        return None
    if INT_RE.fullmatch(v):
        digits = v.lstrip("+-")
        if len(digits) > 1 and digits.startswith("0"):
            return raw  # leading zeros: identifier-like, keep as text
        return int(v)
    if DEC_RE.fullmatch(v):
        digits = v.lstrip("+-")
        if len(digits) > 1 and digits[0] == "0" and digits[1].isdigit():
            return raw
        f = float(v)
        if f != f or f in (float("inf"), float("-inf")):
            return raw
        return f
    if delim != "," and COMMA_DEC_RE.fullmatch(v):
        digits = v.lstrip("+-")
        if len(digits) > 1 and digits[0] == "0" and digits[1].isdigit():
            return raw
        return float(v.replace(",", "."))
    return raw


def build_dataset(text, ctype):
    if not text.strip() or looks_non_tabular(text, ctype):
        raise ApiError(400, "Content is not tabular")
    chosen = choose_delimiter(text)
    if chosen is None:
        raise ApiError(400, "Content is not tabular")
    delim, rows = chosen
    header = list(rows[0])
    if header and header[0].startswith("﻿"):
        header[0] = header[0][1:]
    ncols = len(header)
    data_rows = []
    raw_rows = []
    for row in rows[1:]:
        if len(row) < ncols:
            row = row + [""] * (ncols - len(row))
        elif len(row) > ncols:
            extra = row[ncols:]
            if any(c.strip() for c in extra):
                pass  # drop overflow cells deterministically
            row = row[:ncols]
        data_rows.append([convert_value(c, delim) for c in row])
        raw_rows.append(list(row))
    if not data_rows:
        raise ApiError(400, "Content is not tabular")
    return {"columns": header, "rows": data_rows, "raw": raw_rows, "filetype": "csv"}


# ---------------------------------------------------------- spreadsheets

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = b"PK\x03\x04"
BINARY_MAGICS = (
    b"%PDF", b"\x89PNG", b"GIF8", b"\xff\xd8\xff", b"\x1f\x8b", b"BZh",
    b"PK\x05\x06", b"PK\x07\x08", b"7z\xbc\xaf", b"Rar!", b"\x7fELF", b"MZ",
    b"SQLite format 3",
)


def detect_format(data):
    if data.startswith(OLE2_MAGIC):
        return "xls"
    if data.startswith(ZIP_MAGIC):
        try:
            import zipfile

            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except Exception:
            raise ApiError(400, "Unsupported or corrupt file format")
        if "xl/workbook.xml" in names or any(n.startswith("xl/") for n in names):
            return "xlsx"
        raise ApiError(400, "Unsupported file format")
    if data.startswith(BINARY_MAGICS):
        raise ApiError(400, "Unsupported file format")
    return "csv"


def _cell_value(value):
    import datetime

    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        if value.is_integer() and abs(value) < 2 ** 53:
            return int(value)
        return value
    if isinstance(value, datetime.datetime):
        if value.time() == datetime.time(0, 0):
            return value.date().isoformat()
        return value.isoformat()
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        return str(value)
    if isinstance(value, str):
        return value if value.strip() != "" else None
    return str(value)


def _read_xlsx(data):
    try:
        import openpyxl
    except ImportError:  # pragma: no cover
        raise ApiError(400, "XLSX support is not available")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise ApiError(400, "Cannot read XLSX file: %s" % e)
    try:
        sheets = wb.worksheets
        if not sheets:
            raise ApiError(400, "Workbook has no worksheets")
        try:
            ws = sheets[0]
            if hasattr(ws, "reset_dimensions"):
                ws.reset_dimensions()
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
        except ApiError:
            raise
        except Exception as e:
            raise ApiError(400, "Cannot read XLSX file: %s" % e)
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
        raise ApiError(400, "XLS support is not available")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
        if book.nsheets < 1:
            raise ApiError(400, "Workbook has no worksheets")
        sheet = book.sheet_by_index(0)
        rows = []
        for r in range(sheet.nrows):
            out = []
            for c in range(sheet.ncols):
                cell = sheet.cell(r, c)
                t = cell.ctype
                v = cell.value
                if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
                    v = None
                elif t == xlrd.XL_CELL_BOOLEAN:
                    v = bool(v)
                elif t == xlrd.XL_CELL_DATE:
                    try:
                        v = xlrd.xldate.xldate_as_datetime(v, book.datemode)
                    except Exception:
                        pass
                out.append(v)
            rows.append(out)
        book.release_resources()
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(400, "Cannot read XLS file: %s" % e)
    return rows


def build_sheet_dataset(rows):
    rows = [[_cell_value(v) for v in r] for r in rows]
    rows = [r for r in rows if any(v is not None for v in r)]
    if len(rows) < 2:
        raise ApiError(400, "First worksheet is not tabular")
    header_raw = rows[0]
    # trim trailing empty header cells, but keep any column holding data
    width = max(len(r) for r in rows)
    last = 0
    for r in rows:
        for i, v in enumerate(r):
            if v is not None:
                last = max(last, i + 1)
    width = min(width, last)
    header = []
    for i in range(width):
        v = header_raw[i] if i < len(header_raw) else None
        header.append("" if v is None else (v if isinstance(v, str) else _export_text(v)))
    data_rows, raw_rows = [], []
    for r in rows[1:]:
        r = (r + [None] * width)[:width]
        data_rows.append(r)
        raw_rows.append([_export_text(v) for v in r])
    if not data_rows or not header:
        raise ApiError(400, "First worksheet is not tabular")
    return {"columns": header, "rows": data_rows, "raw": raw_rows, "filetype": "excel"}


def _export_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    return str(value)


def _charset_or_error(raw):
    """Validate a charset, returning (charset, error) without raising."""
    if raw is None:
        return None, None
    try:
        return validate_charset(raw), None
    except ApiError as e:
        return None, e


def ingest(data, ctype, charset, charset_error=None):
    fmt = detect_format(data)
    if fmt == "xlsx":
        return build_sheet_dataset(_read_xlsx(data))
    if fmt == "xls":
        return build_sheet_dataset(_read_xls(data))
    # charset only applies to text CSV sources
    if charset_error is not None:
        raise charset_error
    text = decode(data, charset)
    return build_dataset(text, ctype)


def _column_type(values):
    has_int = has_float = False
    for v in values:
        if v is None:
            continue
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


def compute_enrichment(ds):
    """Return enrichment metadata for a freshly ingested dataset."""
    try:
        columns = list(ds["columns"])
        rows = ds["rows"]
        filetype = ds.get("filetype") or "csv"
        summary = {"filetype": filetype, "row_count": len(rows), "column_count": len(columns)}
        meta = {"dataset_summary": summary}
        if filetype == "csv":
            details = {}
            for idx, col in enumerate(columns):
                if col in details:
                    continue
                values = [r[idx] if idx < len(r) else None for r in rows]
                present = [v for v in values if v is not None]
                distinct = set()
                for v in present:
                    distinct.add(("n", v) if isinstance(v, (int, float)) else ("s", str(v)))
                details[col] = {
                    "type": _column_type(values),
                    "distinct_count": len(distinct),
                    "missing_count": len(values) - len(present),
                }
            meta["column_details"] = details
        json.dumps(meta, allow_nan=False)
        return meta
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(400, "Dataset enrichment failed: %s" % e)


DATASET_ID_RE = re.compile(r"[0-9a-f]{16}")


def _dataset_path(did):
    if STORAGE_DIR is None or not DATASET_ID_RE.fullmatch(did):
        return None
    return os.path.join(STORAGE_DIR, did + ".json")


def persist(did, ds):
    path = _dataset_path(did)
    if path is None:
        return
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            obj = {"columns": ds["columns"], "rows": ds["rows"], "raw": ds.get("raw"),
                   "filetype": ds.get("filetype")}
            if ds.get("meta") is not None:
                obj["meta"] = ds["meta"]
            json.dump(obj, f, ensure_ascii=False, allow_nan=False)
        os.replace(tmp, path)
    except (OSError, ValueError, TypeError) as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        sys.stderr.write("datagate: cannot persist dataset %s: %s\n" % (did, e))


def load_dataset(did):
    with DATASETS_LOCK:
        ds = DATASETS.get(did)
    if ds is not None:
        return ds
    path = _dataset_path(did)
    if path is None or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            obj = json.load(f)
        ds = {"columns": list(obj["columns"]), "rows": [list(r) for r in obj["rows"]],
              "raw": obj.get("raw"), "filetype": obj.get("filetype")}
        if isinstance(obj.get("meta"), dict):
            ds["meta"] = obj["meta"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        sys.stderr.write("datagate: cannot load dataset %s: %s\n" % (did, e))
        return None
    with DATASETS_LOCK:
        ds = DATASETS.setdefault(did, ds)
    return ds


def store(did, ds):
    with DATASETS_LOCK:
        DATASETS[did] = ds
    persist(did, ds)
    return 200, {"ok": True, "endpoint": "/datasets/%s" % did}


# ---------------------------------------------------------------- handlers

def handle_convert(query):
    sources = query.get("source")
    source = sources[0] if sources else None
    if source is None or source.strip() == "":
        raise ApiError(400, "Missing required parameter: source")
    force_values = query.get("force", [])
    if len(force_values) > 1:
        raise ApiError(400, "Parameter force may only be given once")
    # force is a pure presence flag: any value attached to it is rejected
    if force_values and force_values[0] != "":
        raise ApiError(400, "Parameter force is a presence flag and takes no value")
    force = len(force_values) == 1
    # enrichment is enabled only by exactly one enrich=yes
    enrich = query.get("enrich") == ["yes"]
    validate_url(source)
    raw = query["charset"][0].strip() if "charset" in query else None
    did = dataset_id(source)
    cache_key = (source, raw)
    if CACHE_ENABLED and not force:
        with DATASETS_LOCK:
            hit = CONVERT_CACHE.get(cache_key) == did
        if hit:
            cached = load_dataset(did)
            hit = cached is not None and (not enrich or cached.get("meta") is not None)
        if hit:
            return 200, {"ok": True, "endpoint": "/datasets/%s" % did}
    charset, charset_error = _charset_or_error(raw)
    try:
        data, ctype = fetch(source)
    except ApiError:
        if charset_error is not None:
            raise charset_error
        raise
    ds = ingest(data, ctype, charset, charset_error)
    if enrich:
        ds["meta"] = compute_enrichment(ds)
    with DATASETS_LOCK:
        DATASETS[did] = ds
        # the dataset id is shared by every charset variant of this source,
        # so older cache entries pointing at it are no longer valid
        for key in [k for k, v in CONVERT_CACHE.items() if v == did]:
            del CONVERT_CACHE[key]
        if CACHE_ENABLED:
            CONVERT_CACHE[cache_key] = did
    persist(did, ds)
    return 200, {"ok": True, "endpoint": "/datasets/%s" % did}


def parse_multipart(body, ctype_header):
    """Return {field_name: (filename, bytes)} for a multipart/form-data body."""
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ctype_header, re.I)
    if not m:
        raise ApiError(400, "Malformed multipart body: missing boundary")
    boundary = (m.group(1) or m.group(2)).encode("latin-1", "replace")
    delim = b"--" + boundary
    if delim not in body:
        raise ApiError(400, "Malformed multipart body")
    segments = body.split(delim)
    # segments[0] is the preamble; the closing delimiter is followed by "--"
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
        sep = seg.find(b"\r\n\r\n")
        sep_len = 4
        if sep < 0:
            sep = seg.find(b"\n\n")
            sep_len = 2
        if sep < 0:
            raise ApiError(400, "Malformed multipart body: bad part headers")
        head = seg[:sep].decode("utf-8", "replace")
        content = seg[sep + sep_len:]
        if content.endswith(b"\r\n"):
            content = content[:-2]
        elif content.endswith(b"\n"):
            content = content[:-1]
        name = filename = None
        for line in re.split(r"\r?\n", head):
            if ":" not in line:
                continue
            hname, hval = line.split(":", 1)
            if hname.strip().lower() != "content-disposition":
                continue
            nm = re.search(r'(?:^|;)\s*name="([^"]*)"', hval) or \
                re.search(r"(?:^|;)\s*name=([^;\s]+)", hval)
            fn = re.search(r'(?:^|;)\s*filename="([^"]*)"', hval) or \
                re.search(r"(?:^|;)\s*filename=([^;\s]+)", hval)
            if nm:
                name = nm.group(1)
            if fn:
                filename = fn.group(1)
        if name is None:
            raise ApiError(400, "Malformed multipart body: part without name")
        fields.setdefault(name, (filename, content))
    if not closed:
        raise ApiError(400, "Malformed multipart body: missing closing boundary")
    return fields


def handle_upload(headers, body, query):
    ctype = headers.get("Content-Type", "") or ""
    if ctype.split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise ApiError(415, "Upload must use multipart/form-data")
    fields = parse_multipart(body, ctype)
    part = fields.get("file") or fields.get("attachment")
    if part is None:
        raise ApiError(400, "Missing file field: expected 'file' or 'attachment'")
    _, data = part
    check_size(data)
    raw = None
    if "charset" in query:
        raw = query["charset"][0].strip()
    elif "charset" in fields:
        raw = fields["charset"][1].decode("utf-8", "replace").strip()
    charset, charset_error = _charset_or_error(raw)
    ds = ingest(data, "", charset, charset_error)
    did = hashlib.sha256(b"upload:" + data).hexdigest()[:16]
    return store(did, ds)


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
DIGITS_RE = re.compile(r"[0-9]+")


def _parse_int(value, name, minimum):
    v = value
    if not DIGITS_RE.fullmatch(v) or int(v) < minimum:
        kind = "a positive integer" if minimum > 0 else "a non-negative integer"
        raise ApiError(400, "%s must be %s" % (name, kind))
    return int(v)


def _sort_key(value):
    # SQLite-like ordering: NULL < numbers < text
    if value is None:
        return (0, 0)
    if isinstance(value, (int, float)):
        return (1, value)
    return (2, str(value))


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def _to_float(value):
    if value is None or isinstance(value, bool):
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


def _text_forms(value, raw):
    forms = []
    if value is None:
        forms.append("")
    else:
        forms.append(str(value))
    if raw is not None and raw not in forms:
        forms.append(raw)
    return forms


def parse_filters(query, columns):
    filters = []
    for key, values in query.items():
        if key.startswith("_") or "__" not in key:
            continue
        col, comp = key.rsplit("__", 1)
        if comp not in COMPARATORS:
            raise ApiError(400, "Invalid comparator '%s' in filter %s; expected one of: %s"
                           % (comp, key, ", ".join(COMPARATORS)))
        if col not in columns:
            raise ApiError(400, "Unknown filter column: %s" % col)
        if len(values) > 1:
            raise ApiError(400, "Duplicate filter key: %s" % key)
        value = values[0]
        if comp in ("less", "greater"):
            target = _to_float(value)
            if target is None:
                raise ApiError(400, "Filter %s requires a numeric value, got: %s" % (key, value))
            value = target
        filters.append((columns.index(col), comp, value))
    return filters


def _matches(row, raw, filters):
    for idx, comp, target in filters:
        value = row[idx]
        if comp == "exact" or comp == "contains":
            forms = _text_forms(value, raw[idx] if raw is not None else None)
            if comp == "exact":
                if target not in forms:
                    return False
            elif not any(target in f for f in forms):
                return False
        else:
            num = _to_float(value)
            if num is None:
                return False
            if comp == "less" and not num < target:
                return False
            if comp == "greater" and not num > target:
                return False
    return True


def query_dataset(did, query, export=False):
    start = time.perf_counter()
    ds = load_dataset(did)
    if ds is None:
        raise ApiError(404, "Dataset not found")

    for name in CONTROL_PARAMS:
        if len(query.get(name, [])) > 1:
            raise ApiError(400, "Parameter %s may only be given once" % name)
    params = {name: query[name][0] for name in CONTROL_PARAMS if name in query}

    size = _parse_int(params["_size"], "_size", 1) if "_size" in params else ROW_LIMIT
    offset = _parse_int(params["_offset"], "_offset", 0) if "_offset" in params else 0

    shape = params.get("_shape", "lists")
    if not export:
        if shape not in ("lists", "objects"):
            raise ApiError(400, "_shape must be 'lists' or 'objects'")

        for name in ("_rowid", "_total"):
            if name in params and params[name] != "hide":
                raise ApiError(400, "%s only accepts the value 'hide'" % name)

    columns = list(ds["columns"])
    for name in ("_sort", "_sort_desc"):
        if name in params:
            col = params[name]
            if col == "":
                raise ApiError(400, "%s requires a column name" % name)
            if col not in columns:
                raise ApiError(400, "Unknown column for %s: %s" % (name, col))
    sort_col, descending = None, False
    if "_sort_desc" in params:
        sort_col, descending = params["_sort_desc"], True
    elif "_sort" in params:
        sort_col = params["_sort"]

    filters = parse_filters(query, columns)

    # rowid is the 1-based source-file row number; the header occupies row 1
    indexed = list(enumerate(ds["rows"], start=2))
    if filters:
        raws = ds.get("raw") or [None] * len(indexed)
        deadline = start + QUERY_TIMEOUT
        kept = []
        for n, (item, raw) in enumerate(zip(indexed, raws)):
            if n % 1024 == 0 and time.perf_counter() > deadline:
                raise ApiError(400, "Query timed out")
            if _matches(item[1], raw, filters):
                kept.append(item)
        indexed = kept
    if sort_col is not None:
        idx = columns.index(sort_col)
        # reverse=True keeps equal elements in original order (stable)
        indexed.sort(key=lambda item: _sort_key(item[1][idx]), reverse=descending)

    total = len(indexed)
    page = indexed[offset:offset + size]
    return ds, columns, page, total, params, start


def handle_dataset(did, query):
    ds, columns, page, total, params, start = query_dataset(did, query)
    shape = params.get("_shape", "lists")

    if shape == "objects":
        show_rowid = params.get("_rowid") != "hide"
        rows = []
        for rowid, row in page:
            obj = {"rowid": rowid} if show_rowid else {}
            for col, val in zip(columns, row):
                if col not in obj:
                    obj[col] = val
            rows.append(obj)
    else:
        rows = [list(row) for _, row in page]

    payload = {"ok": True, "columns": columns, "rows": rows}
    if params.get("_total") != "hide":
        payload["total"] = total
    meta = ds.get("meta")
    if isinstance(meta, dict):
        if meta.get("dataset_summary") is not None:
            payload["dataset_summary"] = meta["dataset_summary"]
        if meta.get("column_details") is not None:
            payload["column_details"] = meta["column_details"]
    elapsed = max(0.0, (time.perf_counter() - start) * 1000.0)
    payload["query_ms"] = round(elapsed, 3)
    return 200, payload


def handle_export(did, query):
    ds, columns, page, _total, _params, _start = query_dataset(did, query, export=True)
    raws = ds.get("raw")
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    for rowid, row in page:
        if raws is not None:
            writer.writerow(raws[rowid - 2])
        else:
            writer.writerow([_export_text(v) for v in row])
    return buf.getvalue().encode("utf-8")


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

    def _send(self, status, payload, head_only=False):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _send_bytes(self, status, body, ctype, extra_headers=(), head_only=False):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in extra_headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _read_body(self):
        # allow some headroom for multipart framing around the file itself
        limit = None if MAX_SOURCE_SIZE is None else MAX_SOURCE_SIZE + 1024 * 1024
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks, total = [], 0
            while True:
                line = self.rfile.readline(65537)
                if not line:
                    raise ApiError(400, "Malformed chunked body")
                try:
                    n = int(line.split(b";", 1)[0].strip(), 16)
                except ValueError:
                    raise ApiError(400, "Malformed chunked body")
                if n == 0:
                    while True:
                        trailer = self.rfile.readline(65537)
                        if trailer in (b"\r\n", b"\n", b""):
                            break
                    break
                total += n
                if limit is not None and total > limit:
                    raise ApiError(400, "Upload too large")
                chunks.append(self.rfile.read(n))
                self.rfile.readline(65537)
            return b"".join(chunks)
        length = self.headers.get("Content-Length")
        if length is None:
            return b""
        try:
            n = int(length)
        except ValueError:
            raise ApiError(400, "Invalid Content-Length")
        if n < 0:
            raise ApiError(400, "Invalid Content-Length")
        if limit is not None and n > limit:
            raise ApiError(400, "Upload too large")
        return self.rfile.read(n)

    def _absolute_endpoint(self, status, payload):
        if REQUIRE_TLS and isinstance(payload, dict) and payload.get("ok") \
                and isinstance(payload.get("endpoint"), str) and payload["endpoint"].startswith("/"):
            host = (self.headers.get("Host") or "").strip()
            if not host:
                host = "%s:%d" % self.server.server_address[:2]
            payload = dict(payload)
            payload["endpoint"] = "https://%s%s" % (host, payload["endpoint"])
        return status, payload

    def _check_origin(self):
        if ORIGIN_ALLOWLIST is None:
            return
        referer = self.headers.get("Referer")
        if referer is None or referer.strip() == "":
            raise ApiError(403, "Missing Referer header")
        try:
            host = urllib.parse.urlsplit(referer.strip()).hostname
        except ValueError:
            host = None
        if not host:
            raise ApiError(403, "Referer is not a valid URL")
        host = host.rstrip(".").lower()
        for suffix in ORIGIN_ALLOWLIST:
            if host == suffix or host.endswith("." + suffix):
                return
        raise ApiError(403, "Referer origin not allowed: %s" % host)

    def _origin_denied(self, head_only=False):
        try:
            self._check_origin()
        except ApiError as e:
            self.close_connection = True
            self._send(e.status, {"ok": False, "error": e.message}, head_only)
            return True
        return False

    def _route(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if path == "/convert":
            return self._absolute_endpoint(*handle_convert(query))
        if path in ("/upload", "/upload/"):
            raise ApiError(405, "Method not allowed")
        m = re.fullmatch(r"/datasets/([^/]+)/export/?", path)
        if m:
            did = urllib.parse.unquote(m.group(1))
            body = handle_export(did, query)
            return "csv", (body, did)
        m = re.fullmatch(r"/datasets/([^/]+)/?", path)
        if m:
            return handle_dataset(urllib.parse.unquote(m.group(1)), query)
        raise ApiError(404, "Not found")

    def do_GET(self, head_only=False):
        if self._origin_denied(head_only):
            return
        try:
            status, payload = self._route()
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "Internal error: %s" % e}
        if status == "csv":
            body, did = payload
            safe = re.sub(r'[^A-Za-z0-9._-]', "_", did)
            self._send_bytes(200, body, "text/csv",
                             [("Content-Disposition", 'attachment; filename="%s.csv"' % safe)],
                             head_only)
            return
        self._send(status, payload, head_only)

    def do_HEAD(self):
        self.do_GET(head_only=True)

    def do_OPTIONS(self):
        if self._origin_denied():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self._origin_denied():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        try:
            if path not in ("/upload", "/upload/"):
                # drain the body to keep the connection usable
                try:
                    self._read_body()
                except ApiError:
                    self.close_connection = True
                raise ApiError(405, "Method not allowed")
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            try:
                body = self._read_body()
            except ApiError:
                self.close_connection = True
                raise
            status, payload = self._absolute_endpoint(*handle_upload(self.headers, body, query))
        except ApiError as e:
            status, payload = e.status, {"ok": False, "error": e.message}
        except Exception as e:  # pragma: no cover
            status, payload = 500, {"ok": False, "error": "Internal error: %s" % e}
        self._send(status, payload)

    def _not_allowed(self):
        if self._origin_denied():
            return
        self.close_connection = True
        self._send(405, {"ok": False, "error": "Method not allowed"})

    do_PUT = do_DELETE = do_PATCH = _not_allowed


CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")
DOMAIN_RE = re.compile(r"[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?)*")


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
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("cannot read config file %s: %s" % (path, e))
    values = {}
    for n, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if "=" not in stripped:
            raise ConfigError("%s:%d: expected KEY=VALUE, got %r" % (path, n, stripped))
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key.lower().startswith("export "):
            key = key[7:].strip()
        if not key:
            raise ConfigError("%s:%d: missing key" % (path, n))
        values[key.upper()] = _unquote(value)
    return values


def parse_size(raw):
    v = raw.strip()
    if v == "":
        return None
    if not DIGITS_RE.fullmatch(v):
        raise ConfigError("Invalid value for MAX_SOURCE_SIZE: %r (expected a non-negative integer)" % raw)
    return int(v)


def parse_allowlist(raw):
    out = []
    for item in raw.split(","):
        d = item.strip().lower()
        if d.startswith("*."):
            d = d[2:]
        d = d.strip(".")
        if not d:
            continue
        if not DOMAIN_RE.fullmatch(d):
            raise ConfigError("Invalid domain in ORIGIN_ALLOWLIST: %r" % item.strip())
        if d not in out:
            out.append(d)
    return out or None


def load_config(environ):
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
    cfg = {}
    cfg["MAX_SOURCE_SIZE"] = parse_size(raw["MAX_SOURCE_SIZE"]) if "MAX_SOURCE_SIZE" in raw else None
    cfg["ORIGIN_ALLOWLIST"] = parse_allowlist(raw["ORIGIN_ALLOWLIST"]) \
        if "ORIGIN_ALLOWLIST" in raw else None
    try:
        cfg["REQUIRE_TLS"] = parse_bool_env("REQUIRE_TLS", raw.get("REQUIRE_TLS"), False)
        cfg["CACHE_ENABLED"] = parse_bool_env("CACHE_ENABLED", raw.get("CACHE_ENABLED"), True)
    except ValueError as e:
        raise ConfigError(str(e))
    storage = raw.get("STORAGE_DIR")
    if storage is None:
        storage = DEFAULT_STORAGE_DIR
    storage = storage.strip()
    if storage == "":
        raise ConfigError("Invalid value for STORAGE_DIR: empty path")
    storage = os.path.abspath(os.path.expanduser(storage))
    try:
        os.makedirs(storage, exist_ok=True)
    except OSError as e:
        raise ConfigError("cannot create STORAGE_DIR %s: %s" % (storage, e))
    if not os.path.isdir(storage) or not os.access(storage, os.W_OK | os.X_OK):
        raise ConfigError("STORAGE_DIR %s is not a writable directory" % storage)
    cfg["STORAGE_DIR"] = storage
    return cfg


def apply_config(cfg):
    global CACHE_ENABLED, MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST, REQUIRE_TLS, STORAGE_DIR
    CACHE_ENABLED = cfg["CACHE_ENABLED"]
    MAX_SOURCE_SIZE = cfg["MAX_SOURCE_SIZE"]
    ORIGIN_ALLOWLIST = cfg["ORIGIN_ALLOWLIST"]
    REQUIRE_TLS = cfg["REQUIRE_TLS"]
    STORAGE_DIR = cfg["STORAGE_DIR"]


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
    try:
        apply_config(load_config(os.environ))
    except ConfigError as e:
        sys.stderr.write("datagate: invalid configuration: %s\n" % e)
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
