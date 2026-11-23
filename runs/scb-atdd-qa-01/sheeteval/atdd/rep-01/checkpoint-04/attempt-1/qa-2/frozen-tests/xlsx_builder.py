"""Minimal stdlib-only .xlsx writer used by the acceptance tests.

Supports numbers, strings, booleans, formulas with cached values and
cell comments (annotations).
"""
import re
import zipfile
from xml.sax.saxutils import escape

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PR = "http://schemas.openxmlformats.org/package/2006/relationships"
REL_BASE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


class Formula:
    def __init__(self, formula, cached):
        self.formula = formula
        self.cached = cached


def _col_index(col):
    n = 0
    for ch in col:
        n = n * 26 + (ord(ch) - 64)
    return n


def _split(coord):
    m = re.fullmatch(r"([A-Z]+)(\d+)", coord)
    if not m:
        raise ValueError(coord)
    return int(m.group(2)), _col_index(m.group(1))


def _value_xml(coord, value):
    formula = ""
    if isinstance(value, Formula):
        formula = "<f>%s</f>" % escape(value.formula)
        value = value.cached
        if isinstance(value, str):
            return '<c r="%s" t="str">%s<v>%s</v></c>' % (coord, formula, escape(value))
    if value is None:
        return '<c r="%s"/>' % coord
    if isinstance(value, bool):
        return '<c r="%s" t="b">%s<v>%d</v></c>' % (coord, formula, int(value))
    if isinstance(value, (int, float)):
        return '<c r="%s">%s<v>%s</v></c>' % (coord, formula, repr(value))
    return '<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (
        coord,
        escape(str(value)),
    )


def _sheet_xml(cells):
    rows = {}
    for coord, value in cells.items():
        r, c = _split(coord)
        rows.setdefault(r, []).append((c, coord, value))
    parts = []
    for r in sorted(rows):
        cs = "".join(_value_xml(coord, v) for _, coord, v in sorted(rows[r]))
        parts.append('<row r="%d">%s</row>' % (r, cs))
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="%s" xmlns:r="%s"><sheetData>%s</sheetData></worksheet>'
        % (NS_MAIN, NS_R, "".join(parts))
    )


def _comments_xml(comments):
    items = []
    for coord in sorted(comments, key=_split):
        items.append(
            '<comment ref="%s" authorId="0"><text><t xml:space="preserve">%s</t></text></comment>'
            % (coord, escape(comments[coord]))
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<comments xmlns="%s"><authors><author>key</author></authors>'
        "<commentList>%s</commentList></comments>" % (NS_MAIN, "".join(items))
    )


STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="%s">'
    '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    "</styleSheet>" % NS_MAIN
)


def write_workbook(path, sheets):
    """sheets: list of (name, cells_dict, comments_dict_or_None)."""
    ct = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    ]
    wb_sheets = []
    wb_rels = []
    files = {}
    for i, entry in enumerate(sheets, start=1):
        name, cells = entry[0], entry[1]
        comments = entry[2] if len(entry) > 2 else None
        ct.append(
            '<Override PartName="/xl/worksheets/sheet%d.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % i
        )
        wb_sheets.append('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(name, {'"': "&quot;"}), i, i))
        wb_rels.append(
            '<Relationship Id="rId%d" Type="%s/worksheet" Target="worksheets/sheet%d.xml"/>' % (i, REL_BASE, i)
        )
        files["xl/worksheets/sheet%d.xml" % i] = _sheet_xml(cells)
        if comments:
            ct.append(
                '<Override PartName="/xl/comments%d.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.comments+xml"/>' % i
            )
            files["xl/comments%d.xml" % i] = _comments_xml(comments)
            files["xl/worksheets/_rels/sheet%d.xml.rels" % i] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="%s">'
                '<Relationship Id="rId1" Type="%s/comments" Target="../comments%d.xml"/>'
                "</Relationships>" % (NS_PR, REL_BASE, i)
            )
    n = len(sheets)
    wb_rels.append('<Relationship Id="rId%d" Type="%s/styles" Target="styles.xml"/>' % (n + 1, REL_BASE))
    ct.append("</Types>")
    files["[Content_Types].xml"] = "".join(ct)
    files["_rels/.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="%s"><Relationship Id="rId1" Type="%s/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>' % (NS_PR, REL_BASE)
    )
    files["xl/workbook.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="%s" xmlns:r="%s"><sheets>%s</sheets></workbook>'
        % (NS_MAIN, NS_R, "".join(wb_sheets))
    )
    files["xl/_rels/workbook.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="%s">%s</Relationships>' % (NS_PR, "".join(wb_rels))
    )
    files["xl/styles.xml"] = STYLES
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, files[name])
