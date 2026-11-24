"""Stdlib-only readers for the first worksheet of .xlsx and .xls workbooks.

Each reader returns a list of ``(row_number, {col_index: value})`` tuples, where
row numbers are 1-based sheet rows and values are str / int / float / bool.
Errors are raised as ``SheetError``.
"""

import datetime
import io
import posixpath
import re
import struct
import zipfile
import xml.etree.ElementTree as ET


class SheetError(Exception):
    pass


OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
BUILTIN_DATE_FORMATS = set(range(14, 23)) | {45, 46, 47}


def sniff(data):
    """Return 'xlsx', 'xls', 'zip' (unknown archive), 'ole' (unknown OLE) or None."""
    if data.startswith(OLE_MAGIC):
        return "xls"
    if data.startswith(b"PK\x03\x04") or data.startswith(b"PK\x05\x06"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                names = set(zf.namelist())
        except Exception:
            return "zip"
        if "[Content_Types].xml" in names and any(n.startswith("xl/") for n in names):
            return "xlsx"
        if any(n.lower().endswith("workbook.xml") for n in names):
            return "xlsx"
        return "zip"
    return None


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _is_date_format(fmt_id, code):
    if fmt_id in BUILTIN_DATE_FORMATS:
        return True
    if not code:
        return False
    c = re.sub(r'"[^"]*"', "", code)
    c = re.sub(r"\\.", "", c)
    c = re.sub(r"\[[^\]]*\]", "", c)
    c = c.split(";")[0].lower()
    if "general" in c:
        return False
    return bool(re.search(r"[dmyhs]", c))


def serial_to_date(serial, date1904=False):
    try:
        serial = float(serial)
        base = datetime.datetime(1904, 1, 1) if date1904 else datetime.datetime(1899, 12, 30)
        if not date1904 and serial < 60:
            serial += 1  # Excel's fictitious 1900-02-29
        dt = base + datetime.timedelta(days=serial)
    except (OverflowError, ValueError):
        return serial
    # round to whole seconds
    if dt.microsecond >= 500000:
        dt = dt + datetime.timedelta(microseconds=1000000 - dt.microsecond)
    dt = dt.replace(microsecond=0)
    if 0 <= serial < 1 and not date1904:
        return dt.strftime("%H:%M:%S")
    if dt.hour == 0 and dt.minute == 0 and dt.second == 0:
        return dt.strftime("%Y-%m-%d")
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def normalize_number(f):
    if isinstance(f, bool):
        return f
    if isinstance(f, int):
        return f
    if f != f or f in (float("inf"), float("-inf")):
        return str(f)
    if f.is_integer() and abs(f) < 2 ** 53:
        return int(f)
    return f


# ---------------------------------------------------------------------------
# XLSX
# ---------------------------------------------------------------------------

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _rels(zf, path):
    """Return {rId: (type, target_path)} for the part at `path`."""
    d, base = posixpath.split(path)
    rels_path = posixpath.join(d, "_rels", base + ".rels")
    out = {}
    try:
        root = ET.fromstring(zf.read(rels_path))
    except KeyError:
        return out
    for el in root:
        if _local(el.tag) != "Relationship":
            continue
        target = el.get("Target", "")
        if target.startswith("/"):
            full = target.lstrip("/")
        else:
            full = posixpath.normpath(posixpath.join(d, target))
        out[el.get("Id")] = (el.get("Type", ""), full)
    return out


def _text_of(el):
    """Concatenate <t> text of an <si>/<is> element, skipping phonetic runs."""
    parts = []

    def walk(node):
        name = _local(node.tag)
        if name in ("rPh", "phoneticPr"):
            return
        if name == "t":
            parts.append(node.text or "")
            return
        for ch in node:
            walk(ch)

    walk(el)
    return "".join(parts)


def _col_index(ref):
    m = re.match(r"([A-Za-z]+)", ref or "")
    if not m:
        return None
    n = 0
    for ch in m.group(1).upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def read_xlsx(data):
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception as e:
        raise SheetError("Invalid xlsx archive: %s" % e)
    with zf:
        names = set(zf.namelist())
        wb_path = None
        for _, (typ, target) in _rels(zf, "").items():
            if typ.endswith("/officeDocument"):
                wb_path = target
        if wb_path is None or wb_path not in names:
            wb_path = "xl/workbook.xml"
        if wb_path not in names:
            raise SheetError("Workbook part not found")
        try:
            wb = ET.fromstring(zf.read(wb_path))
        except ET.ParseError as e:
            raise SheetError("Invalid workbook XML: %s" % e)
        date1904 = False
        first_rid = None
        for el in wb.iter():
            name = _local(el.tag)
            if name == "workbookPr":
                v = (el.get("date1904") or "").lower()
                date1904 = v in ("1", "true")
            elif name == "sheet" and first_rid is None:
                for k, v in el.attrib.items():
                    if _local(k) == "id":
                        first_rid = v
        if first_rid is None:
            raise SheetError("Workbook has no worksheets")
        rels = _rels(zf, wb_path)
        sheet_path = rels.get(first_rid, (None, None))[1]
        if sheet_path is None or sheet_path not in names:
            raise SheetError("First worksheet not found")
        shared = []
        styles_path = None
        for typ, target in rels.values():
            if typ.endswith("/sharedStrings") and target in names:
                root = ET.fromstring(zf.read(target))
                shared = [_text_of(si) for si in root if _local(si.tag) == "si"]
            elif typ.endswith("/styles") and target in names:
                styles_path = target
        if not shared and "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            shared = [_text_of(si) for si in root if _local(si.tag) == "si"]
        date_xfs = set()
        if styles_path:
            try:
                st = ET.fromstring(zf.read(styles_path))
                codes = {}
                for el in st.iter():
                    if _local(el.tag) == "numFmt":
                        try:
                            codes[int(el.get("numFmtId"))] = el.get("formatCode", "")
                        except (TypeError, ValueError):
                            pass
                for el in st:
                    if _local(el.tag) == "cellXfs":
                        for i, xf in enumerate(x for x in el if _local(x.tag) == "xf"):
                            try:
                                fid = int(xf.get("numFmtId", "0"))
                            except ValueError:
                                fid = 0
                            if _is_date_format(fid, codes.get(fid)):
                                date_xfs.add(i)
            except ET.ParseError:
                pass
        try:
            sheet_xml = zf.read(sheet_path)
        except Exception as e:
            raise SheetError("Cannot read worksheet: %s" % e)

    rows = []
    try:
        root = ET.fromstring(sheet_xml)
    except ET.ParseError as e:
        raise SheetError("Invalid worksheet XML: %s" % e)
    sheet_data = None
    for el in root:
        if _local(el.tag) == "sheetData":
            sheet_data = el
    if sheet_data is None:
        return rows
    last_row = 0
    for row_el in sheet_data:
        if _local(row_el.tag) != "row":
            continue
        try:
            rnum = int(row_el.get("r"))
        except (TypeError, ValueError):
            rnum = last_row + 1
        last_row = rnum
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
            for ch in c:
                n = _local(ch.tag)
                if n == "v":
                    v_el = ch
                elif n == "is":
                    is_el = ch
            if t == "inlineStr":
                if is_el is None:
                    continue
                value = _text_of(is_el)
            else:
                if v_el is None or v_el.text is None:
                    continue
                txt = v_el.text
                if t == "s":
                    try:
                        value = shared[int(txt)]
                    except (ValueError, IndexError):
                        value = ""
                elif t == "b":
                    value = txt.strip() in ("1", "true")
                elif t in ("str", "e", "d"):
                    value = txt
                else:
                    try:
                        f = float(txt)
                    except ValueError:
                        value = txt
                    else:
                        try:
                            xf = int(c.get("s", "0"))
                        except ValueError:
                            xf = 0
                        if xf in date_xfs:
                            value = serial_to_date(f, date1904)
                        else:
                            value = normalize_number(f)
            cells[ci] = value
        rows.append((rnum, cells))
    return rows


# ---------------------------------------------------------------------------
# XLS (OLE2 compound document + BIFF8)
# ---------------------------------------------------------------------------

ENDOFCHAIN = 0xFFFFFFFE
FREESECT = 0xFFFFFFFF


def _ole_stream(data, names):
    if len(data) < 512 or not data.startswith(OLE_MAGIC):
        raise SheetError("Not an OLE2 document")
    sector_shift, mini_shift = struct.unpack_from("<HH", data, 30)
    if not (7 <= sector_shift <= 16) or not (1 <= mini_shift <= sector_shift):
        raise SheetError("Corrupt OLE2 header")
    (num_fat, dir_start, _tx, mini_cutoff, minifat_start, _nminifat,
     difat_start, num_difat) = struct.unpack_from("<IIIIIIII", data, 44)
    ss = 1 << sector_shift
    mss = 1 << mini_shift
    per = ss // 4

    def sector(i):
        off = (i + 1) * ss
        if off >= len(data):
            raise SheetError("Corrupt OLE2 sector reference")
        return data[off:off + ss]

    difat = list(struct.unpack_from("<109I", data, 76))
    s = difat_start
    guard = 0
    while s not in (ENDOFCHAIN, FREESECT) and guard < 100000:
        sec = sector(s)
        vals = struct.unpack("<%dI" % per, sec.ljust(ss, b"\0"))
        difat.extend(vals[:-1])
        s = vals[-1]
        guard += 1
    fat = []
    for fs in difat:
        if fs in (ENDOFCHAIN, FREESECT) or fs >= 0xFFFFFFFA:
            continue
        sec = sector(fs).ljust(ss, b"\0")
        fat.extend(struct.unpack("<%dI" % per, sec))

    def chain(start, table, limit):
        out = []
        seen = set()
        while start not in (ENDOFCHAIN, FREESECT) and start < len(table):
            if start in seen or len(out) > limit:
                raise SheetError("Corrupt OLE2 sector chain")
            seen.add(start)
            out.append(start)
            start = table[start]
        return out

    def read_chain(start):
        return b"".join(sector(i) for i in chain(start, fat, len(fat) + 1))

    directory = read_chain(dir_start)
    entries = []
    for off in range(0, len(directory) - 127, 128):
        e = directory[off:off + 128]
        nlen = struct.unpack_from("<H", e, 64)[0]
        name = e[:max(0, nlen - 2)].decode("utf-16-le", "replace")
        etype = e[66]
        start, size = struct.unpack_from("<II", e, 116)
        entries.append((name, etype, start, size))
    if not entries:
        raise SheetError("Empty OLE2 directory")
    root = entries[0]
    wanted = [n.lower() for n in names]
    target = None
    for want in wanted:
        for ent in entries:
            if ent[1] == 2 and ent[0].lower() == want:
                target = ent
                break
        if target:
            break
    if target is None:
        raise SheetError("Workbook stream not found")
    _, _, start, size = target
    if size < mini_cutoff:
        minifat_raw = read_chain(minifat_start) if minifat_start not in (ENDOFCHAIN, FREESECT) else b""
        minifat = list(struct.unpack("<%dI" % (len(minifat_raw) // 4), minifat_raw[:len(minifat_raw) // 4 * 4]))
        ministream = read_chain(root[2])
        parts = []
        for i in chain(start, minifat, len(minifat) + 1):
            parts.append(ministream[i * mss:(i + 1) * mss])
        return b"".join(parts)[:size]
    return read_chain(start)[:size]


def _records(stream, pos=0):
    n = len(stream)
    while pos + 4 <= n:
        rtype, rlen = struct.unpack_from("<HH", stream, pos)
        yield rtype, stream[pos + 4:pos + 4 + rlen], pos
        pos += 4 + rlen


def _read_ustr(buf, pos, lenbytes=2):
    if lenbytes == 2:
        nchars = struct.unpack_from("<H", buf, pos)[0]
    else:
        nchars = buf[pos]
    pos += lenbytes
    flags = buf[pos]
    pos += 1
    runs = ext = 0
    if flags & 0x08:
        runs = struct.unpack_from("<H", buf, pos)[0]
        pos += 2
    if flags & 0x04:
        ext = struct.unpack_from("<I", buf, pos)[0]
        pos += 4
    if flags & 0x01:
        s = buf[pos:pos + 2 * nchars].decode("utf-16-le", "replace")
        pos += 2 * nchars
    else:
        s = buf[pos:pos + nchars].decode("latin-1")
        pos += nchars
    return s, pos + runs * 4 + ext


def _parse_sst(segments):
    """Parse SST record data split across CONTINUE records."""
    data = b"".join(segments)
    bounds = set()
    acc = 0
    for seg in segments[:-1]:
        acc += len(seg)
        bounds.add(acc)
    boundary_list = sorted(bounds)
    if len(data) < 8:
        return []
    _total, unique = struct.unpack_from("<II", data, 0)
    pos = 8
    out = []
    n = len(data)

    def next_bound(p):
        for b in boundary_list:
            if b > p:
                return b
        return n

    for _ in range(unique):
        if pos + 3 > n:
            break
        nchars = struct.unpack_from("<H", data, pos)[0]
        pos += 2
        flags = data[pos]
        pos += 1
        runs = ext = 0
        if flags & 0x08:
            runs = struct.unpack_from("<H", data, pos)[0]
            pos += 2
        if flags & 0x04:
            ext = struct.unpack_from("<I", data, pos)[0]
            pos += 4
        wide = flags & 0x01
        chars = []
        remaining = nchars
        while remaining > 0 and pos < n:
            nb = next_bound(pos)
            width = 2 if wide else 1
            avail = (nb - pos) // width
            take = min(remaining, avail)
            if take > 0:
                chunk = data[pos:pos + take * width]
                chars.append(chunk.decode("utf-16-le", "replace") if wide else chunk.decode("latin-1"))
                pos += take * width
                remaining -= take
            if remaining > 0:
                if pos >= n:
                    break
                # At a CONTINUE boundary: a fresh option byte follows.
                wide = data[pos] & 0x01
                pos += 1
        out.append("".join(chars))
        pos += runs * 4 + ext
    return out


def _rk(rk):
    if rk & 0x02:
        v = rk >> 2
        if v & 0x20000000:
            v -= 0x40000000
        if rk & 0x01:
            return v / 100.0
        return v
    v = struct.unpack("<d", struct.pack("<Q", (rk & 0xFFFFFFFC) << 32))[0]
    if rk & 0x01:
        v /= 100.0
    return v


def _read_xls_builtin(data):
    stream = _ole_stream(data, ["Workbook", "Book"])
    it = _records(stream)
    first = next(it, None)
    if first is None or first[0] != 0x0809:
        raise SheetError("Unsupported or corrupt BIFF stream")
    version = struct.unpack_from("<H", first[1], 0)[0] if len(first[1]) >= 2 else 0
    if version != 0x0600:
        raise SheetError("Only BIFF8 (Excel 97+) .xls files are supported")
    sheet_pos = None
    sst_segments = None
    xf_formats = []
    formats = {}
    date1904 = False
    prev = None
    for rtype, rec, _pos in it:
        if rtype == 0x000A:  # EOF
            break
        if rtype == 0x0085 and len(rec) >= 6:
            pos, _vis, stype = struct.unpack_from("<IBB", rec, 0)
            if sheet_pos is None and stype == 0:
                sheet_pos = pos
        elif rtype == 0x00FC:
            sst_segments = [rec]
        elif rtype == 0x003C and prev == 0x00FC and sst_segments is not None:
            sst_segments.append(rec)
            continue  # keep prev == SST
        elif rtype == 0x00E0 and len(rec) >= 4:
            xf_formats.append(struct.unpack_from("<H", rec, 2)[0])
        elif rtype == 0x041E and len(rec) >= 5:
            idx = struct.unpack_from("<H", rec, 0)[0]
            try:
                formats[idx] = _read_ustr(rec, 2)[0]
            except Exception:
                pass
        elif rtype == 0x0022 and len(rec) >= 2:
            date1904 = struct.unpack_from("<H", rec, 0)[0] == 1
        prev = rtype
    if sheet_pos is None:
        raise SheetError("Workbook has no worksheets")
    sst = _parse_sst(sst_segments) if sst_segments else []
    date_xf = set(i for i, f in enumerate(xf_formats) if _is_date_format(f, formats.get(f)))

    def num(v, xf):
        if xf in date_xf:
            return serial_to_date(v, date1904)
        return normalize_number(v)

    cells = {}
    pending_formula = None
    it = _records(stream, sheet_pos)
    first = next(it, None)
    if first is None or first[0] != 0x0809:
        raise SheetError("Corrupt worksheet substream")
    for rtype, rec, _pos in it:
        if rtype == 0x000A:
            break
        try:
            if rtype == 0x0203:
                r, c, xf = struct.unpack_from("<HHH", rec, 0)
                cells[(r, c)] = num(struct.unpack_from("<d", rec, 6)[0], xf)
            elif rtype == 0x027E:
                r, c, xf, rk = struct.unpack_from("<HHHI", rec, 0)
                cells[(r, c)] = num(_rk(rk), xf)
            elif rtype == 0x00BD:
                r, c = struct.unpack_from("<HH", rec, 0)
                p = 4
                while p + 6 <= len(rec) - 2:
                    xf, rk = struct.unpack_from("<HI", rec, p)
                    cells[(r, c)] = num(_rk(rk), xf)
                    c += 1
                    p += 6
            elif rtype == 0x00FD:
                r, c, xf, idx = struct.unpack_from("<HHHI", rec, 0)
                cells[(r, c)] = sst[idx] if idx < len(sst) else ""
            elif rtype in (0x0204, 0x00D6):
                r, c, xf = struct.unpack_from("<HHH", rec, 0)
                cells[(r, c)] = _read_ustr(rec, 6)[0]
            elif rtype == 0x0205:
                r, c, xf, val, iserr = struct.unpack_from("<HHHBB", rec, 0)
                if iserr:
                    cells[(r, c)] = {0x00: "#NULL!", 0x07: "#DIV/0!", 0x0F: "#VALUE!", 0x17: "#REF!",
                                     0x1D: "#NAME?", 0x24: "#NUM!", 0x2A: "#N/A"}.get(val, "#ERR")
                else:
                    cells[(r, c)] = bool(val)
            elif rtype == 0x0006:
                r, c, xf = struct.unpack_from("<HHH", rec, 0)
                res = rec[6:14]
                if res[6:8] == b"\xff\xff":
                    kind = res[0]
                    if kind == 0:
                        pending_formula = (r, c)
                    elif kind == 1:
                        cells[(r, c)] = bool(res[2])
                    elif kind == 2:
                        cells[(r, c)] = "#ERR"
                else:
                    cells[(r, c)] = num(struct.unpack("<d", res)[0], xf)
            elif rtype == 0x0207 and pending_formula is not None:
                cells[pending_formula] = _read_ustr(rec, 0)[0]
                pending_formula = None
        except struct.error:
            continue
    by_row = {}
    for (r, c), v in cells.items():
        by_row.setdefault(r, {})[c] = v
    return [(r + 1, by_row[r]) for r in sorted(by_row)]


def _read_xls_xlrd(data):
    import xlrd  # optional dependency
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True, formatting_info=False)
    except Exception as e:
        raise SheetError("Invalid xls workbook: %s" % e)
    try:
        if book.nsheets < 1:
            raise SheetError("Workbook has no worksheets")
        sh = book.sheet_by_index(0)
        out = []
        for r in range(sh.nrows):
            cells = {}
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                ct = cell.ctype
                if ct in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    continue
                if ct == xlrd.XL_CELL_NUMBER:
                    cells[c] = normalize_number(float(cell.value))
                elif ct == xlrd.XL_CELL_DATE:
                    cells[c] = serial_to_date(cell.value, book.datemode == 1)
                elif ct == xlrd.XL_CELL_BOOLEAN:
                    cells[c] = bool(cell.value)
                elif ct == xlrd.XL_CELL_ERROR:
                    cells[c] = xlrd.error_text_from_code.get(cell.value, "#ERR")
                else:
                    cells[c] = str(cell.value)
            if cells:
                out.append((r + 1, cells))
        return out
    finally:
        try:
            book.release_resources()
        except Exception:
            pass


def read_xls(data):
    try:
        import xlrd  # noqa: F401
    except ImportError:
        xlrd = None
    if xlrd is not None:
        return _read_xls_xlrd(data)
    try:
        return _read_xls_builtin(data)
    except SheetError:
        raise
    except Exception as e:
        raise SheetError("Invalid xls workbook: %s" % e)
