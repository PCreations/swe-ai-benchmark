"""Minimal, dependency-free .xlsx writer used by the acceptance tests.

Supports shared strings, numbers, booleans, formulas with cached values and
cell comments (notes). Output is byte-for-byte deterministic.
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
RT_DOC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

FIXED_DATE = (2020, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class Formula:
    """A formula cell with a cached (computed) value."""

    formula: str
    cached: Any


def _split(coord: str) -> tuple[int, int]:
    m = re.fullmatch(r"([A-Z]+)(\d+)", coord)
    if not m:
        raise ValueError(coord)
    col = 0
    for ch in m.group(1):
        col = col * 26 + (ord(ch) - 64)
    return int(m.group(2)), col


def col_letter(idx: int) -> str:
    s = ""
    while idx:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def table(rows: list[list[Any]]) -> dict[str, Any]:
    """Convert a 2-D list (starting at A1) to a coord->value dict. None cells are skipped."""
    cells: dict[str, Any] = {}
    for r, row in enumerate(rows, start=1):
        for c, val in enumerate(row, start=1):
            if val is not None:
                cells[f"{col_letter(c)}{r}"] = val
    return cells


def _num(v: Any) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    return repr(v)


def _cell_xml(coord: str, value: Any, sst: list[str], sst_idx: dict[str, int]) -> str:
    def s_index(text: str) -> int:
        if text not in sst_idx:
            sst_idx[text] = len(sst)
            sst.append(text)
        return sst_idx[text]

    if isinstance(value, Formula):
        f = f"<f>{escape(value.formula)}</f>"
        cv = value.cached
        if isinstance(cv, bool):
            return f'<c r="{coord}" t="b">{f}<v>{_num(cv)}</v></c>'
        if isinstance(cv, str):
            return f'<c r="{coord}" t="str">{f}<v>{escape(cv)}</v></c>'
        return f'<c r="{coord}">{f}<v>{_num(cv)}</v></c>'
    if isinstance(value, bool):
        return f'<c r="{coord}" t="b"><v>{_num(value)}</v></c>'
    if isinstance(value, str):
        return f'<c r="{coord}" t="s"><v>{s_index(value)}</v></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{coord}"><v>{_num(value)}</v></c>'
    raise TypeError(type(value))


def write_xlsx(path, sheets: list[tuple[str, dict[str, Any], dict[str, str]]]) -> None:
    """sheets: list of (sheet_name, cells, comments) where comments maps coord -> text."""
    sst: list[str] = []
    sst_idx: dict[str, int] = {}
    files: dict[str, str] = {}

    ct_over = []
    wb_sheets = []
    wb_rels = []

    for i, (name, cells, comments) in enumerate(sheets, start=1):
        all_coords = set(cells) | set(comments)
        rows: dict[int, list[tuple[int, str]]] = {}
        for coord in all_coords:
            r, c = _split(coord)
            rows.setdefault(r, []).append((c, coord))
        row_xml = []
        for r in sorted(rows):
            cxml = []
            for _, coord in sorted(rows[r]):
                if coord in cells:
                    cxml.append(_cell_xml(coord, cells[coord], sst, sst_idx))
            if cxml:
                row_xml.append(f'<row r="{r}">{"".join(cxml)}</row>')
        legacy = '<legacyDrawing r:id="rId2"/>' if comments else ""
        files[f"xl/worksheets/sheet{i}.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            f'<worksheet xmlns="{MAIN_NS}" xmlns:r="{REL_NS}">'
            f'<sheetData>{"".join(row_xml)}</sheetData>{legacy}</worksheet>'
        )
        ct_over.append(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        wb_sheets.append(f'<sheet name="{escape(name, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>')
        wb_rels.append(
            f'<Relationship Id="rId{i}" Type="{RT_DOC}/worksheet" Target="worksheets/sheet{i}.xml"/>'
        )
        if comments:
            clist = []
            shapes = []
            for coord in sorted(comments, key=_split):
                text = comments[coord]
                clist.append(
                    f'<comment ref="{coord}" authorId="0"><text><r><t xml:space="preserve">'
                    f"{escape(text)}</t></r></text></comment>"
                )
                r, c = _split(coord)
                shapes.append(
                    '<v:shape type="#_x0000_t202" style="position:absolute;visibility:hidden" '
                    'fillcolor="#ffffe1" o:insetmode="auto">'
                    '<x:ClientData ObjectType="Note"><x:MoveWithCells/><x:SizeWithCells/>'
                    f"<x:Row>{r - 1}</x:Row><x:Column>{c - 1}</x:Column></x:ClientData></v:shape>"
                )
            files[f"xl/comments{i}.xml"] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<comments xmlns="{MAIN_NS}"><authors><author>key</author></authors>'
                f'<commentList>{"".join(clist)}</commentList></comments>'
            )
            files[f"xl/drawings/vmlDrawing{i}.vml"] = (
                '<xml xmlns:v="urn:schemas-microsoft-com:vml" '
                'xmlns:o="urn:schemas-microsoft-com:office:office" '
                'xmlns:x="urn:schemas-microsoft-com:office:excel">'
                '<v:shapetype id="_x0000_t202" coordsize="21600,21600" o:spt="202" '
                'path="m,l,21600r21600,l21600,xe"><v:stroke joinstyle="miter"/>'
                '<v:path gradientshapeok="t" o:connecttype="rect"/></v:shapetype>'
                f'{"".join(shapes)}</xml>'
            )
            files[f"xl/worksheets/_rels/sheet{i}.xml.rels"] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<Relationships xmlns="{PKG_REL_NS}">'
                f'<Relationship Id="rId1" Type="{RT_DOC}/comments" Target="../comments{i}.xml"/>'
                f'<Relationship Id="rId2" Type="{RT_DOC}/vmlDrawing" '
                f'Target="../drawings/vmlDrawing{i}.vml"/>'
                "</Relationships>"
            )
            ct_over.append(
                f'<Override PartName="/xl/comments{i}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.comments+xml"/>'
            )

    n = len(sheets)
    wb_rels.append(
        f'<Relationship Id="rId{n + 1}" Type="{RT_DOC}/styles" Target="styles.xml"/>'
    )
    wb_rels.append(
        f'<Relationship Id="rId{n + 2}" Type="{RT_DOC}/sharedStrings" Target="sharedStrings.xml"/>'
    )
    files["xl/workbook.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<workbook xmlns="{MAIN_NS}" xmlns:r="{REL_NS}">'
        f'<sheets>{"".join(wb_sheets)}</sheets></workbook>'
    )
    files["xl/_rels/workbook.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<Relationships xmlns="{PKG_REL_NS}">{"".join(wb_rels)}</Relationships>'
    )
    files["xl/styles.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<styleSheet xmlns="{MAIN_NS}">'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        "</styleSheet>"
    )
    sis = "".join(f'<si><t xml:space="preserve">{escape(s)}</t></si>' for s in sst)
    files["xl/sharedStrings.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<sst xmlns="{MAIN_NS}" count="{len(sst)}" uniqueCount="{len(sst)}">{sis}</sst>'
    )
    files["_rels/.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<Relationships xmlns="{PKG_REL_NS}">'
        f'<Relationship Id="rId1" Type="{RT_DOC}/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    files["[Content_Types].xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="vml" ContentType="application/vnd.openxmlformats-officedocument.vmlDrawing"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        f'{"".join(ct_over)}</Types>'
    )

    order = ["[Content_Types].xml", "_rels/.rels"] + sorted(
        k for k in files if k not in ("[Content_Types].xml", "_rels/.rels")
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in order:
            info = zipfile.ZipInfo(name, date_time=FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, files[name].encode("utf-8"))


def rule(kind: str = "literal", points: Any = 5) -> str:
    return f"rule:\n  kind: {kind}\n  points: {points}\n"
