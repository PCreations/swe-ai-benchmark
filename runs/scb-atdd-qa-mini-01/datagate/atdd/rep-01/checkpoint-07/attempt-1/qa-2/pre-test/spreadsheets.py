"""Minimal stdlib readers for .xlsx (Office Open XML) and .xls (BIFF8 in OLE2) workbooks.

Only the first worksheet is read. Each reader returns a list of rows, each row a
list of cell values (str, int, float or None for empty).
"""
import io
import posixpath
import re
import struct
import zipfile
import xml.etree.ElementTree as ET

OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")
ZIP_MAGIC = b"PK\x03\x04"


class SpreadsheetError(Exception):
    pass


def sniff(data):
    if data.startswith(OLE_MAGIC):
        return "xls"
    if data.startswith(ZIP_MAGIC):
        return "xlsx"
    return None


def _num(value):
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return int(value)
    return value


# ---------------------------------------------------------------- xlsx

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _text(el):
    """Concatenate all <t> descendants (handles rich text runs)."""
    return "".join(t.text or "" for t in el.iter() if _local(t.tag) == "t")


_COL_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


def _col_index(ref):
    m = _COL_RE.match(ref or "")
    if not m:
        return None
    n = 0
    for ch in m.group(1).upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def read_xlsx(data):
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names:
            raise SpreadsheetError("zip archive is not an xlsx workbook")
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        sheets = [el for el in wb.iter() if _local(el.tag) == "sheet"]
        if not sheets:
            raise SpreadsheetError("workbook has no worksheets")
        first = sheets[0]
        rid = None
        for k, v in first.attrib.items():
            if _local(k) == "id":
                rid = v
        target = None
        if rid and "xl/_rels/workbook.xml.rels" in names:
            rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels.iter():
                if _local(rel.tag) == "Relationship" and rel.get("Id") == rid:
                    target = rel.get("Target")
        if target is None:
            target = "worksheets/sheet1.xml"
        if target.startswith("/"):
            path = target.lstrip("/")
        else:
            path = posixpath.normpath(posixpath.join("xl", target))
        if path not in names:
            raise SpreadsheetError("worksheet part missing: %s" % path)
        shared = []
        if "xl/sharedStrings.xml" in names:
            sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            shared = [_text(si) for si in sst if _local(si.tag) == "si"]
        sheet = ET.fromstring(zf.read(path))
    except SpreadsheetError:
        raise
    except (zipfile.BadZipFile, ET.ParseError, KeyError, ValueError, OSError) as e:
        raise SpreadsheetError("cannot read xlsx: %s" % e)

    rows = {}
    next_row = 0
    for row_el in sheet.iter():
        if _local(row_el.tag) != "row":
            continue
        r = row_el.get("r")
        rindex = int(r) - 1 if r and r.isdigit() else next_row
        next_row = rindex + 1
        cells = {}
        next_col = 0
        for c in row_el:
            if _local(c.tag) != "c":
                continue
            ci = _col_index(c.get("r"))
            if ci is None:
                ci = next_col
            next_col = ci + 1
            t = c.get("t", "n")
            v_el = None
            is_el = None
            for child in c:
                name = _local(child.tag)
                if name == "v":
                    v_el = child
                elif name == "is":
                    is_el = child
            raw = v_el.text if v_el is not None else None
            if t == "s":
                try:
                    value = shared[int(raw)]
                except (TypeError, ValueError, IndexError):
                    value = None
            elif t == "inlineStr":
                value = _text(is_el) if is_el is not None else None
            elif t in ("str", "e"):
                value = raw
            elif t == "b":
                value = None if raw is None else ("TRUE" if raw.strip() == "1" else "FALSE")
            else:
                if raw is None or raw.strip() == "":
                    value = None
                else:
                    try:
                        value = _num(float(raw))
                    except ValueError:
                        value = raw
            cells[ci] = value
        rows[rindex] = cells
    return _grid(rows)


def _grid(rows):
    out = []
    for rindex in sorted(rows):
        cells = rows[rindex]
        if not cells:
            continue
        width = max(cells) + 1
        out.append([cells.get(i) for i in range(width)])
    return out


# ---------------------------------------------------------------- xls (OLE2)

FREESECT, ENDOFCHAIN = 0xFFFFFFFF, 0xFFFFFFFE


def _ole_stream(data, names=("Workbook", "Book")):
    if len(data) < 512:
        raise SpreadsheetError("truncated OLE file")
    sec_shift, mini_shift = struct.unpack_from("<HH", data, 30)
    if not (7 <= sec_shift <= 16) or mini_shift > sec_shift:
        raise SpreadsheetError("bad OLE header")
    sec = 1 << sec_shift
    mini = 1 << mini_shift
    (n_fat, first_dir, _tx, mini_cutoff, first_minifat, n_minifat,
     first_difat, n_difat) = struct.unpack_from("<IIIIIIII", data, 44)
    base = sec if sec > 512 else 512

    def sector(i):
        off = base + i * sec
        if off + sec > len(data) + sec:  # allow a short final sector
            raise SpreadsheetError("sector out of range")
        return data[off:off + sec]

    difat = list(struct.unpack_from("<109I", data, 76))
    cur, guard = first_difat, 0
    while cur not in (FREESECT, ENDOFCHAIN) and guard < max(n_difat, 1) + 1000:
        s = sector(cur)
        entries = struct.unpack("<%dI" % (sec // 4), s.ljust(sec, b"\0"))
        difat.extend(entries[:-1])
        cur = entries[-1]
        guard += 1
    fat = []
    for f in difat:
        if f in (FREESECT, ENDOFCHAIN) or len(fat) >= n_fat * (sec // 4):
            continue
        fat.extend(struct.unpack("<%dI" % (sec // 4), sector(f).ljust(sec, b"\0")))

    def chain(start, table):
        seen = set()
        out = []
        cur = start
        while cur not in (FREESECT, ENDOFCHAIN) and cur < len(table):
            if cur in seen:
                raise SpreadsheetError("cyclic OLE chain")
            seen.add(cur)
            out.append(cur)
            cur = table[cur]
        return out

    def read_chain(start):
        return b"".join(sector(i) for i in chain(start, fat))

    directory = read_chain(first_dir)
    entries = []
    for off in range(0, len(directory) - 127, 128):
        e = directory[off:off + 128]
        nlen = struct.unpack_from("<H", e, 64)[0]
        name = e[:max(0, nlen - 2)].decode("utf-16-le", "replace")
        typ = e[66]
        start, size = struct.unpack_from("<IQ", e, 116)
        entries.append((name, typ, start, size))
    if not entries:
        raise SpreadsheetError("empty OLE directory")
    root = entries[0]
    for name, typ, start, size in entries:
        if typ == 2 and name in names:
            if sec_shift == 9:
                size &= 0xFFFFFFFF
            if size < mini_cutoff:
                ministream = read_chain(root[2])
                minifat = []
                for i in chain(first_minifat, fat):
                    minifat.extend(struct.unpack("<%dI" % (sec // 4), sector(i).ljust(sec, b"\0")))
                buf = b"".join(ministream[i * mini:(i + 1) * mini] for i in chain(start, minifat))
            else:
                buf = read_chain(start)
            return buf[:size]
    raise SpreadsheetError("no Workbook stream in OLE file")


# ---------------------------------------------------------------- xls (BIFF8)

def _records(stream, pos=0):
    n = len(stream)
    while pos + 4 <= n:
        rtype, rlen = struct.unpack_from("<HH", stream, pos)
        yield pos, rtype, stream[pos + 4:pos + 4 + rlen]
        pos += 4 + rlen


class _Segments:
    """Reader over a record body split across CONTINUE records."""

    def __init__(self, parts):
        self.parts = parts
        self.i = 0
        self.pos = 0

    def _ensure(self):
        while self.i < len(self.parts) and self.pos >= len(self.parts[self.i]):
            self.i += 1
            self.pos = 0
        if self.i >= len(self.parts):
            raise SpreadsheetError("truncated string table")

    def read(self, n):
        out = b""
        while n > 0:
            self._ensure()
            part = self.parts[self.i]
            take = min(n, len(part) - self.pos)
            out += part[self.pos:self.pos + take]
            self.pos += take
            n -= take
        return out

    def read_chars(self, count, high):
        chars = []
        while count > 0:
            self._ensure()
            part = self.parts[self.i]
            width = 2 if high else 1
            avail = (len(part) - self.pos) // width
            if avail == 0:
                # Continuation: next part begins with a fresh flags byte.
                self.i += 1
                self.pos = 0
                high = self.read(1)[0] & 1
                continue
            take = min(count, avail)
            raw = part[self.pos:self.pos + take * width]
            self.pos += take * width
            chars.append(raw.decode("utf-16-le" if high else "latin-1"))
            count -= take
            if count > 0 and self.pos >= len(part):
                self.i += 1
                self.pos = 0
                if self.i < len(self.parts):
                    high = self.read(1)[0] & 1
        return "".join(chars)


def _unicode_string(seg, len_bytes=2):
    cch = struct.unpack("<H" if len_bytes == 2 else "<B", seg.read(len_bytes))[0]
    flags = seg.read(1)[0]
    runs = struct.unpack("<H", seg.read(2))[0] if flags & 0x08 else 0
    ext = struct.unpack("<I", seg.read(4))[0] if flags & 0x04 else 0
    s = seg.read_chars(cch, flags & 1)
    if runs:
        seg.read(4 * runs)
    if ext:
        seg.read(ext)
    return s


def _rk(value):
    if value & 0x02:
        v = value >> 2
        if v & (1 << 29):
            v -= 1 << 30
        num = v
    else:
        num = struct.unpack("<d", struct.pack("<Q", (value & 0xFFFFFFFC) << 32))[0]
    if value & 0x01:
        num = num / 100.0
    return _num(float(num)) if isinstance(num, float) or value & 0x01 else num


def read_xls(data):
    try:
        stream = _ole_stream(data)
        return _read_biff(stream)
    except SpreadsheetError:
        raise
    except (struct.error, IndexError, ValueError, UnicodeDecodeError) as e:
        raise SpreadsheetError("cannot read xls: %s" % e)


def _read_biff(stream):
    recs = list(_records(stream))
    if not recs or recs[0][1] != 0x0809:
        raise SpreadsheetError("not a BIFF workbook")
    version = struct.unpack_from("<H", recs[0][2], 0)[0]
    if version != 0x0600:
        raise SpreadsheetError("unsupported xls version (only BIFF8 is supported)")
    sheet_offsets = []
    sst = []
    i = 0
    while i < len(recs):
        pos, rtype, body = recs[i]
        if rtype == 0x0085:
            off = struct.unpack_from("<I", body, 0)[0]
            kind = body[5]
            if kind == 0:
                sheet_offsets.append(off)
        elif rtype == 0x00FC:
            parts = [body]
            j = i + 1
            while j < len(recs) and recs[j][1] == 0x003C:
                parts.append(recs[j][2])
                j += 1
            seg = _Segments(parts)
            seg.read(4)
            unique = struct.unpack("<I", seg.read(4))[0]
            for _ in range(unique):
                sst.append(_unicode_string(seg))
            i = j
            continue
        elif rtype == 0x000A:
            break
        i += 1
    if not sheet_offsets:
        raise SpreadsheetError("workbook has no worksheets")
    rows = {}

    def put(r, c, v):
        rows.setdefault(r, {})[c] = v

    pending_formula = None
    for pos, rtype, body in _records(stream, sheet_offsets[0]):
        if rtype == 0x000A:
            break
        if rtype == 0x0203:  # NUMBER
            r, c = struct.unpack_from("<HH", body, 0)
            put(r, c, _num(struct.unpack_from("<d", body, 6)[0]))
        elif rtype == 0x027E:  # RK
            r, c = struct.unpack_from("<HH", body, 0)
            put(r, c, _rk(struct.unpack_from("<I", body, 6)[0]))
        elif rtype == 0x00BD:  # MULRK
            r, c = struct.unpack_from("<HH", body, 0)
            n = (len(body) - 6) // 6
            for k in range(n):
                put(r, c + k, _rk(struct.unpack_from("<I", body, 4 + k * 6 + 2)[0]))
        elif rtype == 0x00FD:  # LABELSST
            r, c, _xf, idx = struct.unpack_from("<HHHI", body, 0)
            put(r, c, sst[idx] if idx < len(sst) else None)
        elif rtype == 0x0204:  # LABEL
            r, c = struct.unpack_from("<HH", body, 0)
            put(r, c, _unicode_string(_Segments([body[6:]])))
        elif rtype == 0x0205:  # BOOLERR
            r, c = struct.unpack_from("<HH", body, 0)
            val, is_err = body[6], body[7]
            if not is_err:
                put(r, c, "TRUE" if val else "FALSE")
        elif rtype == 0x0006:  # FORMULA (cached result)
            r, c = struct.unpack_from("<HH", body, 0)
            res = body[6:14]
            if res[6:8] == b"\xff\xff":
                kind = res[0]
                if kind == 0:
                    pending_formula = (r, c)
                elif kind == 1:
                    put(r, c, "TRUE" if res[2] else "FALSE")
            else:
                put(r, c, _num(struct.unpack("<d", res)[0]))
        elif rtype == 0x0207 and pending_formula:  # STRING (formula result)
            put(*pending_formula, _unicode_string(_Segments([body])))
            pending_formula = None
    return _grid(rows)
