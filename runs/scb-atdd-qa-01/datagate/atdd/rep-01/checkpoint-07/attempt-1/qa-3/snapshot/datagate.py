"""datagate: fetch remote CSV files and expose them as JSON datasets."""

import argparse
import codecs
import csv
import hashlib
import io
import json
import os
import re
import struct
import sys
import tempfile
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
CHARSET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]*$")
INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(\d+\.\d+|\.\d+|\d+\.)([eE][+-]?\d+)?$|^[+-]?\d+[eE][+-]?\d+$")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# Ingestion helpers
# --------------------------------------------------------------------------

def dataset_id(source):
    """Dataset id for a converted source.

    Derived from the source URL only, so it is deterministic: re-ingestion
    (forced refresh, enrichment upgrade, caching disabled) replaces the data
    stored behind the same endpoint.
    """
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def refreshed_dataset_id(source, data):
    """Dataset id returned by a forced refresh (never the URL-derived id)."""
    digest = hashlib.sha256()
    digest.update(b"refresh\0" + source.encode("utf-8") + b"\0")
    digest.update(hashlib.sha256(data).digest())
    return "r" + digest.hexdigest()[:15]


def validate_url(source):
    try:
        parts = urllib.parse.urlsplit(source)
        hostname = parts.hostname
        parts.port  # raises ValueError on invalid port
    except ValueError:
        raise ApiError(400, "invalid source URL")
    if parts.scheme.lower() not in ("http", "https") or not hostname:
        raise ApiError(400, "invalid source URL")


def validate_charset(charset):
    if not CHARSET_RE.match(charset):
        raise ApiError(400, f"malformed charset: {charset!r}")
    try:
        info = codecs.lookup(charset)
    except LookupError:
        raise ApiError(400, f"unsupported charset: {charset!r}")
    if not getattr(info, "_is_text_encoding", True):
        raise ApiError(400, f"unsupported charset: {charset!r}")
    return info.name


def fetch(source):
    req = urllib.request.Request(source, headers={"User-Agent": "datagate/1.0"})
    host = (urllib.parse.urlsplit(source).hostname or "").lower()
    if host == "localhost" or host == "::1" or host.startswith("127."):
        # Never route loopback requests through an environment proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = urllib.request.build_opener()
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT) as resp:
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise ApiError(404, f"remote server returned HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(404, f"source unreachable: {e}")
    if len(data) > MAX_BYTES:
        raise ApiError(400, "source file too large")
    return data


def decode(data, charset):
    if charset:
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            raise ApiError(400, f"could not decode content as {charset}")
        return text.lstrip("\ufeff")
    if data.startswith(codecs.BOM_UTF8):
        try:
            return data[len(codecs.BOM_UTF8):].decode("utf-8")
        except UnicodeDecodeError:
            pass
    if data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        try:
            return data.decode("utf-16").lstrip("\ufeff")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ApiError(400, "could not detect content encoding")


def _parse_numbered(text, delimiter):
    """Return (source_row_number, row) pairs, 1-based, skipping blank rows."""
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    return [(n, row) for n, row in enumerate(reader, start=1)
            if any(cell.strip() for cell in row)]


def _parse(text, delimiter):
    return [row for _, row in _parse_numbered(text, delimiter)]


def infer_delimiter(text):
    sample_lines = text.splitlines()[:50]
    sample = "\n".join(sample_lines)
    best, best_score = ",", None
    for delim in CANDIDATE_DELIMITERS:
        try:
            rows = _parse(sample, delim)
        except csv.Error:
            continue
        if not rows:
            continue
        width = len(rows[0])
        if width < 2:
            continue
        consistent = sum(1 for r in rows if len(r) == width)
        score = (consistent / len(rows), width)
        if best_score is None or score > best_score:
            best, best_score = delim, score
    return best


def convert_value(cell):
    s = cell.strip()
    if INT_RE.match(s):
        return int(s)
    if DEC_RE.match(s):
        try:
            v = float(s)
        except ValueError:
            return cell
        if v == v and v not in (float("inf"), float("-inf")):
            return v
    return cell


def parse_csv(text):
    if "\x00" in text:
        raise ApiError(400, "content is not tabular text")
    delimiter = infer_delimiter(text)
    try:
        rows = _parse_numbered(text, delimiter)
    except csv.Error as e:
        raise ApiError(400, f"malformed CSV: {e}")
    return build_table([(n, [(c, convert_value(c)) for c in row]) for n, row in rows])


def build_table(numbered):
    """Build (columns, rows, rowids, raw) from ``(rowid, [(raw, value), ...])``.

    Blank rows are skipped; the first remaining row is the header. Data rows
    are padded/truncated to the header width.
    """
    numbered = [(n, cells) for n, cells in numbered
                if any(str(raw).strip() for raw, _ in cells)]
    if len(numbered) < 2:
        raise ApiError(400, "content is not tabular: need a header row and at least one data row")
    # Header names are stored exactly as they appear in the source.
    columns = [str(raw) for raw, _ in numbered[0][1]]
    width = len(columns)
    data, rowids, raw_rows = [], [], []
    for rowid, cells in numbered[1:]:
        if len(cells) < width:
            cells = list(cells) + [("", "")] * (width - len(cells))
        elif len(cells) > width:
            cells = cells[:width]
        rowids.append(rowid)
        raw_rows.append([raw for raw, _ in cells])
        data.append([value for _, value in cells])
    return columns, data, rowids, raw_rows


# --------------------------------------------------------------------------
# Spreadsheet ingestion (.xls / .xlsx), standard library only
# --------------------------------------------------------------------------

CFB_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
ZIP_MAGIC = b"PK\x03\x04"


def _number_cell(number):
    """Return (raw, value) for a numeric spreadsheet cell."""
    if number != number or number in (float("inf"), float("-inf")):
        return ("", "")
    if float(number).is_integer() and abs(number) < 1e16:
        value = int(number)
        return (str(value), value)
    return (repr(float(number)), float(number))


def _text_cell(text):
    return (text, text)


def _grid_to_numbered(cells):
    """cells: {(row0, col0): (raw, value)} -> [(rowid, [(raw, value), ...])]."""
    by_row = {}
    for (r, c), cell in cells.items():
        by_row.setdefault(r, {})[c] = cell
    out = []
    for r in sorted(by_row):
        row = by_row[r]
        width = max(row) + 1
        out.append((r + 1, [row.get(c, ("", "")) for c in range(width)]))
    return out


# ---- xlsx ----------------------------------------------------------------

def _xml(zf, name):
    import xml.etree.ElementTree as ET
    try:
        return ET.fromstring(zf.read(name))
    except KeyError:
        return None
    except ET.ParseError as e:
        raise ApiError(400, f"malformed spreadsheet part {name}: {e}")


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _resolve_target(base_dir, target):
    if target.startswith("/"):
        return target.lstrip("/")
    parts = (base_dir.rstrip("/") + "/" + target).split("/") if base_dir else target.split("/")
    out = []
    for p in parts:
        if p == "..":
            if out:
                out.pop()
        elif p and p != ".":
            out.append(p)
    return "/".join(out)


def _col_index(ref):
    col = 0
    for ch in ref:
        if "A" <= ch <= "Z":
            col = col * 26 + (ord(ch) - 64)
        elif "a" <= ch <= "z":
            col = col * 26 + (ord(ch) - 96)
        else:
            break
    return col - 1


def _row_index(ref):
    digits = "".join(ch for ch in ref if ch.isdigit())
    return int(digits) - 1 if digits else None


def _si_text(el):
    """Concatenate text runs of a shared/inline string, ignoring phonetic runs."""
    phonetic = set()
    for node in el.iter():
        if _local(node.tag) == "rPh":
            for t in node.iter():
                if _local(t.tag) == "t":
                    phonetic.add(id(t))
    return "".join(node.text for node in el.iter()
                   if _local(node.tag) == "t" and node.text and id(node) not in phonetic)


def parse_xlsx(data):
    import zipfile
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        names = set(zf.namelist())
    except (zipfile.BadZipFile, ValueError, OSError) as e:
        raise ApiError(400, f"unrecognized file format: {e}")
    try:
        if "xl/workbook.xml" not in names:
            raise ApiError(400, "unrecognized file format: zip archive is not an xlsx workbook")
        workbook = _xml(zf, "xl/workbook.xml")
        rels = _xml(zf, "xl/_rels/workbook.xml.rels")
        targets, shared_path = {}, None
        if rels is not None:
            for rel in rels:
                target = _resolve_target("xl", rel.get("Target", ""))
                targets[rel.get("Id")] = target
                if rel.get("Type", "").endswith("/sharedStrings"):
                    shared_path = target
        sheet_path = None
        for el in workbook.iter():
            if _local(el.tag) == "sheet":
                rid = next((v for k, v in el.attrib.items() if _local(k) == "id"), None)
                sheet_path = targets.get(rid)
                break
        if sheet_path is None or sheet_path not in names:
            sheet_path = "xl/worksheets/sheet1.xml"
        if sheet_path not in names:
            raise ApiError(400, "spreadsheet has no worksheet")
        if shared_path is None and "xl/sharedStrings.xml" in names:
            shared_path = "xl/sharedStrings.xml"
        shared = []
        if shared_path and shared_path in names:
            sst = _xml(zf, shared_path)
            shared = [_si_text(si) for si in sst if _local(si.tag) == "si"]
        sheet = _xml(zf, sheet_path)
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError) as e:
        raise ApiError(400, f"malformed xlsx: {e}")
    finally:
        zf.close()

    cells = {}
    row_counter = -1
    for row in sheet.iter():
        if _local(row.tag) != "row":
            continue
        r_attr = row.get("r")
        row_counter = int(r_attr) - 1 if r_attr and r_attr.isdigit() else row_counter + 1
        col_counter = -1
        for c in row:
            if _local(c.tag) != "c":
                continue
            ref = c.get("r")
            col_counter = _col_index(ref) if ref else col_counter + 1
            r = _row_index(ref) if ref else None
            r = row_counter if r is None else r
            ctype = c.get("t", "n")
            v = next((ch.text for ch in c if _local(ch.tag) == "v"), None)
            if ctype == "s":
                try:
                    cell = _text_cell(shared[int(v)])
                except (TypeError, ValueError, IndexError):
                    cell = ("", "")
            elif ctype == "inlineStr":
                is_el = next((ch for ch in c if _local(ch.tag) == "is"), None)
                cell = _text_cell(_si_text(is_el) if is_el is not None else "")
            elif ctype in ("str", "d"):
                cell = _text_cell(v or "")
            elif ctype == "b":
                cell = _text_cell("TRUE" if (v or "").strip() == "1" else "FALSE")
            elif ctype == "e":
                cell = ("", "")
            else:
                if v is None or not v.strip():
                    cell = ("", "")
                else:
                    try:
                        cell = _number_cell(float(v))
                    except ValueError:
                        cell = _text_cell(v)
            cells[(r, col_counter)] = cell
    return build_table(_grid_to_numbered(cells))


# ---- xls (BIFF8 inside an OLE2 compound file) -----------------------------

def _cfb_stream(data, wanted=("Workbook", "Book")):
    if len(data) < 512 or not data.startswith(CFB_MAGIC):
        raise ApiError(400, "malformed xls file")
    u16 = lambda off: struct.unpack_from("<H", data, off)[0]  # noqa: E731
    u32 = lambda off: struct.unpack_from("<I", data, off)[0]  # noqa: E731
    ssz = 1 << u16(0x1E)
    mssz = 1 << u16(0x20)
    if ssz not in (512, 4096) or mssz != 64:
        raise ApiError(400, "malformed xls file: bad sector size")
    first_dir, cutoff = u32(0x30), u32(0x38)
    first_minifat, first_difat, n_difat = u32(0x3C), u32(0x44), u32(0x48)

    def sector(i):
        off = 512 + i * ssz
        if off >= len(data):
            raise ApiError(400, "malformed xls file: sector out of range")
        return data[off:off + ssz]

    difat = [struct.unpack_from("<I", data, 0x4C + 4 * k)[0] for k in range(109)]
    nxt, seen = first_difat, 0
    while nxt < 0xFFFFFFFA and seen < n_difat + 1 and seen < 100000:
        sec = sector(nxt)
        vals = struct.unpack("<%dI" % (ssz // 4), sec)
        difat.extend(vals[:-1])
        nxt = vals[-1]
        seen += 1
    fat = []
    for s in difat:
        if s >= 0xFFFFFFFA:
            continue
        fat.extend(struct.unpack("<%dI" % (ssz // 4), sector(s)))

    def chain(start, table):
        out, cur = [], start
        while cur < 0xFFFFFFFA:
            if cur >= len(table) or len(out) > len(table):
                raise ApiError(400, "malformed xls file: bad sector chain")
            out.append(cur)
            cur = table[cur]
        return out

    def read(start):
        return b"".join(sector(s) for s in chain(start, fat))

    directory = read(first_dir)
    entries = []
    for off in range(0, len(directory) - 127, 128):
        e = directory[off:off + 128]
        nlen = struct.unpack_from("<H", e, 64)[0]
        name = e[:max(0, min(nlen, 64) - 2)].decode("utf-16-le", "replace")
        etype = e[66]
        start, size = struct.unpack_from("<II", e, 116)
        entries.append((name, etype, start, size))
    if not entries:
        raise ApiError(400, "malformed xls file: empty directory")
    root = entries[0]
    for name, etype, start, size in entries:
        if etype == 2 and name in wanted:
            if size < cutoff:
                ministream = read(root[2])
                minifat = []
                if first_minifat < 0xFFFFFFFA:
                    mf = read(first_minifat)
                    minifat = list(struct.unpack("<%dI" % (len(mf) // 4), mf))
                blob = b"".join(ministream[s * mssz:(s + 1) * mssz]
                                for s in chain(start, minifat))
            else:
                blob = read(start)
            return blob[:size]
    raise ApiError(400, "unrecognized file format: OLE file without a workbook stream")


def _rk(value):
    if value & 2:
        number = value >> 2
        if number & 0x20000000:
            number -= 0x40000000
        number = float(number)
    else:
        number = struct.unpack("<d", struct.pack("<Q", (value & 0xFFFFFFFC) << 32))[0]
    if value & 1:
        number /= 100.0
    return number


class _Segments:
    """Read across an SST record and its CONTINUE records."""

    def __init__(self, segments):
        self.segs = segments
        self.i = 0
        self.pos = 0

    def _ensure(self):
        while self.i < len(self.segs) and self.pos >= len(self.segs[self.i]):
            self.i += 1
            self.pos = 0
        if self.i >= len(self.segs):
            raise ApiError(400, "malformed xls file: truncated string table")

    def read(self, n):
        out = b""
        while n > 0:
            self._ensure()
            seg = self.segs[self.i]
            take = min(n, len(seg) - self.pos)
            out += seg[self.pos:self.pos + take]
            self.pos += take
            n -= take
        return out

    def read_chars(self, count, wide):
        parts = []
        while count > 0:
            if self.i < len(self.segs) and self.pos >= len(self.segs[self.i]):
                # String continues in the next record, which starts with a flags byte.
                self.i += 1
                self.pos = 0
                if self.i >= len(self.segs):
                    raise ApiError(400, "malformed xls file: truncated string table")
                wide = bool(self.segs[self.i][0] & 1)
                self.pos = 1
            self._ensure()
            seg = self.segs[self.i]
            width = 2 if wide else 1
            avail = (len(seg) - self.pos) // width
            if avail <= 0:
                self.pos = len(seg)
                continue
            take = min(count, avail)
            raw = seg[self.pos:self.pos + take * width]
            self.pos += take * width
            parts.append(raw.decode("utf-16-le" if wide else "latin-1"))
            count -= take
        return "".join(parts)


def _parse_sst(segments):
    reader = _Segments(segments)
    header = reader.read(8)
    _, unique = struct.unpack("<II", header)
    strings = []
    for _ in range(unique):
        try:
            cch, flags = struct.unpack("<HB", reader.read(3))
        except ApiError:
            break
        rich = struct.unpack("<H", reader.read(2))[0] if flags & 0x08 else 0
        ext = struct.unpack("<I", reader.read(4))[0] if flags & 0x04 else 0
        strings.append(reader.read_chars(cch, bool(flags & 0x01)))
        if rich or ext:
            reader.read(rich * 4 + ext)
    return strings


def _biff_string(payload, off, len_size):
    if len_size == 2:
        cch = struct.unpack_from("<H", payload, off)[0]
    else:
        cch = payload[off]
    off += len_size
    flags = payload[off]
    off += 1
    if flags & 0x08:
        off += 2
    if flags & 0x04:
        off += 4
    if flags & 0x01:
        return payload[off:off + 2 * cch].decode("utf-16-le", "replace")
    return payload[off:off + cch].decode("latin-1")


def _records(stream, start):
    off = start
    while off + 4 <= len(stream):
        rtype, length = struct.unpack_from("<HH", stream, off)
        yield rtype, stream[off + 4:off + 4 + length]
        off += 4 + length
        if rtype == 0x000A:
            return


def parse_xls(data):
    stream = _cfb_stream(data)
    if len(stream) < 8 or struct.unpack_from("<H", stream, 0)[0] != 0x0809:
        raise ApiError(400, "malformed xls file: missing BOF record")
    if struct.unpack_from("<H", stream, 4)[0] != 0x0600:
        raise ApiError(400, "unsupported xls version (only BIFF8 is supported)")
    sheets, sst_segments, in_sst = [], None, False
    try:
        for rtype, payload in _records(stream, 0):
            if rtype == 0x0085:
                offset, _, kind = struct.unpack_from("<IBB", payload, 0)
                sheets.append((offset, kind))
            if rtype == 0x00FC:
                sst_segments, in_sst = [payload], True
            elif rtype == 0x003C and in_sst:
                sst_segments.append(payload)
            else:
                in_sst = rtype == 0x00FC
        strings = _parse_sst(sst_segments) if sst_segments else []
        worksheets = [off for off, kind in sheets if kind == 0]
        if not worksheets:
            raise ApiError(400, "spreadsheet has no worksheet")
        cells = {}
        pending_formula = None
        for rtype, p in _records(stream, worksheets[0]):
            if rtype == 0x0203:  # NUMBER
                r, c, _, v = struct.unpack_from("<HHHd", p, 0)
                cells[(r, c)] = _number_cell(v)
            elif rtype == 0x027E:  # RK
                r, c, _, v = struct.unpack_from("<HHHI", p, 0)
                cells[(r, c)] = _number_cell(_rk(v))
            elif rtype == 0x00BD:  # MULRK
                r, c = struct.unpack_from("<HH", p, 0)
                n = (len(p) - 6) // 6
                for k in range(n):
                    _, v = struct.unpack_from("<HI", p, 4 + 6 * k)
                    cells[(r, c + k)] = _number_cell(_rk(v))
            elif rtype == 0x00FD:  # LABELSST
                r, c, _, idx = struct.unpack_from("<HHHI", p, 0)
                cells[(r, c)] = _text_cell(strings[idx] if idx < len(strings) else "")
            elif rtype in (0x0204, 0x00D6):  # LABEL / RSTRING
                r, c = struct.unpack_from("<HH", p, 0)
                cells[(r, c)] = _text_cell(_biff_string(p, 6, 2))
            elif rtype == 0x0205:  # BOOLERR
                r, c, _, v, is_err = struct.unpack_from("<HHHBB", p, 0)
                cells[(r, c)] = ("", "") if is_err else _text_cell("TRUE" if v else "FALSE")
            elif rtype == 0x0006:  # FORMULA (cached result)
                r, c = struct.unpack_from("<HH", p, 0)
                res = p[6:14]
                if res[6:8] == b"\xff\xff":
                    kind = res[0]
                    if kind == 0:
                        pending_formula = (r, c)
                    elif kind == 1:
                        cells[(r, c)] = _text_cell("TRUE" if res[2] else "FALSE")
                else:
                    cells[(r, c)] = _number_cell(struct.unpack("<d", res)[0])
            elif rtype == 0x0207 and pending_formula is not None:  # STRING
                cells[pending_formula] = _text_cell(_biff_string(p, 0, 2))
                pending_formula = None
    except (struct.error, IndexError) as e:
        raise ApiError(400, f"malformed xls file: {e}")
    return build_table(_grid_to_numbered(cells))


def detect_format(data, name=""):
    if data.startswith(CFB_MAGIC):
        return "xls"
    if data.startswith(ZIP_MAGIC):
        return "xlsx"
    return "csv"


def parse_source(data, charset=None, name=""):
    """Parse CSV, .xls or .xlsx bytes into a table. ``charset`` only applies to CSV."""
    fmt = detect_format(data, name)
    if fmt == "xls":
        return parse_xls(data)
    if fmt == "xlsx":
        return parse_xlsx(data)
    return parse_csv(decode(data, charset))


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

class Store:
    """Dataset store: in-memory, persisted as JSON files in ``STORAGE_DIR``."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}
        self._meta = {}
        self.directory = None

    def configure(self, directory):
        os.makedirs(directory, exist_ok=True)
        if not os.path.isdir(directory):
            raise OSError(f"not a directory: {directory}")
        self.directory = directory

    def _path(self, ds_id):
        if self.directory is None or not STORE_ID_RE.match(ds_id):
            return None
        return os.path.join(self.directory, f"{ds_id}.json")

    def put(self, ds_id, columns, rows, rowids, raw, meta=None):
        with self._lock:
            self._data[ds_id] = (columns, rows, rowids, raw)
            self._meta[ds_id] = meta
        path = self._path(ds_id)
        if path is None:
            return
        doc = {"columns": columns, "rows": rows, "rowids": rowids, "raw": raw}
        if meta is not None:
            doc["meta"] = meta
        payload = json.dumps(doc,
                             ensure_ascii=False, default=str)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def get(self, ds_id):
        with self._lock:
            entry = self._data.get(ds_id)
        if entry is not None:
            return entry
        path = self._path(ds_id)
        if path is None:
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
            entry = (doc["columns"], doc["rows"], doc["rowids"], doc["raw"])
            meta = doc.get("meta")
            if not isinstance(meta, dict):
                meta = None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        with self._lock:
            if ds_id not in self._data:
                self._data[ds_id] = entry
                self._meta[ds_id] = meta
            return self._data[ds_id]

    def get_meta(self, ds_id):
        """Return enrichment metadata for a stored dataset, or None."""
        if self.get(ds_id) is None:
            return None
        with self._lock:
            return self._meta.get(ds_id)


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


def compute_enrichment(fmt, columns, rows, raw):
    """Build enrichment metadata for a freshly parsed dataset."""
    summary = {
        "filetype": "excel" if fmt in ("xls", "xlsx") else "csv",
        "row_count": len(rows),
        "column_count": len(columns),
    }
    meta = {"dataset_summary": summary}
    if fmt in ("xls", "xlsx"):
        return meta
    details = {}
    for idx, name in enumerate(columns):
        present, missing = [], 0
        for row, raw_row in zip(rows, raw):
            cell_raw = raw_row[idx] if idx < len(raw_row) else ""
            if str(cell_raw).strip() == "":
                missing += 1
            else:
                present.append(row[idx])
        distinct = set()
        for v in present:
            distinct.add((type(v).__name__ if isinstance(v, str) else "n", v))
        details[name] = {
            "type": _column_type(present),
            "distinct_count": len(distinct),
            "missing_count": missing,
        }
    meta["column_details"] = details
    return meta


STORE_ID_RE = re.compile(r"^[A-Za-z0-9]{1,64}$")

STORE = Store()

# Source URL -> dataset id for /convert results served from cache.
CACHE = {}
CACHE_LOCK = threading.Lock()
CACHE_SETTINGS = {"enabled": True}

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}


def parse_bool(name, raw):
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ValueError(f"invalid {name} value: {raw!r}")


def parse_cache_enabled(raw):
    """Parse ``CACHE_ENABLED``; ``None`` (unset) means enabled."""
    if raw is None:
        return True
    return parse_bool("CACHE_ENABLED", raw)


# --------------------------------------------------------------------------
# Service configuration
# --------------------------------------------------------------------------

CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS",
               "STORAGE_DIR", "CACHE_ENABLED")
DEFAULT_STORAGE_DIR = os.path.join(tempfile.gettempdir(), "datagate-storage")
SIZE_RE = re.compile(r"^\d+$")

DEFAULT_CONFIG = {
    "max_source_size": None,
    "origin_allowlist": None,
    "require_tls": False,
    "storage_dir": DEFAULT_STORAGE_DIR,
    "cache_enabled": True,
}
CONFIG = dict(DEFAULT_CONFIG)


def read_config_file(path):
    """Parse ``KEY=VALUE`` lines; blank and ``#`` comment lines are ignored."""
    values = {}
    with open(path, "r", encoding="utf-8-sig") as fh:
        for lineno, line in enumerate(fh, 1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            if "=" not in text:
                raise ValueError(f"{path}:{lineno}: expected KEY=VALUE")
            key, value = text.split("=", 1)
            key = key.strip()
            if not key:
                raise ValueError(f"{path}:{lineno}: empty key")
            values[key] = value.strip()
    return values


def load_config(environ):
    """Merge defaults < DATAGATE_CONFIG file < environment; validate."""
    raw = {}
    config_path = environ.get("DATAGATE_CONFIG")
    if config_path is not None and config_path.strip():
        try:
            raw.update(read_config_file(config_path.strip()))
        except (OSError, UnicodeDecodeError) as e:
            raise ValueError(f"cannot read config file {config_path!r}: {e}")
    for key in CONFIG_KEYS:
        if key in environ:
            raw[key] = environ[key]

    config = dict(DEFAULT_CONFIG)
    if "MAX_SOURCE_SIZE" in raw:
        value = raw["MAX_SOURCE_SIZE"].strip()
        if value:
            if not SIZE_RE.match(value):
                raise ValueError(f"invalid MAX_SOURCE_SIZE value: {value!r}")
            config["max_source_size"] = int(value)
    if "ORIGIN_ALLOWLIST" in raw:
        suffixes = []
        for item in raw["ORIGIN_ALLOWLIST"].split(","):
            item = item.strip().lower().strip(".")
            if item:
                suffixes.append(item)
        config["origin_allowlist"] = suffixes or None
    if "REQUIRE_TLS" in raw:
        config["require_tls"] = parse_bool("REQUIRE_TLS", raw["REQUIRE_TLS"])
    if "CACHE_ENABLED" in raw:
        config["cache_enabled"] = parse_bool("CACHE_ENABLED", raw["CACHE_ENABLED"])
    if "STORAGE_DIR" in raw:
        value = raw["STORAGE_DIR"].strip()
        if not value:
            raise ValueError("invalid STORAGE_DIR value: empty")
        config["storage_dir"] = os.path.expanduser(value)
    return config


def origin_allowed(referer, suffixes):
    try:
        host = urllib.parse.urlsplit(referer.strip()).hostname
    except ValueError:
        return False
    if not host:
        return False
    host = host.lower().rstrip(".")
    return any(host == s or host.endswith("." + s) for s in suffixes)

# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------

DATASET_RE = re.compile(r"^/datasets/([^/]+)/?$")
EXPORT_RE = re.compile(r"^/datasets/([^/]+)/export/?$")
MULTIPART_RE = re.compile(r"^multipart/form-data$", re.I)


def _header_params(value):
    """Split ``type; k=v; k2="v2"`` into (type, {k: v})."""
    pieces = re.findall(r'(?:[^;"]|"(?:[^"\\]|\\.)*")+', value or "")
    main = pieces[0].strip().lower() if pieces else ""
    params = {}
    for piece in pieces[1:]:
        if "=" not in piece:
            continue
        k, v = piece.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] == '"':
            v = re.sub(r'\\(.)', r"\1", v[1:-1])
        params[k.strip().lower()] = v
    return main, params


def parse_multipart(body, boundary):
    """Return a list of (name, filename, data) parts; raise 400 on malformed input."""
    if not boundary or len(boundary) > 200:
        raise ApiError(400, "malformed multipart body: missing boundary")
    delim = b"--" + boundary.encode("latin-1", "replace")
    if body.startswith(delim):
        chunks = (b"\r\n" + body).split(b"\r\n" + delim)
    else:
        chunks = body.split(b"\r\n" + delim)
    if len(chunks) < 2:
        raise ApiError(400, "malformed multipart body: boundary not found")
    parts, closed = [], False
    for chunk in chunks[1:]:
        if chunk.startswith(b"--"):
            closed = True
            break
        # Skip transport padding up to the CRLF following the delimiter.
        nl = chunk.find(b"\r\n")
        if nl < 0 or chunk[:nl].strip(b" \t"):
            raise ApiError(400, "malformed multipart body: bad delimiter line")
        chunk = chunk[nl + 2:]
        head_end = chunk.find(b"\r\n\r\n")
        if head_end < 0:
            if chunk.startswith(b"\r\n"):
                headers_raw, data = b"", chunk[2:]
            else:
                raise ApiError(400, "malformed multipart body: part headers not terminated")
        else:
            headers_raw, data = chunk[:head_end], chunk[head_end + 4:]
        name = filename = None
        for line in headers_raw.decode("utf-8", "replace").split("\r\n"):
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            if key.strip().lower() == "content-disposition":
                disp, params = _header_params(value)
                if disp != "form-data":
                    continue
                name = params.get("name")
                filename = params.get("filename")
        if name is None:
            raise ApiError(400, "malformed multipart body: part without a field name")
        parts.append((name, filename, data))
    if not closed:
        raise ApiError(400, "malformed multipart body: missing closing boundary")
    return parts


def query_dataset(ds_id, params, started):
    """Shared query pipeline: filter -> sort -> paginate."""
    entry = STORE.get(ds_id)
    if entry is None:
        raise ApiError(404, f"dataset not found: {ds_id}")
    columns, rows, rowids, raw = entry
    params = params or {}
    opts = parse_controls(params, columns)
    filters = parse_filters(params, columns)

    # rowid: 1-based source-file row number (the header is row 1).
    indexed = apply_filters(filters, rowids, rows, raw, started)
    if opts["sort_col"] is not None:
        idx = columns.index(opts["sort_col"])
        indexed.sort(key=lambda item: sort_key(item[1][idx]),
                     reverse=opts["sort_desc"])
    total = len(indexed)
    page = indexed[opts["offset"]:opts["offset"] + opts["size"]]
    return columns, opts, total, page


def check_source_size(data):
    limit = CONFIG["max_source_size"]
    if limit is not None and len(data) > limit:
        raise ApiError(400, f"source file too large: {len(data)} bytes exceeds the {limit}-byte limit")


class Handler(BaseHTTPRequestHandler):
    server_version = "datagate/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "86400")

    def _send_bytes(self, status, body, content_type, extra_headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra_headers:
            self.send_header(k, v)
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _error(self, status, message):
        self._send_json(status, {"ok": False, "error": message})

    def _check_origin(self):
        """Origin allowlist: checked for every request before routing."""
        suffixes = CONFIG["origin_allowlist"]
        if not suffixes:
            return
        referer = self.headers.get("Referer")
        if referer is None or not referer.strip():
            raise ApiError(403, "missing Referer header")
        if not origin_allowed(referer, suffixes):
            raise ApiError(403, "Referer origin not allowed")

    def _reject_origin_with_body(self):
        """Return True (after replying 403) if the origin check fails."""
        try:
            self._check_origin()
        except ApiError as e:
            try:
                self._read_body()
            except ApiError:
                pass
            self.close_connection = True
            self._error(e.status, e.message)
            return True
        return False

    def _endpoint(self, ds_id):
        path = f"/datasets/{ds_id}"
        if not CONFIG["require_tls"]:
            return path
        host = (self.headers.get("Host") or "").strip()
        if not host:
            addr, port = self.server.server_address[:2]
            host = f"{addr}:{port}"
        return f"https://{host}{path}"

    def do_OPTIONS(self):  # noqa: N802
        try:
            self._check_origin()
        except ApiError as e:
            self._error(e.status, e.message)
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        try:
            self._check_origin()
            parts = urllib.parse.urlsplit(self.path)
            path = parts.path
            params = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
            if path in ("/convert", "/convert/"):
                self._send_json(200, self.handle_convert(params))
                return
            m = EXPORT_RE.match(path)
            if m:
                self.handle_export(urllib.parse.unquote(m.group(1)), params)
                return
            m = DATASET_RE.match(path)
            if m:
                self._send_json(200, self.handle_dataset(
                    urllib.parse.unquote(m.group(1)), params))
                return
            raise ApiError(404, f"route not found: {path}")
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - safety net
            self._error(500, f"internal error: {e}")

    do_HEAD = do_GET

    def _read_body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            chunks, size = [], 0
            while True:
                line = self.rfile.readline(65537)
                try:
                    n = int(line.split(b";")[0].strip() or b"0", 16)
                except ValueError:
                    raise ApiError(400, "malformed chunked body")
                if n == 0:
                    while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                        pass
                    break
                size += n
                if size > MAX_BYTES:
                    raise ApiError(400, "upload too large")
                chunks.append(self.rfile.read(n))
                self.rfile.readline(65537)
            return b"".join(chunks)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "invalid Content-Length")
        if length < 0:
            raise ApiError(400, "invalid Content-Length")
        if length > MAX_BYTES:
            raise ApiError(400, "upload too large")
        return self.rfile.read(length) if length else b""

    def do_POST(self):  # noqa: N802
        if self._reject_origin_with_body():
            return
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path not in ("/upload", "/upload/"):
                # Drain the body so the connection stays usable.
                try:
                    self._read_body()
                except ApiError:
                    self.close_connection = True
                self._method_not_allowed()
                return
            try:
                body = self._read_body()
            except ApiError:
                self.close_connection = True
                raise
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query,
                                           keep_blank_values=True)
            self._send_json(200, self.handle_upload(body, params))
        except ApiError as e:
            self._error(e.status, e.message)
        except Exception as e:  # pragma: no cover - safety net
            self._error(500, f"internal error: {e}")

    def _method_not_allowed(self):
        if self._reject_origin_with_body():
            return
        self._error(405, f"method {self.command} not allowed")

    do_PUT = do_DELETE = do_PATCH = _method_not_allowed

    @staticmethod
    def _charset_param(params):
        """Return ``(charset, error)``.

        Charset errors are deferred: ``charset`` only applies to text CSV
        sources, so an invalid value must be ignored for spreadsheets.
        """
        if "charset" not in params:
            return None, None
        raw = params["charset"][0].strip()
        if not raw:
            return None, ApiError(400, "malformed charset: empty")
        try:
            return validate_charset(raw), None
        except ApiError as e:
            return None, e

    @staticmethod
    def _parse_with_charset(data, charset, charset_error, name):
        if charset_error is not None and detect_format(data, name) == "csv":
            raise charset_error
        return parse_source(data, charset, name)

    def handle_convert(self, params):
        source = params.get("source", [""])[0].strip()
        if not source:
            raise ApiError(400, "missing required parameter: source")
        validate_url(source)
        forced = params.get("force", [])
        if len(forced) > 1:
            raise ApiError(400, "parameter 'force' may be given at most once")
        force = bool(forced)
        # Only the exact query ``enrich=yes`` enables enrichment.
        enrich = params.get("enrich", []) == ["yes"]
        charset, charset_error = self._charset_param(params)
        use_cache = CACHE_SETTINGS["enabled"]
        cached = None
        if use_cache and not force:
            with CACHE_LOCK:
                cached = CACHE.get(source)
            if (cached is not None and STORE.get(cached[0]) is not None
                    and (not enrich or STORE.get_meta(cached[0]) is not None)):
                cached_id, cached_format = cached
                # charset only applies to text CSV sources: an invalid value
                # is still rejected for cached CSV data, ignored otherwise.
                if charset_error is not None and cached_format == "csv":
                    raise charset_error
                return {"ok": True, "endpoint": self._endpoint(cached_id)}
        try:
            data = fetch(source)
        except ApiError:
            if charset_error is not None:
                raise charset_error
            raise
        check_source_size(data)
        columns, rows, rowids, raw = self._parse_with_charset(
            data, charset, charset_error, source)
        # The dataset id is derived from the source URL only: re-ingestion
        # (forced refresh, enrichment upgrade, cache disabled) replaces the
        # data and enrichment metadata stored behind the same endpoint.
        ds_id = dataset_id(source)
        fmt = detect_format(data, source)
        meta = None
        if enrich:
            try:
                meta = compute_enrichment(fmt, columns, rows, raw)
            except ApiError:
                raise
            except Exception as e:
                raise ApiError(500, f"enrichment failed: {e}")
        if use_cache:
            with CACHE_LOCK:
                STORE.put(ds_id, columns, rows, rowids, raw, meta)
                CACHE[source] = (ds_id, fmt)
                if force:
                    # A forced refresh answers with a refreshed endpoint,
                    # distinct from the cached one; the URL-derived endpoint
                    # (still the cache entry) serves the refreshed data too.
                    refreshed = refreshed_dataset_id(source, data)
                    STORE.put(refreshed, columns, rows, rowids, raw, meta)
                    return {"ok": True, "endpoint": self._endpoint(refreshed)}
        else:
            STORE.put(ds_id, columns, rows, rowids, raw, meta)
        return {"ok": True, "endpoint": self._endpoint(ds_id)}

    def handle_upload(self, body, params):
        ctype, ct_params = _header_params(self.headers.get("Content-Type", ""))
        if not MULTIPART_RE.match(ctype):
            raise ApiError(415, "upload requires a multipart/form-data request")
        parts = parse_multipart(body, ct_params.get("boundary"))
        chosen = None
        for wanted in ("file", "attachment"):
            chosen = next((p for p in parts if p[0] == wanted), None)
            if chosen is not None:
                break
        if chosen is None:
            raise ApiError(400, "missing file field: expected 'file' or 'attachment'")
        _, filename, data = chosen
        check_source_size(data)
        charset, charset_error = self._charset_param(params)
        columns, rows, rowids, raw = self._parse_with_charset(
            data, charset, charset_error, filename or "")
        ds_id = "u" + hashlib.sha256(data).hexdigest()[:15]
        STORE.put(ds_id, columns, rows, rowids, raw)
        return {"ok": True, "endpoint": self._endpoint(ds_id)}

    def handle_export(self, ds_id, params):
        columns, _, _, page = query_dataset(ds_id, params, time.perf_counter())
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\r\n")
        writer.writerow(columns)
        for _, _, cells in page:
            writer.writerow(cells)
        body = out.getvalue().encode("utf-8")
        self._send_bytes(200, body, "text/csv", [
            ("Content-Disposition", f'attachment; filename="{ds_id}.csv"'),
        ])

    def handle_dataset(self, ds_id, params=None):
        started = time.perf_counter()
        columns, opts, total, page = query_dataset(ds_id, params, started)

        if opts["shape"] == "objects":
            result_rows = []
            for rowid, row, _ in page:
                obj = {}
                if not opts["hide_rowid"]:
                    obj["rowid"] = rowid
                for name, value in zip(columns, row):
                    obj[name] = value
                result_rows.append(obj)
        else:
            result_rows = [list(row) for _, row, _ in page]

        elapsed = max(0.0, (time.perf_counter() - started) * 1000.0)
        result = {
            "ok": True,
            "columns": list(columns),
            "rows": result_rows,
        }
        if not opts["hide_total"]:
            result["total"] = total
        result["query_ms"] = round(elapsed, 3)
        meta = STORE.get_meta(ds_id)
        if meta:
            for key in ("dataset_summary", "column_details"):
                if key in meta:
                    result[key] = meta[key]
        return result


CONTROL_PARAMS = ("_size", "_offset", "_shape", "_sort", "_sort_desc", "_rowid", "_total")
NON_NEG_INT_RE = re.compile(r"[0-9]+")


def _parse_int(name, raw, minimum):
    if not NON_NEG_INT_RE.fullmatch(raw) or int(raw) < minimum:
        kind = "positive" if minimum > 0 else "non-negative"
        raise ApiError(400, f"{name} must be a {kind} integer, got {raw!r}")
    return int(raw)


def parse_controls(params, columns):
    for name in CONTROL_PARAMS:
        if len(params.get(name, [])) > 1:
            raise ApiError(400, f"parameter {name} may only be given once")

    def single(name):
        values = params.get(name)
        return values[0] if values else None

    opts = {"size": ROW_LIMIT, "offset": 0, "shape": "lists", "sort_col": None,
            "sort_desc": False, "hide_rowid": False, "hide_total": False}

    raw = single("_size")
    if raw is not None:
        opts["size"] = _parse_int("_size", raw, 1)
    raw = single("_offset")
    if raw is not None:
        opts["offset"] = _parse_int("_offset", raw, 0)

    raw = single("_shape")
    if raw is not None:
        if raw not in ("lists", "objects"):
            raise ApiError(400, f"_shape must be 'lists' or 'objects', got {raw!r}")
        opts["shape"] = raw

    sort_asc, sort_desc = single("_sort"), single("_sort_desc")
    for name, value in (("_sort", sort_asc), ("_sort_desc", sort_desc)):
        if value is None:
            continue
        if value == "":
            raise ApiError(400, f"{name} requires a column name")
        if value not in columns:
            raise ApiError(400, f"{name}: unknown column {value!r}")
    if sort_desc is not None:
        opts["sort_col"], opts["sort_desc"] = sort_desc, True
    elif sort_asc is not None:
        opts["sort_col"] = sort_asc

    for name, key in (("_rowid", "hide_rowid"), ("_total", "hide_total")):
        raw = single(name)
        if raw is not None:
            if raw != "hide":
                raise ApiError(400, f"{name} only accepts 'hide', got {raw!r}")
            opts[key] = True
    return opts


COMPARATORS = ("exact", "contains", "less", "greater")
QUERY_TIMEOUT = 5.0


def _to_float(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def parse_filters(params, columns):
    """Return a list of (column_index, comparator, value) filters.

    Filter params look like ``<column>__<comparator>=<value>``; params whose
    name starts with ``_`` are controls and params without ``__`` are ignored.
    """
    filters = []
    for key in sorted(params):
        if key.startswith("_") or "__" not in key:
            continue
        column, comparator = key.rsplit("__", 1)
        if comparator not in COMPARATORS:
            raise ApiError(400, f"invalid comparator {comparator!r} in {key!r}; "
                                f"expected one of {', '.join(COMPARATORS)}")
        if column not in columns:
            raise ApiError(400, f"unknown filter column {column!r}")
        values = params[key]
        if len(values) > 1:
            raise ApiError(400, f"duplicate filter parameter {key!r}")
        value = values[0]
        if comparator in ("less", "greater"):
            number = _to_float(value)
            if number is None:
                raise ApiError(400, f"{key} requires a numeric value, got {value!r}")
            value = number
        filters.append((columns.index(column), comparator, value))
    return filters


def _matches(cell, comparator, value):
    if comparator == "exact":
        return cell == value
    if comparator == "contains":
        return value in cell
    number = _to_float(cell)
    if number is None:
        return False
    if comparator == "less":
        return number < value
    return number > value


def apply_filters(filters, rowids, rows, raw, started):
    """Return (rowid, row) pairs matching every filter (AND)."""
    if not filters:
        return list(zip(rowids, rows, raw))
    deadline = started + QUERY_TIMEOUT
    result = []
    for i, (rowid, row, cells) in enumerate(zip(rowids, rows, raw)):
        if i % 1024 == 0 and time.perf_counter() > deadline:
            raise ApiError(400, "query timed out")
        if all(_matches(cells[idx], comp, val) for idx, comp, val in filters):
            result.append((rowid, row, cells))
    return result


def sort_key(value):
    # Numbers sort before text; values of the same kind compare naturally.
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, value, "")
    return (1, 0, str(value))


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
            STORE.configure(config["storage_dir"])
        except ValueError as e:
            print(f"datagate: invalid configuration: {e}", file=sys.stderr)
            return 2
        except OSError as e:
            print(f"datagate: cannot use storage directory: {e}", file=sys.stderr)
            return 2
        CONFIG.update(config)
        CACHE_SETTINGS["enabled"] = config["cache_enabled"]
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
