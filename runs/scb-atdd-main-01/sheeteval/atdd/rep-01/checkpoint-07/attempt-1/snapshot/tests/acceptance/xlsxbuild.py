"""Minimal stdlib-only .xlsx writer used to build test fixtures.

Supports numbers, strings (inline), booleans, formulas with cached values,
and cell comments (notes).
"""
import re
import zipfile
from xml.sax.saxutils import escape


class Formula:
    def __init__(self, formula, cached=None):
        self.formula = formula
        self.cached = cached


def _col_row(coord):
    m = re.fullmatch(r"([A-Z]+)(\d+)", coord)
    col = 0
    for ch in m.group(1):
        col = col * 26 + (ord(ch) - 64)
    return col, int(m.group(2))


def _cell_xml(coord, value):
    if isinstance(value, Formula):
        f = "<f>%s</f>" % escape(value.formula)
        c = value.cached
        if c is None:
            # formula without a cached value (as written by tools that do not calculate)
            return '<c r="%s">%s</c>' % (coord, f)
        if isinstance(c, bool):
            return '<c r="%s" t="b">%s<v>%d</v></c>' % (coord, f, int(c))
        if isinstance(c, (int, float)):
            return '<c r="%s">%s<v>%r</v></c>' % (coord, f, c)
        return '<c r="%s" t="str">%s<v>%s</v></c>' % (coord, f, escape(str(c)))
    if value is None:
        return ""
    if isinstance(value, bool):
        return '<c r="%s" t="b"><v>%d</v></c>' % (coord, int(value))
    if isinstance(value, (int, float)):
        return '<c r="%s"><v>%r</v></c>' % (coord, value)
    return '<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (
        coord,
        escape(str(value)),
    )


def _sheet_xml(cells, has_comments):
    rows = {}
    for coord, value in cells.items():
        col, row = _col_row(coord)
        rows.setdefault(row, []).append((col, coord, value))
    parts = []
    for r in sorted(rows):
        cs = "".join(_cell_xml(coord, v) for _, coord, v in sorted(rows[r]))
        parts.append('<row r="%d">%s</row>' % (r, cs))
    legacy = '<legacyDrawing r:id="rId2"/>' if has_comments else ""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheetData>%s</sheetData>%s</worksheet>" % ("".join(parts), legacy)
    )


def _comments_xml(comments):
    items = []
    for coord, text in comments.items():
        items.append(
            '<comment ref="%s" authorId="0"><text><r><t xml:space="preserve">%s</t></r></text></comment>'
            % (coord, escape(text))
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<comments xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<authors><author>key</author></authors><commentList>%s</commentList></comments>"
        % "".join(items)
    )


def _vml_xml(comments):
    shapes = []
    for i, coord in enumerate(comments):
        col, row = _col_row(coord)
        shapes.append(
            '<v:shape id="_x0000_s%d" type="#_x0000_t202" style="position:absolute;visibility:hidden" '
            'fillcolor="#ffffe1"><v:textbox/><x:ClientData ObjectType="Note">'
            "<x:MoveWithCells/><x:SizeWithCells/><x:AutoFill>False</x:AutoFill>"
            "<x:Row>%d</x:Row><x:Column>%d</x:Column></x:ClientData></v:shape>"
            % (1025 + i, row - 1, col - 1)
        )
    return (
        '<xml xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office" '
        'xmlns:x="urn:schemas-microsoft-com:office:excel">'
        '<v:shapetype id="_x0000_t202" coordsize="21600,21600" o:spt="202" path="m,l,21600r21600,l21600,xe">'
        '<v:stroke joinstyle="miter"/><v:path gradientshapeok="t" o:connecttype="rect"/></v:shapetype>'
        "%s</xml>" % "".join(shapes)
    )


def write_xlsx(path, sheets):
    """sheets: list of (name, cells_dict, comments_dict_or_None)."""
    ct = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="vml" ContentType="application/vnd.openxmlformats-officedocument.vmlDrawing"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    ]
    wb_sheets = []
    wb_rels = []
    files = {}
    for i, (name, cells, comments) in enumerate(sheets, start=1):
        comments = comments or {}
        ct.append(
            '<Override PartName="/xl/worksheets/sheet%d.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % i
        )
        wb_sheets.append('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (escape(name, {'"': "&quot;"}), i, i))
        wb_rels.append(
            '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet%d.xml"/>' % (i, i)
        )
        files["xl/worksheets/sheet%d.xml" % i] = _sheet_xml(cells, bool(comments))
        if comments:
            ct.append(
                '<Override PartName="/xl/comments%d.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.comments+xml"/>' % i
            )
            files["xl/comments%d.xml" % i] = _comments_xml(comments)
            files["xl/drawings/vmlDrawing%d.vml" % i] = _vml_xml(comments)
            files["xl/worksheets/_rels/sheet%d.xml.rels" % i] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" '
                'Target="../comments%d.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/vmlDrawing" '
                'Target="../drawings/vmlDrawing%d.vml"/>'
                "</Relationships>" % (i, i)
            )
    ct.append("</Types>")
    files["[Content_Types].xml"] = "".join(ct)
    files["_rels/.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    files["xl/workbook.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>%s</sheets></workbook>" % "".join(wb_sheets)
    )
    files["xl/_rels/workbook.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">%s</Relationships>'
        % "".join(wb_rels)
    )
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, files[name])
