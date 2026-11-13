"""Minimal, dependency-free readers for .xlsx (OOXML) and .xls (BIFF8) files.

Only the first worksheet is read.  Each reader returns a list of rows, each row
being a list of cell values (str, int, float, bool or None).
"""

import io
import math
import posixpath
import re
import struct
import zipfile
import xml.etree.ElementTree as ET

XLSX_MAGIC = b"PK\x03\x04"
XLS_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class SpreadsheetError(Exception):
    pass


def sniff(data):
    if data.startswith(XLSX_MAGIC):
        return "xlsx"
    if data.startswith(XLS_MAGIC):
        return "xls"
    return None


def _num(f):
    if isinstance(f, float) and math.isfinite(f) and f.is_integer() and abs(f) < 2 ** 53:
        return int(f)
    return f


# ------------------------------------------------------------------ xlsx

_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_CELL_RE = re.compile(r"^([A-Z]+)(\d+)$")


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _col_index(letters):
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _text_of(elem):
    """Text of a shared/inline string: plain <t> or rich-text runs; skips phonetics."""
    parts = []
    for child in elem:
        name = _local(child.tag)
        if name == "t":
            parts.append(child.text or "")
        elif name == "r":
            for t in child:
                if _local(t.tag) == "t":
                    parts.append(t.text or "")
    return "".join(parts)


def read_xlsx(data):
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, OSError) as e:
        raise SpreadsheetError(f"invalid xlsx file: {e}")
    try:
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names:
            raise SpreadsheetError("invalid xlsx file: no workbook")
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        sheets = [e for e in wb.iter() if _local(e.tag) == "sheet"]
        if not sheets:
            raise SpreadsheetError("workbook has no worksheet")
        rid = sheets[0].get(f"{{{_NS_REL}}}id")
        target = None
        if rid and "xl/_rels/workbook.xml.rels" in names:
            rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels:
                if rel.get("Id") == rid:
                    target = rel.get("Target")
                    break
        if target is None:
            target = "worksheets/sheet1.xml"
        if target.startswith("/"):
            path = target.lstrip("/")
        else:
            path = posixpath.normpath(posixpath.join("xl", target))
        if path not in names:
            raise SpreadsheetError("invalid xlsx file: missing worksheet")
        shared = []
        if "xl/sharedStrings.xml" in names:
            sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            shared = [_text_of(si) for si in sst if _local(si.tag) == "si"]
        sheet = ET.fromstring(zf.read(path))
    except ET.ParseError as e:
        raise SpreadsheetError(f"invalid xlsx file: {e}")
    except (KeyError, zipfile.BadZipFile, OSError, RuntimeError) as e:
        raise SpreadsheetError(f"invalid xlsx file: {e}")
    finally:
        zf.close()

    grid = {}
    next_row = 0
    for row in sheet.iter(f"{{{_NS_MAIN}}}row"):
        r_attr = row.get("r")
        r = int(r_attr) - 1 if r_attr and r_attr.isdigit() else next_row
        next_row = r + 1
        next_col = 0
        for c in row:
            if _local(c.tag) != "c":
                continue
            ref = c.get("r")
            m = _CELL_RE.match(ref or "")
            col = _col_index(m.group(1)) if m else next_col
            next_col = col + 1
            t = c.get("t", "n")
            v = None
            v_el = c.find(f"{{{_NS_MAIN}}}v")
            vtext = v_el.text if v_el is not None else None
            if t == "s":
                try:
                    v = shared[int(vtext)]
                except (TypeError, ValueError, IndexError):
                    v = None
            elif t == "inlineStr":
                is_el = c.find(f"{{{_NS_MAIN}}}is")
                v = _text_of(is_el) if is_el is not None else None
            elif t == "str":
                v = vtext
            elif t == "b":
                v = vtext in ("1", "true")
            elif t == "e":
                v = vtext
            else:
                if vtext is not None:
                    try:
                        v = _num(float(vtext))
                    except ValueError:
                        v = vtext
            if v is not None:
                grid.setdefault(r, {})[col] = v
    return _grid_to_rows(grid)


def _grid_to_rows(grid):
    if not grid:
        return []
    width = max(max(cols) for cols in grid.values() if cols) + 1
    rows = []
    for r in sorted(grid):
        cols = grid[r]
        rows.append([cols.get(c) for c in range(width)])
    return rows


# ------------------------------------------------------------------ xls (OLE2 + BIFF8)

_ENDOFCHAIN = 0xFFFFFFFE
_FREESECT = 0xFFFFFFFF


def _cfb_stream(data, wanted):
    if len(data) < 512 or not data.startswith(XLS_MAGIC):
        raise SpreadsheetError("invalid xls file")
    sec_shift, mini_shift = struct.unpack_from("<HH", data, 0x1E)
    if not (7 <= sec_shift <= 16) or mini_shift > sec_shift:
        raise SpreadsheetError("invalid xls file")
    sec_size = 1 << sec_shift
    mini_size = 1 << mini_shift
    (num_fat, first_dir, _, cutoff, first_mini, num_mini, first_difat,
     num_difat) = struct.unpack_from("<IIIIIIII", data, 0x2C)

    def sector(i):
        off = (i + 1) * sec_size
        if off >= len(data):
            raise SpreadsheetError("invalid xls file: bad sector")
        return data[off:off + sec_size]

    difat = list(struct.unpack_from("<109I", data, 0x4C))
    s = first_difat
    seen = 0
    while s not in (_ENDOFCHAIN, _FREESECT) and seen < num_difat + 1 and seen < 100000:
        blk = sector(s)
        n = sec_size // 4
        vals = struct.unpack(f"<{n}I", blk)
        difat.extend(vals[:-1])
        s = vals[-1]
        seen += 1
    fat_sectors = [x for x in difat if x not in (_ENDOFCHAIN, _FREESECT)][:num_fat]
    fat = []
    for fs in fat_sectors:
        blk = sector(fs)
        fat.extend(struct.unpack(f"<{sec_size // 4}I", blk))

    def chain(start, table, limit):
        out = []
        s = start
        visited = set()
        while s not in (_ENDOFCHAIN, _FREESECT):
            if s in visited or s >= len(table) or len(out) > limit:
                raise SpreadsheetError("invalid xls file: bad sector chain")
            visited.add(s)
            out.append(s)
            s = table[s]
        return out

    maxsec = len(fat) + 1
    dir_bytes = b"".join(sector(i) for i in chain(first_dir, fat, maxsec))
    entries = []
    for off in range(0, len(dir_bytes) - 127, 128):
        e = dir_bytes[off:off + 128]
        nlen = struct.unpack_from("<H", e, 64)[0]
        name = e[:max(0, min(nlen, 64) - 2)].decode("utf-16-le", errors="replace")
        etype = e[66]
        start, size = struct.unpack_from("<II", e, 116)
        entries.append((name, etype, start, size))
    if not entries:
        raise SpreadsheetError("invalid xls file: empty directory")
    root = entries[0]
    target = None
    for want in wanted:
        for ent in entries:
            if ent[1] == 2 and ent[0].lower() == want.lower():
                target = ent
                break
        if target:
            break
    if target is None:
        raise SpreadsheetError("invalid xls file: no workbook stream")
    _, _, start, size = target
    if size < cutoff:
        minifat = []
        for s in chain(first_mini, fat, maxsec):
            minifat.extend(struct.unpack(f"<{sec_size // 4}I", sector(s)))
        ministream = b"".join(sector(s) for s in chain(root[2], fat, maxsec))
        parts = []
        for ms in chain(start, minifat, len(minifat) + 1):
            parts.append(ministream[ms * mini_size:(ms + 1) * mini_size])
        stream = b"".join(parts)
    else:
        stream = b"".join(sector(s) for s in chain(start, fat, maxsec))
    if len(stream) < size:
        raise SpreadsheetError("invalid xls file: truncated stream")
    return stream[:size]


def _records(stream, pos):
    n = len(stream)
    while pos + 4 <= n:
        rid, rlen = struct.unpack_from("<HH", stream, pos)
        body = stream[pos + 4:pos + 4 + rlen]
        yield pos, rid, body
        pos += 4 + rlen


def _rk(v):
    if v & 2:
        x = v >> 2
        if x & (1 << 29):
            x -= 1 << 30
        num = float(x)
    else:
        num = struct.unpack("<d", struct.pack("<Q", (v & 0xFFFFFFFC) << 32))[0]
    if v & 1:
        num /= 100.0
    return _num(num)


class _Reader:
    """Read BIFF8 strings across CONTINUE record boundaries."""

    def __init__(self, chunks):
        self.chunks = chunks
        self.ci = 0
        self.pos = 0

    def _avail(self):
        while self.ci < len(self.chunks) and self.pos >= len(self.chunks[self.ci]):
            self.ci += 1
            self.pos = 0
        return self.ci < len(self.chunks)

    def take(self, n):
        out = b""
        while n > 0:
            if not self._avail():
                raise SpreadsheetError("invalid xls file: truncated string table")
            c = self.chunks[self.ci]
            piece = c[self.pos:self.pos + n]
            self.pos += len(piece)
            n -= len(piece)
            out += piece
        return out

    def string(self):
        cch = struct.unpack("<H", self.take(2))[0]
        flags = self.take(1)[0]
        rich = struct.unpack("<H", self.take(2))[0] if flags & 0x08 else 0
        ext = struct.unpack("<I", self.take(4))[0] if flags & 0x04 else 0
        chars = []
        wide = flags & 0x01
        remaining = cch
        while remaining > 0:
            if not self._avail():
                raise SpreadsheetError("invalid xls file: truncated string table")
            c = self.chunks[self.ci]
            if self.pos >= len(c):
                continue
            room = len(c) - self.pos
            n = min(remaining, room // 2 if wide else room)
            if n == 0:
                # character split cannot happen; move on
                self.pos = len(c)
                continue
            raw = self.take(n * 2 if wide else n)
            chars.append(raw.decode("utf-16-le" if wide else "latin-1", errors="replace"))
            remaining -= n
            if remaining > 0:
                # next CONTINUE begins with a fresh option-flags byte
                self.ci += 1
                self.pos = 0
                if not self._avail():
                    raise SpreadsheetError("invalid xls file: truncated string table")
                wide = self.take(1)[0] & 0x01
        self.take(rich * 4)
        self.take(ext)
        return "".join(chars)


def _short_string(body, off):
    """BIFF8 unicode string with 16-bit length (LABEL / BOUNDSHEET use 8-bit)."""
    cch = struct.unpack_from("<H", body, off)[0]
    flags = body[off + 2]
    off += 3
    if flags & 0x08:
        off += 2
    if flags & 0x04:
        off += 4
    if flags & 0x01:
        return body[off:off + cch * 2].decode("utf-16-le", errors="replace")
    return body[off:off + cch].decode("latin-1", errors="replace")


def read_xls(data):
    try:
        stream = _cfb_stream(data, ["Workbook", "Book"])
        return _read_biff(stream)
    except SpreadsheetError:
        raise
    except (struct.error, IndexError, ValueError, OverflowError) as e:
        raise SpreadsheetError(f"invalid xls file: {e}")


def _read_biff(stream):
    if len(stream) < 8:
        raise SpreadsheetError("invalid xls file")
    rid, _ = struct.unpack_from("<HH", stream, 0)
    if rid != 0x0809:
        raise SpreadsheetError("unsupported xls version")
    ver = struct.unpack_from("<H", stream, 4)[0]
    if ver != 0x0600:
        raise SpreadsheetError("unsupported xls version (only BIFF8 is supported)")
    sheets = []
    sst = []
    it = _records(stream, 0)
    pending_sst = None
    for _, rid, body in it:
        if pending_sst is not None and rid != 0x003C:
            sst = _parse_sst(pending_sst)
            pending_sst = None
        if rid == 0x0085:  # BOUNDSHEET
            offset = struct.unpack_from("<I", body, 0)[0]
            stype = body[5]
            sheets.append((offset, stype))
        elif rid == 0x00FC:  # SST
            pending_sst = [body]
        elif rid == 0x003C and pending_sst is not None:
            pending_sst.append(body)
        elif rid == 0x000A:  # EOF of globals
            break
    if pending_sst is not None:
        sst = _parse_sst(pending_sst)
    worksheets = [off for off, stype in sheets if stype == 0]
    if not worksheets:
        raise SpreadsheetError("workbook has no worksheet")
    grid = {}

    def put(r, c, v):
        if v is not None and v != "":
            grid.setdefault(r, {})[c] = v
        elif v == "":
            grid.setdefault(r, {})

    first = True
    for _, rid, body in _records(stream, worksheets[0]):
        if first:
            first = False
            if rid != 0x0809:
                raise SpreadsheetError("invalid xls file: bad sheet offset")
            continue
        if rid == 0x000A:
            break
        if rid == 0x00FD:  # LABELSST
            r, c, _, idx = struct.unpack_from("<HHHI", body, 0)
            put(r, c, sst[idx] if idx < len(sst) else None)
        elif rid == 0x0204:  # LABEL
            r, c, _ = struct.unpack_from("<HHH", body, 0)
            put(r, c, _short_string(body, 6))
        elif rid == 0x0203:  # NUMBER
            r, c, _, v = struct.unpack_from("<HHHd", body, 0)
            put(r, c, _num(v))
        elif rid == 0x027E:  # RK
            r, c, _, v = struct.unpack_from("<HHHI", body, 0)
            put(r, c, _rk(v))
        elif rid == 0x00BD:  # MULRK
            r, c0 = struct.unpack_from("<HH", body, 0)
            n = (len(body) - 6) // 6
            for i in range(n):
                _, v = struct.unpack_from("<HI", body, 4 + i * 6)
                put(r, c0 + i, _rk(v))
        elif rid == 0x0205:  # BOOLERR
            r, c, _, v, is_err = struct.unpack_from("<HHHBB", body, 0)
            put(r, c, None if is_err else bool(v))
        elif rid == 0x0006:  # FORMULA: use cached numeric result if present
            r, c, _ = struct.unpack_from("<HHH", body, 0)
            res = body[6:14]
            if res[6:8] != b"\xff\xff":
                put(r, c, _num(struct.unpack("<d", res)[0]))
            elif res[0] == 1:
                put(r, c, bool(res[2]))
    return _grid_to_rows({r: c for r, c in grid.items() if c})


def _parse_sst(chunks):
    first = chunks[0]
    if len(first) < 8:
        return []
    _, unique = struct.unpack_from("<II", first, 0)
    rd = _Reader([first[8:]] + chunks[1:])
    out = []
    for _ in range(unique):
        if not rd._avail():
            break
        out.append(rd.string())
    return out
