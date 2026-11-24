"""Deterministic, stdlib-only builders for .xlsx and .xls (BIFF8) test fixtures.

Each sheet is (name, rows) where rows is a list of lists of str / int / float.
"""
import io
import struct
import zipfile
from xml.sax.saxutils import escape

# ---------------------------------------------------------------- xlsx


def _col_letter(idx):
    s = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def build_xlsx(sheets):
    strings = []
    index = {}

    def sst(value):
        if value not in index:
            index[value] = len(strings)
            strings.append(value)
        return index[value]

    sheet_xml = []
    for _, rows in sheets:
        parts = []
        for r, row in enumerate(rows, start=1):
            cells = []
            for c, val in enumerate(row):
                ref = f"{_col_letter(c)}{r}"
                if isinstance(val, str):
                    cells.append(f'<c r="{ref}" t="s"><v>{sst(val)}</v></c>')
                else:
                    cells.append(f'<c r="{ref}"><v>{val!r}</v></c>')
            parts.append(f'<row r="{r}">{"".join(cells)}</row>')
        sheet_xml.append(
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(parts)}</sheetData></worksheet>'
        )

    n = len(sheets)
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        + "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, n + 1))
        + '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
        + "".join(f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
                  for i, (name, _) in enumerate(sheets, start=1))
        + '</sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, n + 1))
        + f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        '</Relationships>'
    )
    shared = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(strings)}" uniqueCount="{len(strings)}">'
        + "".join(f'<si><t xml:space="preserve">{escape(s)}</t></si>' for s in strings)
        + '</sst>'
    )

    files = [("[Content_Types].xml", content_types), ("_rels/.rels", root_rels),
             ("xl/workbook.xml", workbook), ("xl/_rels/workbook.xml.rels", wb_rels)]
    files += [(f"xl/worksheets/sheet{i}.xml", x) for i, x in enumerate(sheet_xml, start=1)]
    files.append(("xl/sharedStrings.xml", shared))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files:
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, text.encode("utf-8"))
    return buf.getvalue()


# ---------------------------------------------------------------- xls (BIFF8 in OLE2)


def _rec(rtype, data=b""):
    return struct.pack("<HH", rtype, len(data)) + data


def _ustr16(s):
    raw = s.encode("utf-16-le")
    return struct.pack("<HB", len(raw) // 2, 1) + raw


def _ustr8(s):
    raw = s.encode("utf-16-le")
    return struct.pack("<BB", len(raw) // 2, 1) + raw


def _bof(kind):
    return _rec(0x0809, struct.pack("<HHHHII", 0x0600, kind, 0x0DBB, 0x07CC, 0, 0x06))


def _workbook_stream(sheets):
    strings = []
    index = {}
    for _, rows in sheets:
        for row in rows:
            for v in row:
                if isinstance(v, str) and v not in index:
                    index[v] = len(strings)
                    strings.append(v)
    total_refs = sum(1 for _, rows in sheets for row in rows for v in row if isinstance(v, str))

    sheet_streams = []
    for _, rows in sheets:
        body = _bof(0x0010)
        ncols = max((len(r) for r in rows), default=0)
        body += _rec(0x0200, struct.pack("<IIHHH", 0, len(rows), 0, ncols, 0))
        for r, row in enumerate(rows):
            for c, v in enumerate(row):
                if isinstance(v, str):
                    body += _rec(0x00FD, struct.pack("<HHHI", r, c, 15, index[v]))
                else:
                    body += _rec(0x0203, struct.pack("<HHHd", r, c, 15, float(v)))
        body += _rec(0x000A)
        sheet_streams.append(body)

    head = _bof(0x0005) + _rec(0x0042, struct.pack("<H", 1200))
    font = _rec(0x0031, struct.pack("<HHHHHBBBB", 200, 0, 0x7FFF, 400, 0, 0, 0, 0, 0) + _ustr8("Arial"))
    head += font * 5
    for i in range(16):
        type_prot = 0xFFF5 if i < 15 else 0x0001
        used = 0xF4 if i < 15 else 0x00
        head += _rec(0x00E0, struct.pack("<HHHBBBBIIH", 0, 0, type_prot, 0x20, 0, 0, used, 0, 0, 0x20C0))
    sst = _rec(0x00FC, struct.pack("<II", total_refs, len(strings)) + b"".join(_ustr16(s) for s in strings))
    bs_sizes = [4 + 6 + len(_ustr8(name)) for name, _ in sheets]
    globals_len = len(head) + sum(bs_sizes) + len(sst) + 4
    offsets = []
    pos = globals_len
    for s in sheet_streams:
        offsets.append(pos)
        pos += len(s)
    boundsheets = b"".join(_rec(0x0085, struct.pack("<IBB", off, 0, 0) + _ustr8(name))
                           for off, (name, _) in zip(offsets, sheets))
    stream = head + boundsheets + sst + _rec(0x000A)
    assert len(stream) == globals_len
    stream += b"".join(sheet_streams)
    return stream


def _ole2(stream_name, data):
    sector = 512
    # Keep the stream out of the mini-stream (cutoff 4096 bytes).
    if len(data) < 4096:
        data = data + b"\x00" * (4096 - len(data))
    nsec = (len(data) + sector - 1) // sector
    assert nsec + 2 <= 128
    padded = data + b"\x00" * (nsec * sector - len(data))

    ENDOFCHAIN, FREESECT, FATSECT, NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
    header = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" + b"\x00" * 16
    header += struct.pack("<HHHHH", 0x003E, 0x0003, 0xFFFE, 9, 6) + b"\x00" * 6
    header += struct.pack("<IIIIIIIII", 0, 1, 1, 0, 4096, ENDOFCHAIN, 0, ENDOFCHAIN, 0)
    header += struct.pack("<I", 0) + struct.pack("<I", FREESECT) * 108
    assert len(header) == 512

    fat = [FATSECT, ENDOFCHAIN]
    for i in range(nsec):
        fat.append(2 + i + 1 if i < nsec - 1 else ENDOFCHAIN)
    fat += [FREESECT] * (128 - len(fat))
    fat_sec = struct.pack("<128I", *fat)

    def entry(name, etype, left, right, child, start, size):
        raw = name.encode("utf-16-le") + b"\x00\x00" if name else b""
        return (raw.ljust(64, b"\x00") + struct.pack("<HBB", len(raw), etype, 1 if etype else 0)
                + struct.pack("<III", left, right, child) + b"\x00" * 16 + struct.pack("<I", 0)
                + b"\x00" * 16 + struct.pack("<III", start, size, 0))

    dir_sec = (entry("Root Entry", 5, NOSTREAM, NOSTREAM, 1, ENDOFCHAIN, 0)
               + entry(stream_name, 2, NOSTREAM, NOSTREAM, NOSTREAM, 2, len(data))
               + entry("", 0, NOSTREAM, NOSTREAM, NOSTREAM, 0, 0) * 2)
    assert len(dir_sec) == 512
    return header + fat_sec + dir_sec + padded


def build_xls(sheets):
    return _ole2("Workbook", _workbook_stream(sheets))


# ---------------------------------------------------------------- fixtures

SHEET_MAIN = [
    ["name", "score", "city"],
    ["Alice", 30, "Portland"],
    ["Bob", 25.5, "Seattle"],
    ["Zoë", "n/a", "Köln"],
]
SHEET_OTHER = [["other", "cols"], ["x", "y"]]
HEADER_ONLY = [["a", "b", "c"]]

SHEETS = [("Main", SHEET_MAIN), ("Second", SHEET_OTHER)]
SHEETS_BAD_FIRST = [("Empty", HEADER_ONLY), ("Second", SHEET_MAIN)]


def fixtures():
    return {
        "/book.xlsx": build_xlsx(SHEETS),
        "/book.xls": build_xls(SHEETS),
        "/badfirst.xlsx": build_xlsx(SHEETS_BAD_FIRST),
        "/badfirst.xls": build_xls(SHEETS_BAD_FIRST),
        "/corrupt.xlsx": b"PK\x03\x04" + b"this is not really a zip archive" * 4,
        "/corrupt.xls": b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" + b"\x00garbage" * 40,
    }
