"""Deterministic, stdlib-only builders for .xlsx and .xls test fixtures.

Each sheet is given as (name, rows) where rows is a list of lists whose
cells are str, int or float (None = empty cell).
"""

import io
import struct
import zipfile
from xml.sax.saxutils import escape

# --------------------------------------------------------------------- xlsx

_FIXED_DATE = (2020, 1, 1, 0, 0, 0)


def _col_letter(index):
    s = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        s = chr(65 + rem) + s
    return s


def build_xlsx(sheets):
    strings = []
    string_index = {}

    def sst(value):
        if value not in string_index:
            string_index[value] = len(strings)
            strings.append(value)
        return string_index[value]

    sheet_xml = []
    for _, rows in sheets:
        out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
               '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
               '<sheetData>']
        for r, row in enumerate(rows, start=1):
            cells = []
            for c, value in enumerate(row):
                if value is None:
                    continue
                ref = f"{_col_letter(c)}{r}"
                if isinstance(value, str):
                    cells.append(f'<c r="{ref}" t="s"><v>{sst(value)}</v></c>')
                else:
                    cells.append(f'<c r="{ref}"><v>{value!r}</v></c>')
            out.append(f'<row r="{r}">{"".join(cells)}</row>')
        out.append('</sheetData></worksheet>')
        sheet_xml.append("".join(out))

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        + "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1))
        + '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '</Types>')
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>')
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets>'
        + "".join(f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
                  for i, (name, _) in enumerate(sheets, start=1))
        + '</sheets></workbook>')
    n = len(sheets)
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, n + 1))
        + f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        f'<Relationship Id="rId{n + 2}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>')
    shared = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(strings)}" uniqueCount="{len(strings)}">'
        + "".join(f'<si><t xml:space="preserve">{escape(s)}</t></si>' for s in strings)
        + '</sst>')
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        '</styleSheet>')

    parts = [("[Content_Types].xml", content_types), ("_rels/.rels", root_rels),
             ("xl/workbook.xml", workbook), ("xl/_rels/workbook.xml.rels", wb_rels)]
    parts += [(f"xl/worksheets/sheet{i}.xml", x) for i, x in enumerate(sheet_xml, start=1)]
    parts += [("xl/sharedStrings.xml", shared), ("xl/styles.xml", styles)]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in parts:
            info = zipfile.ZipInfo(name, date_time=_FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, text.encode("utf-8"))
    return buf.getvalue()


# --------------------------------------------------------------------- xls (BIFF8 in OLE2)

def _rec(rtype, data=b""):
    return struct.pack("<HH", rtype, len(data)) + data


def _bof(dtype):
    return _rec(0x0809, struct.pack("<HHHHII", 0x0600, dtype, 0x0DBB, 0x07CC, 0, 6))


def _ustr16(s):
    raw = s.encode("utf-16-le")
    return struct.pack("<HB", len(s), 1) + raw


def _ustr8(s):
    raw = s.encode("utf-16-le")
    return struct.pack("<BB", len(s), 1) + raw


def _font():
    return _rec(0x0031, struct.pack("<HHHHHBBBB", 200, 0, 0x7FFF, 400, 0, 0, 0, 0, 0)
                + _ustr8("Arial"))


def _xf(style):
    flags = 0xFFF5 if style else 0x0001
    used = 0xF4 if style else 0x00
    return _rec(0x00E0, struct.pack("<HHHBBBBIIH", 0, 0, flags, 0x20, 0, 0, used,
                                    0, 0, 0x20C0))


def _sheet_stream(rows, sst_index):
    out = [_bof(0x0010)]
    nrows = len(rows)
    ncols = max((len(r) for r in rows), default=0)
    out.append(_rec(0x0200, struct.pack("<IIHHH", 0, nrows, 0, ncols, 0)))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            if value is None:
                continue
            if isinstance(value, str):
                out.append(_rec(0x00FD, struct.pack("<HHHI", r, c, 15, sst_index[value])))
            else:
                out.append(_rec(0x0203, struct.pack("<HHHd", r, c, 15, float(value))))
    out.append(_rec(0x023E, struct.pack("<HHHHHHHHH", 0x06B6, 0, 0, 0x40, 0, 0, 0, 0, 0)))
    out.append(_rec(0x000A))
    return b"".join(out)


def _biff8_workbook(sheets):
    strings = []
    sst_index = {}
    total = 0
    for _, rows in sheets:
        for row in rows:
            for v in row:
                if isinstance(v, str):
                    total += 1
                    if v not in sst_index:
                        sst_index[v] = len(strings)
                        strings.append(v)

    head = [_bof(0x0005), _rec(0x0042, struct.pack("<H", 1200)),
            _rec(0x003D, struct.pack("<HHHHHHHHH", 0, 0, 0x4000, 0x3000, 0x38, 0, 0, 1, 0x258))]
    head += [_font() for _ in range(5)]
    head += [_xf(True) for _ in range(15)] + [_xf(False)]
    head.append(_rec(0x0293, struct.pack("<HBB", 0x8000, 0, 0xFF)))  # STYLE Normal
    sst = _rec(0x00FC, struct.pack("<II", total, len(strings))
               + b"".join(_ustr16(s) for s in strings))
    tail = sst + _rec(0x000A)

    names = [name for name, _ in sheets]
    bs_len = sum(len(_rec(0x0085, struct.pack("<IH", 0, 0) + _ustr8(n))) for n in names)
    globals_len = sum(len(h) for h in head) + bs_len + len(tail)

    streams = [_sheet_stream(rows, sst_index) for _, rows in sheets]
    offsets = []
    pos = globals_len
    for s in streams:
        offsets.append(pos)
        pos += len(s)
    boundsheets = b"".join(_rec(0x0085, struct.pack("<IH", off, 0) + _ustr8(n))
                           for off, n in zip(offsets, names))
    data = b"".join(head) + boundsheets + tail + b"".join(streams)
    if len(data) < 4096:  # keep it out of the OLE2 mini stream
        data += b"\x00" * (4096 - len(data))
    return data


def _ole2(stream_name, data):
    SEC = 512
    ENDOFCHAIN, FREESECT, FATSECT, NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
    n = (len(data) + SEC - 1) // SEC
    padded = data + b"\x00" * (n * SEC - len(data))
    dir_sec = n
    fat_sec = n + 1
    assert fat_sec < 128
    fat = [FREESECT] * 128
    for i in range(n - 1):
        fat[i] = i + 1
    fat[n - 1] = ENDOFCHAIN
    fat[dir_sec] = ENDOFCHAIN
    fat[fat_sec] = FATSECT

    def entry(name, etype, left, right, child, start, size):
        if name:
            raw = (name + "\x00").encode("utf-16-le")
            name_field = raw + b"\x00" * (64 - len(raw))
            name_len = len(raw)
        else:
            name_field, name_len = b"\x00" * 64, 0
        return (name_field + struct.pack("<HBBIII", name_len, etype, 1, left, right, child)
                + b"\x00" * 16 + struct.pack("<I", 0) + b"\x00" * 16
                + struct.pack("<III", start, size, 0))

    directory = (entry("Root Entry", 5, NOSTREAM, NOSTREAM, 1, ENDOFCHAIN, 0)
                 + entry(stream_name, 2, NOSTREAM, NOSTREAM, NOSTREAM, 0, len(data))
                 + entry("", 0, NOSTREAM, NOSTREAM, NOSTREAM, 0, 0)
                 + entry("", 0, NOSTREAM, NOSTREAM, NOSTREAM, 0, 0))
    header = (b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" + b"\x00" * 16
              + struct.pack("<HHHHH", 0x003E, 0x0003, 0xFFFE, 9, 6) + b"\x00" * 6
              + struct.pack("<IIIIIIIII", 0, 1, dir_sec, 0, 4096, ENDOFCHAIN, 0, ENDOFCHAIN, 0)
              + struct.pack("<I", fat_sec) + struct.pack("<I", FREESECT) * 108)
    assert len(header) == SEC and len(directory) == SEC
    return header + padded + directory + struct.pack("<128I", *fat)


def build_xls(sheets):
    return _ole2("Workbook", _biff8_workbook(sheets))


# --------------------------------------------------------------------- shared fixture data

STAFF_ROWS = [
    ["zeta", "alpha", "mid"],
    ["Alice", 30, "Paris"],
    ["Bob", 25.5, "Berlin"],
    ["Carol", 41, "Madrid"],
]
SECOND_SHEET_ROWS = [["other", "sheet"], ["nope", 1]]

STAFF_XLSX = build_xlsx([("Staff", STAFF_ROWS), ("Other", SECOND_SHEET_ROWS)])
STAFF_XLS = build_xls([("Staff", STAFF_ROWS), ("Other", SECOND_SHEET_ROWS)])
HEADER_ONLY_XLSX = build_xlsx([("Only", [["a", "b"]]), ("Data", [["x", "y"], ["1", "2"]])])
HEADER_ONLY_XLS = build_xls([("Only", [["a", "b"]]), ("Data", [["x", "y"], ["1", "2"]])])
EMPTY_FIRST_XLSX = build_xlsx([("Empty", []), ("Data", [["x", "y"], ["1", "2"]])])

LETTERS_ROWS = [["col a", "col b", "col c"], ["a1", "b1", "z"], ["a2", "b2", "a"]]
LETTERS_XLSX = build_xlsx([("Letters", LETTERS_ROWS)])
LETTERS_XLS = build_xls([("Letters", LETTERS_ROWS)])
