"""Stdlib-only readers for the first worksheet of .xlsx and .xls workbooks.

Both readers return a list of rows; each row is a list of cells where a
cell is None (empty), str, int, float or bool.  Formulas are not evaluated:
the cached result stored in the file (if any) is used.
"""

import io
import posixpath
import re
import struct
import zipfile
import xml.etree.ElementTree as ET

OLE_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
ZIP_MAGIC = b"PK\x03\x04"


class SheetError(Exception):
    """Raised when a workbook cannot be read."""


def sniff(data):
    if data.startswith(ZIP_MAGIC):
        return "xlsx"
    if data.startswith(OLE_MAGIC):
        return "xls"
    return None


def read_first_sheet(data):
    kind = sniff(data)
    if kind == "xlsx":
        return read_xlsx(data)
    if kind == "xls":
        return read_xls(data)
    raise SheetError("not a spreadsheet")


# --------------------------------------------------------------------- xlsx

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _children(elem, name):
    return [c for c in elem if _local(c.tag) == name]


def _text_of(elem):
    """Concatenate <t> text of a string item, ignoring phonetic runs."""
    parts = []
    for child in elem:
        name = _local(child.tag)
        if name == "t":
            parts.append(child.text or "")
        elif name == "r":
            for t in _children(child, "t"):
                parts.append(t.text or "")
    return "".join(parts)


_REF_RE = re.compile(r"^\$?([A-Za-z]+)\$?(\d+)$")


def _col_index(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _number(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return text
    return value


def read_xlsx(data):
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        names = set(zf.namelist())
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise SheetError(f"invalid xlsx archive: {exc}")

    def load(name):
        try:
            return ET.fromstring(zf.read(name))
        except KeyError:
            raise SheetError(f"missing part {name}")
        except (ET.ParseError, zipfile.BadZipFile, OSError, ValueError, RuntimeError) as exc:
            raise SheetError(f"invalid xlsx part {name}: {exc}")

    workbook_name = None
    if "_rels/.rels" in names:
        for rel in load("_rels/.rels"):
            if rel.get("Type", "").endswith("/officeDocument"):
                workbook_name = rel.get("Target", "").lstrip("/")
                break
    if not workbook_name or workbook_name not in names:
        workbook_name = "xl/workbook.xml"
    if workbook_name not in names:
        raise SheetError("not an xlsx workbook")
    base = posixpath.dirname(workbook_name)

    workbook = load(workbook_name)
    sheet_rid = None
    for elem in workbook.iter():
        if _local(elem.tag) == "sheet":
            for key, value in elem.attrib.items():
                if _local(key) == "id":
                    sheet_rid = value
            break
    else:
        raise SheetError("workbook has no worksheets")

    rels_name = posixpath.join(base, "_rels", posixpath.basename(workbook_name) + ".rels")
    targets = {}
    shared_name = None
    if rels_name in names:
        for rel in load(rels_name):
            target = rel.get("Target", "")
            if target.startswith("/"):
                full = target.lstrip("/")
            else:
                full = posixpath.normpath(posixpath.join(base, target))
            targets[rel.get("Id")] = full
            if rel.get("Type", "").endswith("/sharedStrings"):
                shared_name = full
    sheet_name = targets.get(sheet_rid)
    if not sheet_name or sheet_name not in names:
        sheet_name = posixpath.join(base, "worksheets", "sheet1.xml")
    if sheet_name not in names:
        raise SheetError("first worksheet not found")
    if shared_name is None or shared_name not in names:
        shared_name = posixpath.join(base, "sharedStrings.xml")

    shared = []
    if shared_name in names:
        shared = [_text_of(si) for si in load(shared_name) if _local(si.tag) == "si"]

    sheet = load(sheet_name)
    cells = {}
    next_row = 0
    for row in sheet.iter():
        if _local(row.tag) != "row":
            continue
        r_attr = row.get("r")
        r = int(r_attr) - 1 if r_attr and r_attr.isdigit() else next_row
        next_row = r + 1
        next_col = 0
        for c in _children(row, "c"):
            ref = c.get("r")
            m = _REF_RE.match(ref) if ref else None
            col = _col_index(m.group(1)) if m else next_col
            next_col = col + 1
            ctype = c.get("t", "n")
            v = None
            for child in c:
                if _local(child.tag) == "v":
                    v = child.text
            if ctype == "s":
                try:
                    value = shared[int(v)]
                except (TypeError, ValueError, IndexError):
                    value = None
            elif ctype == "inlineStr":
                value = "".join(_text_of(is_) for is_ in _children(c, "is"))
            elif ctype in ("str", "e"):
                value = v
            elif ctype == "b":
                value = None if v is None else v.strip() in ("1", "true")
            else:
                value = None if v is None else _number(v)
            if value is not None:
                cells[(r, col)] = value
    return _grid(cells)


def _grid(cells):
    if not cells:
        return []
    nrows = max(r for r, _ in cells) + 1
    ncols = max(c for _, c in cells) + 1
    rows = [[None] * ncols for _ in range(nrows)]
    for (r, c), value in cells.items():
        rows[r][c] = value
    return rows


# --------------------------------------------------------------------- OLE2 compound file

ENDOFCHAIN = 0xFFFFFFFE
FREESECT = 0xFFFFFFFF


def _ole_streams(data):
    if len(data) < 512 or not data.startswith(OLE_MAGIC):
        raise SheetError("not an OLE2 compound file")
    sec_shift, mini_shift = struct.unpack_from("<HH", data, 0x1E)
    if not 7 <= sec_shift <= 16 or mini_shift >= sec_shift:
        raise SheetError("invalid OLE2 header")
    sec_size = 1 << sec_shift
    mini_size = 1 << mini_shift
    (n_fat, first_dir, _, mini_cutoff, first_minifat, n_minifat,
     first_difat, n_difat) = struct.unpack_from("<IIIIIIII", data, 0x2C)
    difat = list(struct.unpack_from("<109I", data, 0x4C))
    nsec = (len(data) - sec_size) // sec_size + 1

    def sector(i):
        off = sec_size + i * sec_size
        if i >= nsec or off >= len(data):
            raise SheetError("sector out of range")
        return data[off:off + sec_size].ljust(sec_size, b"\x00")

    per = sec_size // 4
    s = first_difat
    seen = set()
    while s not in (ENDOFCHAIN, FREESECT) and s not in seen and len(seen) <= nsec:
        seen.add(s)
        vals = struct.unpack("<%dI" % per, sector(s))
        difat.extend(vals[:-1])
        s = vals[-1]
    fat = []
    for s in difat:
        if s in (ENDOFCHAIN, FREESECT) or len(fat) >= n_fat * per:
            continue
        fat.extend(struct.unpack("<%dI" % per, sector(s)))

    def chain(start, table, limit):
        out = []
        s = start
        seen = set()
        while s < 0xFFFFFFFA:
            if s in seen or s >= len(table) or len(out) > limit:
                raise SheetError("corrupt sector chain")
            seen.add(s)
            out.append(s)
            s = table[s]
        return out

    def read_chain(start):
        return b"".join(sector(s) for s in chain(start, fat, nsec))

    directory = read_chain(first_dir)
    entries = []
    for off in range(0, len(directory) - 127, 128):
        e = directory[off:off + 128]
        name_len = struct.unpack_from("<H", e, 64)[0]
        name = e[:max(0, min(name_len, 64) - 2)].decode("utf-16-le", "replace")
        etype = e[66]
        start, size = struct.unpack_from("<II", e, 116)
        entries.append((name, etype, start, size))
    if not entries:
        raise SheetError("empty OLE2 directory")

    root = entries[0]
    ministream = b""
    minifat = []
    if root[1] == 5 and root[2] not in (ENDOFCHAIN, FREESECT):
        ministream = read_chain(root[2])
    if first_minifat not in (ENDOFCHAIN, FREESECT):
        raw = read_chain(first_minifat)
        minifat = list(struct.unpack("<%dI" % (len(raw) // 4), raw))

    def open_stream(entry):
        _, _, start, size = entry
        if size < mini_cutoff:
            parts = []
            for s in chain(start, minifat, len(ministream) // mini_size + 1):
                parts.append(ministream[s * mini_size:(s + 1) * mini_size])
            return b"".join(parts)[:size]
        return read_chain(start)[:size]

    return entries, open_stream


# --------------------------------------------------------------------- BIFF

def _records(stream, offset):
    pos = offset
    n = len(stream)
    while pos + 4 <= n:
        rtype, length = struct.unpack_from("<HH", stream, pos)
        body = stream[pos + 4:pos + 4 + length]
        yield rtype, body
        pos += 4 + length
        if rtype == 0x000A:  # EOF
            return


class _Chunks:
    """Reads across a record and its CONTINUE records (for SST strings)."""

    def __init__(self, chunks):
        self.chunks = [c for c in chunks]
        self.ci = 0
        self.pos = 0

    def _advance(self):
        while self.ci < len(self.chunks) and self.pos >= len(self.chunks[self.ci]):
            self.ci += 1
            self.pos = 0
        if self.ci >= len(self.chunks):
            raise SheetError("truncated string table")

    def read(self, n):
        out = b""
        while n > 0:
            self._advance()
            chunk = self.chunks[self.ci]
            take = min(n, len(chunk) - self.pos)
            out += chunk[self.pos:self.pos + take]
            self.pos += take
            n -= take
        return out

    def read_chars(self, count, high):
        parts = []
        while count > 0:
            if self.ci >= len(self.chunks) or self.pos >= len(self.chunks[self.ci]):
                # string continues in the next CONTINUE record with a new flag byte
                self.ci += 1
                self.pos = 0
                if self.ci >= len(self.chunks) or not self.chunks[self.ci]:
                    raise SheetError("truncated string table")
                high = self.chunks[self.ci][0] & 1
                self.pos = 1
            chunk = self.chunks[self.ci]
            width = 2 if high else 1
            avail = (len(chunk) - self.pos) // width
            take = min(count, avail)
            raw = chunk[self.pos:self.pos + take * width]
            parts.append(raw.decode("utf-16-le" if high else "latin-1", "replace"))
            self.pos += take * width
            count -= take
            if take == 0 and count > 0:
                self.pos = len(chunk)
        return "".join(parts)


def _read_sst(chunks):
    reader = _Chunks(chunks)
    _, unique = struct.unpack("<II", reader.read(8))
    strings = []
    for _ in range(unique):
        try:
            cch, flags = struct.unpack("<HB", reader.read(3))
            runs = struct.unpack("<H", reader.read(2))[0] if flags & 0x08 else 0
            ext = struct.unpack("<I", reader.read(4))[0] if flags & 0x04 else 0
            text = reader.read_chars(cch, flags & 0x01)
            if runs:
                reader.read(4 * runs)
            if ext:
                reader.read(ext)
        except (SheetError, struct.error):
            break
        strings.append(text)
    return strings


def _biff8_str(data, pos, lenlen=2):
    if lenlen == 2:
        cch = struct.unpack_from("<H", data, pos)[0]
    else:
        cch = data[pos]
    pos += lenlen
    flags = data[pos]
    pos += 1
    if flags & 0x08:
        pos += 2
    if flags & 0x04:
        pos += 4
    if flags & 0x01:
        return data[pos:pos + 2 * cch].decode("utf-16-le", "replace")
    return data[pos:pos + cch].decode("latin-1", "replace")


def _rk(value):
    if value & 0x02:
        n = value >> 2
        if n & 0x20000000:
            n -= 0x40000000
        result = float(n)
    else:
        result = struct.unpack("<d", struct.pack("<Q", (value & 0xFFFFFFFC) << 32))[0]
    if value & 0x01:
        result /= 100.0
    return result


def read_xls(data):
    entries, open_stream = _ole_streams(data)
    stream = None
    for wanted in ("workbook", "book"):
        for entry in entries:
            if entry[1] == 2 and entry[0].lower() == wanted:
                stream = open_stream(entry)
                break
        if stream is not None:
            break
    if stream is None:
        raise SheetError("no Workbook stream found")

    try:
        return _read_biff(stream)
    except struct.error as exc:
        raise SheetError(f"corrupt BIFF data: {exc}")


def _read_biff(stream):
    if len(stream) < 8:
        raise SheetError("empty workbook stream")
    rtype, _ = struct.unpack_from("<HH", stream, 0)
    if rtype not in (0x0809, 0x0409, 0x0209, 0x0009):
        raise SheetError("not a BIFF workbook")
    version = struct.unpack_from("<H", stream, 4)[0]
    biff8 = version >= 0x0600
    codec = "cp1252"

    sheets = []
    sst = []
    records = list(_records(stream, 0))
    i = 0
    while i < len(records):
        rtype, body = records[i]
        if rtype == 0x0042 and len(body) >= 2:
            cp = struct.unpack_from("<H", body)[0]
            if cp not in (1200, 0x8000, 0x8001, 32768):
                codec = f"cp{cp}"
        elif rtype == 0x0085:
            offset = struct.unpack_from("<I", body)[0]
            kind = body[5] if len(body) > 5 else 0
            if biff8:
                name = _biff8_str(body, 6, lenlen=1)
            else:
                name = body[7:7 + body[6]].decode(codec, "replace")
            sheets.append((offset, kind, name))
        elif rtype == 0x00FC:
            chunks = [body]
            while i + 1 < len(records) and records[i + 1][0] == 0x003C:
                i += 1
                chunks.append(records[i][1])
            sst = _read_sst(chunks)
        i += 1

    worksheets = [s for s in sheets if s[1] == 0] or sheets
    if not worksheets:
        raise SheetError("workbook has no worksheets")
    offset = worksheets[0][0]
    if offset >= len(stream):
        raise SheetError("worksheet offset out of range")

    def label(body, pos):
        if biff8:
            return _biff8_str(body, pos)
        cch = struct.unpack_from("<H", body, pos)[0]
        return body[pos + 2:pos + 2 + cch].decode(codec, "replace")

    cells = {}
    pending_formula = None
    first = True
    for rtype, body in _records(stream, offset):
        if first:
            first = False
            if rtype not in (0x0809, 0x0409, 0x0209, 0x0009):
                raise SheetError("invalid worksheet offset")
            continue
        if rtype == 0x00FD and len(body) >= 10:
            r, c, _, idx = struct.unpack_from("<HHHI", body)
            if idx < len(sst):
                cells[(r, c)] = sst[idx]
        elif rtype in (0x0204, 0x00D6) and len(body) >= 8:
            r, c = struct.unpack_from("<HH", body)
            cells[(r, c)] = label(body, 6)
        elif rtype == 0x0203 and len(body) >= 14:
            r, c, _, v = struct.unpack_from("<HHHd", body)
            cells[(r, c)] = v
        elif rtype == 0x027E and len(body) >= 10:
            r, c, _, v = struct.unpack_from("<HHHI", body)
            cells[(r, c)] = _rk(v)
        elif rtype == 0x00BD and len(body) >= 6:
            r, c = struct.unpack_from("<HH", body)
            pos = 4
            while pos + 6 <= len(body) - 2:
                _, v = struct.unpack_from("<HI", body, pos)
                cells[(r, c)] = _rk(v)
                c += 1
                pos += 6
        elif rtype == 0x0205 and len(body) >= 8:
            r, c, _, v, is_err = struct.unpack_from("<HHHBB", body)
            if not is_err:
                cells[(r, c)] = bool(v)
        elif rtype in (0x0006, 0x0406) and len(body) >= 14:
            r, c = struct.unpack_from("<HH", body)
            result = body[6:14]
            pending_formula = None
            if result[6:8] == b"\xff\xff":
                if result[0] == 0:
                    pending_formula = (r, c)
                elif result[0] == 1:
                    cells[(r, c)] = bool(result[2])
            else:
                cells[(r, c)] = struct.unpack("<d", result)[0]
        elif rtype == 0x0207 and pending_formula is not None:
            cells[pending_formula] = label(body, 0)
            pending_formula = None
    return _grid(cells)
