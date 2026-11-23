"""Deterministic, stdlib-only builders for .xlsx and .xls test fixtures.

The builders produce minimal but standards-conforming files:

* ``build_xlsx`` writes an Office Open XML workbook (zip container) using a
  shared-strings table for text cells and numeric cells for numbers.
* ``build_xls`` writes a BIFF8 workbook stream wrapped in an OLE2 compound
  file (the legacy Excel 97-2003 format).

Each sheet is given as ``(name, rows)`` where ``rows`` is a list of lists of
``str`` / ``int`` / ``float`` values (``None`` = empty cell). Only the first
sheet is expected to be ingested by datagate.
"""

import io
import struct
import zipfile
from xml.sax.saxutils import escape

# --------------------------------------------------------------------------
# XLSX
# --------------------------------------------------------------------------

_FIXED_DATE = (2020, 1, 1, 0, 0, 0)


def _col_letter(idx):
    letters = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def build_xlsx(sheets):
    shared = []
    shared_idx = {}

    def sst(text):
        if text not in shared_idx:
            shared_idx[text] = len(shared)
            shared.append(text)
        return shared_idx[text]

    sheet_xml = []
    for _, rows in sheets:
        out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
               '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
               '<sheetData>']
        for r, row in enumerate(rows, start=1):
            out.append(f'<row r="{r}">')
            for c, value in enumerate(row):
                ref = f"{_col_letter(c)}{r}"
                if value is None:
                    continue
                if isinstance(value, str):
                    out.append(f'<c r="{ref}" t="s"><v>{sst(value)}</v></c>')
                else:
                    out.append(f'<c r="{ref}"><v>{value!r}</v></c>')
            out.append("</row>")
        out.append("</sheetData></worksheet>")
        sheet_xml.append("".join(out))

    content_types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
    ]
    for i in range(1, len(sheets) + 1):
        content_types.append(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
    content_types.append("</Types>")

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>')

    wb = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
          '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
          '<sheets>']
    wb_rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    for i, (name, _) in enumerate(sheets, start=1):
        wb.append(f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>')
        wb_rels.append(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>')
    wb.append("</sheets></workbook>")
    n = len(sheets) + 1
    wb_rels.append(
        f'<Relationship Id="rId{n}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
        'Target="sharedStrings.xml"/>')
    wb_rels.append("</Relationships>")

    sst_xml = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
               '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
               f'count="{len(shared)}" uniqueCount="{len(shared)}">']
    for text in shared:
        sst_xml.append(f'<si><t xml:space="preserve">{escape(text)}</t></si>')
    sst_xml.append("</sst>")

    parts = [
        ("[Content_Types].xml", "".join(content_types)),
        ("_rels/.rels", root_rels),
        ("xl/workbook.xml", "".join(wb)),
        ("xl/_rels/workbook.xml.rels", "".join(wb_rels)),
        ("xl/sharedStrings.xml", "".join(sst_xml)),
    ]
    for i, xml in enumerate(sheet_xml, start=1):
        parts.append((f"xl/worksheets/sheet{i}.xml", xml))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts:
            info = zipfile.ZipInfo(name, date_time=_FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data.encode("utf-8"))
    return buf.getvalue()


def build_plain_zip():
    """A valid zip archive that is *not* a spreadsheet."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        info = zipfile.ZipInfo("hello.txt", date_time=_FIXED_DATE)
        zf.writestr(info, b"hello world\n")
    return buf.getvalue()


# --------------------------------------------------------------------------
# XLS (BIFF8 in an OLE2 compound file)
# --------------------------------------------------------------------------

def _rec(rtype, payload=b""):
    return struct.pack("<HH", rtype, len(payload)) + payload


def _bof(dt):
    # vers=BIFF8, dt (0x0005 globals / 0x0010 worksheet), build, year, flags
    return _rec(0x0809, struct.pack("<HHHHII", 0x0600, dt, 0x0DBB, 0x07CC, 0, 0x06))


def _unicode_short(text):
    data = text.encode("utf-16-le")
    return struct.pack("<BB", len(text), 1) + data


def _unicode_long(text):
    data = text.encode("utf-16-le")
    return struct.pack("<HB", len(text), 1) + data


def _font():
    name = b"Arial"
    return _rec(0x0031, struct.pack("<HHHHHBBBB", 200, 0, 0x7FFF, 400, 0, 0, 0, 0, 0)
                + struct.pack("<BB", len(name), 0) + name)


def _xf(style):
    if style:
        type_prot, used = 0xFFF5, 0x00
    else:
        type_prot, used = 0x0001, 0xF8
    return _rec(0x00E0, struct.pack("<HHHBBBBIIH", 0, 0, type_prot, 0x20, 0, 0, used,
                                    0, 0, 0x20C0))


def _sheet_stream(rows, sst_index):
    out = [_bof(0x0010)]
    ncols = max((len(r) for r in rows), default=0)
    out.append(_rec(0x0200, struct.pack("<IIHHH", 0, len(rows), 0, ncols, 0)))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            if value is None:
                continue
            if isinstance(value, str):
                out.append(_rec(0x00FD, struct.pack("<HHHI", r, c, 15, sst_index[value])))
            else:
                out.append(_rec(0x0203, struct.pack("<HHHd", r, c, 15, float(value))))
    out.append(_rec(0x000A))
    return b"".join(out)


def _workbook_stream(sheets):
    strings = []
    sst_index = {}
    for _, rows in sheets:
        for row in rows:
            for value in row:
                if isinstance(value, str) and value not in sst_index:
                    sst_index[value] = len(strings)
                    strings.append(value)
    total = sum(1 for _, rows in sheets for row in rows for v in row if isinstance(v, str))

    head = [_bof(0x0005), _rec(0x0042, struct.pack("<H", 1200)),
            _rec(0x003D, struct.pack("<HHHHHHHHH", 0, 0, 0x4000, 0x3000, 0x38, 0, 0, 1, 0x258))]
    head += [_font() for _ in range(5)]
    head += [_xf(True) for _ in range(15)]
    head.append(_xf(False))
    head.append(_rec(0x0293, struct.pack("<HBB", 0x8000, 0, 0xFF)))  # STYLE "Normal"
    head_bytes = b"".join(head)

    sst = _rec(0x00FC, struct.pack("<II", total, len(strings))
               + b"".join(_unicode_long(s) for s in strings))
    eof = _rec(0x000A)

    boundsheet_lens = [4 + 6 + len(_unicode_short(name)) for name, _ in sheets]
    globals_len = len(head_bytes) + sum(boundsheet_lens) + len(sst) + len(eof)
    sheet_streams = [_sheet_stream(rows, sst_index) for _, rows in sheets]

    boundsheets = []
    offset = globals_len
    for (name, _), stream in zip(sheets, sheet_streams):
        boundsheets.append(_rec(0x0085, struct.pack("<IBB", offset, 0, 0) + _unicode_short(name)))
        offset += len(stream)
    return head_bytes + b"".join(boundsheets) + sst + eof + b"".join(sheet_streams)


def _dir_entry(name, etype, child, start, size):
    if name:
        raw = (name + "\0").encode("utf-16-le")
        name_field = raw.ljust(64, b"\0")
        name_len = len(raw)
    else:
        name_field, name_len = b"\0" * 64, 0
    nostream = 0xFFFFFFFF
    return (name_field + struct.pack("<HBB", name_len, etype, 1 if name else 0)
            + struct.pack("<III", nostream, nostream, child)
            + b"\0" * 16 + struct.pack("<I", 0) + b"\0" * 16
            + struct.pack("<IIi", start, size, 0))


def build_xls(sheets):
    stream = _workbook_stream(sheets)
    size = max(len(stream), 4096)  # stay out of the mini stream
    stream = stream.ljust(((size + 511) // 512) * 512, b"\0")
    n_sectors = len(stream) // 512
    assert n_sectors <= 126

    ENDOFCHAIN, FREESECT, FATSECT = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD
    header = (b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1" + b"\0" * 16
              + struct.pack("<HHHHH", 0x003E, 0x0003, 0xFFFE, 9, 6) + b"\0" * 6
              + struct.pack("<IIIIIIIII", 0, 1, 1, 0, 4096, ENDOFCHAIN, 0, ENDOFCHAIN, 0)
              + struct.pack("<I", 0) + struct.pack("<I", FREESECT) * 108)
    assert len(header) == 512

    fat = [FATSECT, ENDOFCHAIN]
    for i in range(n_sectors):
        fat.append(2 + i + 1 if i < n_sectors - 1 else ENDOFCHAIN)
    fat += [FREESECT] * (128 - len(fat))
    fat_bytes = struct.pack("<128I", *fat)

    directory = (_dir_entry("Root Entry", 5, 1, ENDOFCHAIN, 0)
                 + _dir_entry("Workbook", 2, 0xFFFFFFFF, 2, size)
                 + _dir_entry("", 0, 0xFFFFFFFF, 0, 0)
                 + _dir_entry("", 0, 0xFFFFFFFF, 0, 0))
    assert len(directory) == 512
    return header + fat_bytes + directory + stream


# --------------------------------------------------------------------------
# Shared fixture content
# --------------------------------------------------------------------------

FIRST_SHEET = [
    ["zeta", "alpha", "qty", "ville"],
    ["z1", "a1", 3, "Besançon"],
    ["z2", "a2", 10, "Orléans"],
    ["z3", "a3", 7, "Köln"],
]
SECOND_SHEET = [
    ["other", "sheet"],
    ["should", "not appear"],
]
BOOK = [("Data", FIRST_SHEET), ("Ignored", SECOND_SHEET)]
HEADER_ONLY_BOOK = [("Data", [["a", "b"]]), ("More", [["x", "y"], ["1", "2"]])]
EMPTY_FIRST_BOOK = [("Data", []), ("More", [["x", "y"], ["1", "2"]])]

XLSX_BOOK = build_xlsx(BOOK)
XLS_BOOK = build_xls(BOOK)
XLSX_HEADER_ONLY = build_xlsx(HEADER_ONLY_BOOK)
XLS_HEADER_ONLY = build_xls(HEADER_ONLY_BOOK)
XLSX_EMPTY_FIRST = build_xlsx(EMPTY_FIRST_BOOK)
XLS_EMPTY_FIRST = build_xls(EMPTY_FIRST_BOOK)
PLAIN_ZIP = build_plain_zip()
