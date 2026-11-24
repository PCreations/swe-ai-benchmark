"""Minimal stdlib-only readers for the first worksheet of .xlsx and .xls files.

Both readers return a dict {(row_index, col_index): value} (0-based) where
value is a str, int, float, bool or None.  They raise SheetError on any
structural problem.
"""
import io
import posixpath
import re
import struct
import zipfile
import xml.etree.ElementTree as ET

OLE2_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
ZIP_MAGIC = b"PK\x03\x04"


class SheetError(Exception):
    pass


def detect(data):
    if data.startswith(ZIP_MAGIC):
        return "xlsx"
    if data.startswith(OLE2_MAGIC):
        return "xls"
    return None


def _num(value):
    if isinstance(value, float) and value.is_integer() and abs(value) < 2 ** 53:
        return int(value)
    return value


# ---------------------------------------------------------------- xlsx

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _children(elem, name):
    return [c for c in elem if _local(c.tag) == name]


def _text_of(elem):
    """Concatenate all <t> text under elem, skipping phonetic runs (<rPh>)."""
    out = []

    def walk(e):
        name = _local(e.tag)
        if name == "rPh":
            return
        if name == "t":
            out.append(e.text or "")
            return
        for c in e:
            walk(c)

    walk(elem)
    return "".join(out)


_REF_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


def _col_index(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _resolve(base_dir, target):
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(base_dir, target))


def read_xlsx(data):
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        names = set(zf.namelist())
    except (zipfile.BadZipFile, OSError, ValueError, EOFError) as e:
        raise SheetError(f"invalid xlsx file: {e}")
    try:
        return _read_xlsx(zf, names)
    except SheetError:
        raise
    except (KeyError, ET.ParseError, zipfile.BadZipFile, ValueError, OSError, EOFError,
            NotImplementedError, RuntimeError) as e:
        raise SheetError(f"invalid xlsx file: {e}")


def _find_workbook(zf, names):
    if "_rels/.rels" in names:
        root = ET.fromstring(zf.read("_rels/.rels"))
        for rel in root:
            if rel.get("Type", "").endswith("/officeDocument"):
                path = _resolve("", rel.get("Target", ""))
                if path in names:
                    return path
    if "xl/workbook.xml" in names:
        return "xl/workbook.xml"
    raise SheetError("not a spreadsheet: workbook part missing")


def _read_xlsx(zf, names):
    wb_path = _find_workbook(zf, names)
    wb_dir = posixpath.dirname(wb_path)
    rels_path = posixpath.join(wb_dir, "_rels", posixpath.basename(wb_path) + ".rels")
    rels = {}
    shared_path = None
    if rels_path in names:
        for rel in ET.fromstring(zf.read(rels_path)):
            target = _resolve(wb_dir, rel.get("Target", ""))
            rels[rel.get("Id")] = target
            if rel.get("Type", "").endswith("/sharedStrings"):
                shared_path = target
    if shared_path is None and posixpath.join(wb_dir, "sharedStrings.xml") in names:
        shared_path = posixpath.join(wb_dir, "sharedStrings.xml")

    wb = ET.fromstring(zf.read(wb_path))
    sheet_path = None
    for sheets in (e for e in wb if _local(e.tag) == "sheets"):
        for sheet in _children(sheets, "sheet"):
            rid = next((v for k, v in sheet.attrib.items() if _local(k) == "id"), None)
            if rid in rels:
                sheet_path = rels[rid]
            break
        break
    if sheet_path is None:
        fallback = posixpath.join(wb_dir, "worksheets", "sheet1.xml")
        if fallback in names:
            sheet_path = fallback
    if sheet_path is None or sheet_path not in names:
        raise SheetError("spreadsheet has no worksheet")

    shared = []
    if shared_path and shared_path in names:
        root = ET.fromstring(zf.read(shared_path))
        shared = [_text_of(si) for si in root if _local(si.tag) == "si"]

    ws = ET.fromstring(zf.read(sheet_path))
    cells = {}
    data_elem = next((e for e in ws if _local(e.tag) == "sheetData"), None)
    if data_elem is None:
        return cells
    next_row = 0
    for row in _children(data_elem, "row"):
        r = int(row.get("r")) - 1 if row.get("r") else next_row
        next_row = r + 1
        next_col = 0
        for c in _children(row, "c"):
            ref = c.get("r")
            m = _REF_RE.match(ref) if ref else None
            col = _col_index(m.group(1)) if m else next_col
            next_col = col + 1
            t = c.get("t", "n")
            v = next((e for e in c if _local(e.tag) == "v"), None)
            vtext = v.text if v is not None else None
            if t == "s":
                value = shared[int(vtext)] if vtext is not None else None
            elif t == "inlineStr":
                is_elem = next((e for e in c if _local(e.tag) == "is"), None)
                value = _text_of(is_elem) if is_elem is not None else None
            elif t in ("str", "e", "d"):
                value = vtext
            elif t == "b":
                value = None if vtext is None else vtext.strip() in ("1", "true")
            else:
                if vtext is None or vtext.strip() == "":
                    value = None
                else:
                    try:
                        value = _num(float(vtext))
                    except ValueError:
                        value = vtext
            if value is not None:
                cells[(r, col)] = value
    return cells


# ---------------------------------------------------------------- xls (OLE2 + BIFF8)

ENDOFCHAIN = 0xFFFFFFFE
FREESECT = 0xFFFFFFFF


class _CFB:
    def __init__(self, data):
        if len(data) < 512 or not data.startswith(OLE2_MAGIC):
            raise SheetError("invalid xls file")
        self.data = data
        self.ssize = 1 << struct.unpack_from("<H", data, 0x1E)[0]
        self.mssize = 1 << struct.unpack_from("<H", data, 0x20)[0]
        if self.ssize not in (512, 4096) or self.mssize > self.ssize:
            raise SheetError("invalid xls file: bad sector size")
        (n_fat, first_dir, _tx, self.cutoff, first_mfat, n_mfat, first_difat,
         n_difat) = struct.unpack_from("<IIIIIIII", data, 0x2C)
        difat = list(struct.unpack_from("<109I", data, 0x4C))
        sec = first_difat
        per = self.ssize // 4
        guard = 0
        while sec not in (ENDOFCHAIN, FREESECT) and guard < 10000:
            entries = struct.unpack_from(f"<{per}I", self._sector(sec))
            difat.extend(entries[:-1])
            sec = entries[-1]
            guard += 1
        fat_secs = [s for s in difat if s not in (ENDOFCHAIN, FREESECT)][:n_fat or None]
        self.fat = []
        for s in fat_secs:
            self.fat.extend(struct.unpack_from(f"<{per}I", self._sector(s)))
        dir_bytes = self._chain(first_dir)
        self.entries = []
        for off in range(0, len(dir_bytes) - 127, 128):
            e = dir_bytes[off:off + 128]
            nlen = struct.unpack_from("<H", e, 64)[0]
            name = e[:max(0, min(nlen, 64) - 2)].decode("utf-16-le", "replace")
            etype = e[66]
            start, size = struct.unpack_from("<II", e, 116)
            self.entries.append((name, etype, start, size))
        if not self.entries or self.entries[0][1] != 5:
            raise SheetError("invalid xls file: no root entry")
        root = self.entries[0]
        self.ministream = self._chain(root[2]) if root[2] not in (ENDOFCHAIN, FREESECT) else b""
        self.minifat = []
        if first_mfat not in (ENDOFCHAIN, FREESECT):
            mf = self._chain(first_mfat)
            self.minifat = list(struct.unpack_from(f"<{len(mf) // 4}I", mf))

    def _sector(self, n):
        off = (n + 1) * self.ssize
        if off + self.ssize > len(self.data):
            chunk = self.data[off:off + self.ssize]
            if not chunk:
                raise SheetError("invalid xls file: sector out of range")
            return chunk.ljust(self.ssize, b"\x00")
        return self.data[off:off + self.ssize]

    def _chain(self, start):
        out = []
        sec = start
        seen = set()
        while sec not in (ENDOFCHAIN, FREESECT):
            if sec in seen or sec >= len(self.fat):
                raise SheetError("invalid xls file: broken sector chain")
            seen.add(sec)
            out.append(self._sector(sec))
            sec = self.fat[sec]
        return b"".join(out)

    def _minichain(self, start):
        out = []
        sec = start
        seen = set()
        while sec not in (ENDOFCHAIN, FREESECT):
            if sec in seen or sec >= len(self.minifat):
                raise SheetError("invalid xls file: broken mini chain")
            seen.add(sec)
            out.append(self.ministream[sec * self.mssize:(sec + 1) * self.mssize])
            sec = self.minifat[sec]
        return b"".join(out)

    def stream(self, names):
        wanted = {n.lower() for n in names}
        for name, etype, start, size in self.entries:
            if etype == 2 and name.lower() in wanted:
                if size < self.cutoff:
                    return self._minichain(start)[:size]
                return self._chain(start)[:size]
        raise SheetError("invalid xls file: no Workbook stream")


def _records(stream, pos):
    n = len(stream)
    while pos + 4 <= n:
        rtype, length = struct.unpack_from("<HH", stream, pos)
        yield rtype, stream[pos + 4:pos + 4 + length]
        pos += 4 + length
        if rtype == 0x000A:  # EOF
            return


def _unicode(data, pos, lenlen=2):
    if lenlen == 2:
        n = struct.unpack_from("<H", data, pos)[0]
    else:
        n = data[pos]
    pos += lenlen
    flag = data[pos]
    pos += 1
    rt = sz = 0
    if flag & 0x08:
        rt = struct.unpack_from("<H", data, pos)[0]
        pos += 2
    if flag & 0x04:
        sz = struct.unpack_from("<I", data, pos)[0]
        pos += 4
    if flag & 0x01:
        s = data[pos:pos + 2 * n].decode("utf-16-le", "replace")
        pos += 2 * n
    else:
        s = data[pos:pos + n].decode("latin-1")
        pos += n
    return s, pos + 4 * rt + sz


def _parse_sst(frags):
    data = frags[0]
    if len(data) < 8:
        return []
    unique = struct.unpack_from("<I", data, 4)[0]
    fi, pos = 0, 8
    strings = []

    def advance():
        nonlocal fi, data, pos
        fi += 1
        if fi >= len(frags):
            raise SheetError("invalid xls file: truncated string table")
        data = frags[fi]
        pos = 0

    for _ in range(unique):
        if pos >= len(data):
            if fi + 1 >= len(frags):
                break
            advance()
        nchars = struct.unpack_from("<H", data, pos)[0]
        flag = data[pos + 2]
        pos += 3
        rt = sz = 0
        if flag & 0x08:
            rt = struct.unpack_from("<H", data, pos)[0]
            pos += 2
        if flag & 0x04:
            sz = struct.unpack_from("<I", data, pos)[0]
            pos += 4
        parts = []
        remaining = nchars
        while True:
            width = 2 if flag & 0x01 else 1
            take = min(remaining, (len(data) - pos) // width)
            raw = data[pos:pos + take * width]
            parts.append(raw.decode("utf-16-le" if width == 2 else "latin-1", "replace"))
            pos += take * width
            remaining -= take
            if remaining <= 0:
                break
            advance()
            flag = data[0]
            pos = 1
        strings.append("".join(parts))
        skip = 4 * rt + sz
        while skip > 0:
            avail = len(data) - pos
            if skip <= avail:
                pos += skip
                break
            skip -= avail
            if fi + 1 >= len(frags):
                break
            advance()
    return strings


def _rk(v):
    if v & 0x02:
        num = struct.unpack("<i", struct.pack("<I", v))[0] >> 2
    else:
        num = struct.unpack("<d", struct.pack("<Q", (v & 0xFFFFFFFC) << 32))[0]
    if v & 0x01:
        num = num / 100
    return _num(float(num)) if isinstance(num, float) else num


def read_xls(data):
    try:
        return _read_xls(data)
    except SheetError:
        raise
    except (struct.error, IndexError, ValueError, KeyError, OverflowError, MemoryError) as e:
        raise SheetError(f"invalid xls file: {e}")


def _read_xls(data):
    stream = _CFB(data).stream(["Workbook", "Book"])
    recs = list(_records(stream, 0))
    if not recs or recs[0][0] != 0x0809:
        raise SheetError("invalid xls file: missing BOF")
    sst_frags = None
    sheet_offsets = []
    prev = None
    for rtype, body in recs:
        if rtype == 0x00FC:
            sst_frags = [body]
        elif rtype == 0x003C and prev == 0x00FC and sst_frags is not None:
            sst_frags.append(body)
            continue
        elif rtype == 0x0085:
            offset = struct.unpack_from("<I", body, 0)[0]
            sheet_type = body[5] if len(body) > 5 else 0
            sheet_offsets.append((offset, sheet_type))
        prev = rtype
    strings = _parse_sst(sst_frags) if sst_frags else []
    worksheets = [off for off, kind in sheet_offsets if kind == 0]
    if not worksheets:
        raise SheetError("spreadsheet has no worksheet")
    offset = worksheets[0]
    if offset + 4 > len(stream):
        raise SheetError("invalid xls file: bad sheet offset")

    cells = {}
    pending_formula = None
    first = True
    for rtype, body in _records(stream, offset):
        if first:
            if rtype != 0x0809:
                raise SheetError("invalid xls file: sheet BOF missing")
            first = False
            continue
        if rtype == 0x0203:  # NUMBER
            r, c, _, d = struct.unpack_from("<HHHd", body)
            cells[(r, c)] = _num(d)
        elif rtype == 0x027E:  # RK
            r, c, _, v = struct.unpack_from("<HHHI", body)
            cells[(r, c)] = _rk(v)
        elif rtype == 0x00BD:  # MULRK
            r, c0 = struct.unpack_from("<HH", body)
            count = (len(body) - 6) // 6
            for i in range(count):
                _, v = struct.unpack_from("<HI", body, 4 + 6 * i)
                cells[(r, c0 + i)] = _rk(v)
        elif rtype == 0x00FD:  # LABELSST
            r, c, _, idx = struct.unpack_from("<HHHI", body)
            if idx < len(strings):
                cells[(r, c)] = strings[idx]
        elif rtype == 0x0204:  # LABEL
            r, c, _ = struct.unpack_from("<HHH", body)
            cells[(r, c)] = _unicode(body, 6)[0]
        elif rtype == 0x0205:  # BOOLERR
            r, c, _, val, is_err = struct.unpack_from("<HHHBB", body)
            if not is_err:
                cells[(r, c)] = bool(val)
        elif rtype == 0x0006:  # FORMULA (cached result)
            r, c, _ = struct.unpack_from("<HHH", body)
            res = body[6:14]
            if res[6:8] == b"\xff\xff":
                kind = res[0]
                if kind == 0:
                    pending_formula = (r, c)
                elif kind == 1:
                    cells[(r, c)] = bool(res[2])
            else:
                cells[(r, c)] = _num(struct.unpack("<d", res)[0])
        elif rtype == 0x0207 and pending_formula is not None:  # STRING
            cells[pending_formula] = _unicode(body, 0)[0]
            pending_formula = None
    return cells
