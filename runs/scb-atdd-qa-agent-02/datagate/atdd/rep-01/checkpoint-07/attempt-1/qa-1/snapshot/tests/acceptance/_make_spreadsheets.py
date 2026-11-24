"""Deterministic, stdlib-only generator for the spreadsheet fixtures.

Run ``python tests/acceptance/_make_spreadsheets.py`` to (re)create the
``.xls`` / ``.xlsx`` files in ``tests/acceptance/data``.  The tests also
import the byte-producing helpers directly for uploads.
"""
import io
import struct
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

DATA_DIR = Path(__file__).resolve().parent / "data"

PEOPLE_HEADER = ["name", "age", "city"]
PEOPLE_ROWS = [
    ["alice", 30, "Oslo"],
    ["bob", 25, "Bergen"],
    ["carol", 41, "Trondheim"],
]
SECOND_SHEET = [["other", "x"], ["ignored", 1], ["also ignored", 2]]


# ------------------------------------------------------------------ xlsx

def _col_letter(index):
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _sheet_xml(rows, strings):
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
           "<sheetData>"]
    for r, row in enumerate(rows, start=1):
        out.append('<row r="%d">' % r)
        for c, value in enumerate(row):
            ref = "%s%d" % (_col_letter(c), r)
            if isinstance(value, (int, float)):
                out.append('<c r="%s"><v>%s</v></c>' % (ref, value))
            else:
                if value not in strings:
                    strings.append(value)
                out.append('<c r="%s" t="s"><v>%d</v></c>' % (ref, strings.index(value)))
        out.append("</row>")
    out.append("</sheetData></worksheet>")
    return "".join(out)


def make_xlsx(sheets):
    """sheets: list of (name, rows)."""
    strings = []
    sheet_xmls = [_sheet_xml(rows, strings) for _, rows in sheets]
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ct = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
          '<Default Extension="xml" ContentType="application/xml"/>',
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
          '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
          '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>']
    for i in range(len(sheets)):
        ct.append('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % (i + 1))
    ct.append("</Types>")
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="%s/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>' % rel_ns)
    wb = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
          '<workbook xmlns="%s" xmlns:r="%s"><sheets>' % (ns, rel_ns)]
    wb_rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    for i, (name, _) in enumerate(sheets):
        wb.append('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(name), i + 1, i + 1))
        wb_rels.append('<Relationship Id="rId%d" Type="%s/worksheet" Target="worksheets/sheet%d.xml"/>'
                       % (i + 1, rel_ns, i + 1))
    n = len(sheets)
    wb.append("</sheets></workbook>")
    wb_rels.append('<Relationship Id="rId%d" Type="%s/styles" Target="styles.xml"/>' % (n + 1, rel_ns))
    wb_rels.append('<Relationship Id="rId%d" Type="%s/sharedStrings" Target="sharedStrings.xml"/>' % (n + 2, rel_ns))
    wb_rels.append("</Relationships>")
    sst = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<sst xmlns="%s" count="%d" uniqueCount="%d">' % (ns, len(strings), len(strings))]
    for s in strings:
        sst.append("<si><t>%s</t></si>" % escape(s))
    sst.append("</sst>")
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<styleSheet xmlns="%s">'
              '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
              '<fills count="2"><fill><patternFill patternType="none"/></fill>'
              '<fill><patternFill patternType="gray125"/></fill></fills>'
              '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
              '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
              '</styleSheet>' % ns)
    parts = [("[Content_Types].xml", "".join(ct)),
             ("_rels/.rels", rels),
             ("xl/workbook.xml", "".join(wb)),
             ("xl/_rels/workbook.xml.rels", "".join(wb_rels)),
             ("xl/styles.xml", styles),
             ("xl/sharedStrings.xml", "".join(sst))]
    for i, xml in enumerate(sheet_xmls):
        parts.append(("xl/worksheets/sheet%d.xml" % (i + 1), xml))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in parts:
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, text.encode("utf-8"))
    return buf.getvalue()


# ------------------------------------------------------------------ xls

def _rec(rtype, data=b""):
    return struct.pack("<HH", rtype, len(data)) + data


def _bof(kind):
    return _rec(0x0809, struct.pack("<HHHHII", 0x0600, kind, 0x0DBB, 0x07CC, 0, 0x06))


def _short_ustr(s):
    raw = s.encode("latin-1")
    return struct.pack("<BB", len(s), 0) + raw


def _long_ustr(s):
    raw = s.encode("latin-1")
    return struct.pack("<HB", len(s), 0) + raw


def _font():
    return _rec(0x0031, struct.pack("<HHHHHBBBB", 200, 0, 0x7FFF, 400, 0, 0, 0, 0, 0)
                + _short_ustr("Arial"))


def _xf(style):
    type_prot = 0xFFF5 if style else 0x0001
    used = 0x00 if style else 0xF8
    return _rec(0x00E0, struct.pack("<HHHBBBBIIH", 0, 0, type_prot, 0x20, 0, 0, used,
                                    0, 0, 0x20C0))


def _sheet_stream(rows, sst):
    out = [_bof(0x0010)]
    ncols = max(len(r) for r in rows)
    out.append(_rec(0x0200, struct.pack("<IIHHH", 0, len(rows), 0, ncols, 0)))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            if isinstance(value, (int, float)):
                out.append(_rec(0x0203, struct.pack("<HHHd", r, c, 15, float(value))))
            else:
                if value not in sst:
                    sst.append(value)
                out.append(_rec(0x00FD, struct.pack("<HHHI", r, c, 15, sst.index(value))))
    out.append(_rec(0x000A))
    return b"".join(out)


def _workbook_stream(sheets):
    sst = []
    sheet_streams = [_sheet_stream(rows, sst) for _, rows in sheets]
    head = [_bof(0x0005), _rec(0x0042, struct.pack("<H", 1200))]
    # WRITEACCESS padded with spaces; doubles as filler so that the stream
    # exceeds the 4096-byte mini-stream cutoff of the compound document.
    wa = struct.pack("<HB", 4, 0) + b"test"
    head.append(_rec(0x005C, wa + b" " * (4200 - len(wa))))
    head.append(_rec(0x0022, struct.pack("<H", 0)))  # DATEMODE 1900
    head.extend(_font() for _ in range(5))
    head.extend(_xf(True) for _ in range(15))
    head.append(_xf(False))
    sst_data = struct.pack("<II", len(sst), len(sst)) + b"".join(_long_ustr(s) for s in sst)
    tail_sst = _rec(0x00FC, sst_data)
    eof = _rec(0x000A)
    bs_sizes = [4 + 6 + 2 + len(name) for name, _ in sheets]
    offset = sum(len(p) for p in head) + sum(bs_sizes) + len(tail_sst) + len(eof)
    boundsheets = []
    for (name, _), stream in zip(sheets, sheet_streams):
        boundsheets.append(_rec(0x0085, struct.pack("<IBB", offset, 0, 0) + _short_ustr(name)))
        offset += len(stream)
    return b"".join(head) + b"".join(boundsheets) + tail_sst + eof + b"".join(sheet_streams)


def _ole(stream):
    SECT = 512
    ENDCHAIN, FREE, FATSECT, NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
    assert len(stream) >= 4096
    nsect = (len(stream) + SECT - 1) // SECT
    assert nsect + 2 <= 128
    header = bytearray()
    header += bytes.fromhex("D0CF11E0A1B11AE1") + b"\0" * 16
    header += struct.pack("<HHHHH", 0x003E, 0x0003, 0xFFFE, 9, 6)
    header += b"\0" * 6
    header += struct.pack("<IIIIIIIII", 0, 1, 1, 0, 4096, ENDCHAIN, 0, ENDCHAIN, 0)
    header += struct.pack("<I", 0) + struct.pack("<I", FREE) * 108
    assert len(header) == SECT
    fat = [FATSECT, ENDCHAIN]
    for i in range(nsect):
        fat.append(2 + i + 1 if i < nsect - 1 else ENDCHAIN)
    fat += [FREE] * (128 - len(fat))
    fat_bytes = struct.pack("<128I", *fat)

    def entry(name, etype, child, start, size):
        if name:
            enc = (name + "\0").encode("utf-16-le")
            nlen = len(enc)
        else:
            enc, nlen = b"", 0
        e = enc.ljust(64, b"\0") + struct.pack("<HBB", nlen, etype, 1 if name else 0)
        e += struct.pack("<III", NOSTREAM, NOSTREAM, child)
        e += b"\0" * 16 + struct.pack("<I", 0) + b"\0" * 16
        e += struct.pack("<III", start, size, 0)
        assert len(e) == 128
        return e

    directory = (entry("Root Entry", 5, 1, ENDCHAIN, 0)
                 + entry("Workbook", 2, NOSTREAM, 2, len(stream))
                 + entry("", 0, NOSTREAM, 0, 0) + entry("", 0, NOSTREAM, 0, 0))
    body = stream + b"\0" * (nsect * SECT - len(stream))
    return bytes(header) + fat_bytes + directory + body


def make_xls(sheets):
    return _ole(_workbook_stream(sheets))


# ------------------------------------------------------------------ fixtures

def people_sheets():
    return [("People", [PEOPLE_HEADER] + PEOPLE_ROWS), ("Other", SECOND_SHEET)]


def header_only_sheets():
    return [("Only", [PEOPLE_HEADER]), ("Other", SECOND_SHEET)]


FIXTURES = {
    "people.xlsx": lambda: make_xlsx(people_sheets()),
    "people.xls": lambda: make_xls(people_sheets()),
    "header_only.xlsx": lambda: make_xlsx(header_only_sheets()),
    "header_only.xls": lambda: make_xls(header_only_sheets()),
}


def main():
    for name, build in FIXTURES.items():
        (DATA_DIR / name).write_bytes(build())


if __name__ == "__main__":
    main()
