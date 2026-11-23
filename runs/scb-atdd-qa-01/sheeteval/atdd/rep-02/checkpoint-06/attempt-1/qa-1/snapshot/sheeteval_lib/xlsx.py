"""Dependency-free reader for .xlsx workbooks (values, cached formula results, comments)."""
from __future__ import annotations

import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"

_COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")
MAX_COL = 16384
MAX_ROW = 1048576


class InvalidCoordinate(ValueError):
    pass


def parse_coordinate(text) -> tuple[int, int]:
    """Parse an A1 reference into (row, col). Raises InvalidCoordinate."""
    if not isinstance(text, str):
        raise InvalidCoordinate(f"invalid cell coordinate: {text!r}")
    m = _COORD_RE.match(text.strip())
    if not m:
        raise InvalidCoordinate(f"invalid cell coordinate: {text!r}")
    col = 0
    for ch in m.group(1).upper():
        col = col * 26 + (ord(ch) - 64)
    row = int(m.group(2))
    if not (1 <= row <= MAX_ROW and 1 <= col <= MAX_COL):
        raise InvalidCoordinate(f"invalid cell coordinate: {text!r}")
    return row, col


def normalize_coordinate(text) -> str:
    row, col = parse_coordinate(text)
    return f"{col_letter(col)}{row}"


def col_letter(idx: int) -> str:
    s = ""
    while idx:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _text_of(elem) -> str:
    """Concatenate <t> text of a string item, ignoring phonetic runs."""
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


def _parse_number(text: str):
    text = text.strip()
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    value = float(text)
    return value


class Sheet:
    def __init__(self, name: str, cells: dict, comments: dict, formulas: dict | None = None):
        self.name = name
        self._formulas = formulas or {}  # (row, col) -> formula text (no leading '=')
        self._cells = cells  # (row, col) -> value
        self._comments = comments  # (row, col) -> text

    def value(self, row: int, col: int):
        key = (row, col)
        if key in self._cells:
            return self._cells[key]
        formula = self._formulas.get(key)
        if formula is None:
            return None
        # Formula without a cached result (e.g. written by openpyxl): the
        # cell's value is the formula evaluated on this sheet.
        if not hasattr(self, "_computed"):
            self._computed = {}
        if key not in self._computed:
            self._computed[key] = None
            self._computed[key] = self._evaluate_uncached(row, col, formula)
        return self._computed[key]

    def _evaluate_uncached(self, row, col, formula):
        from . import formula as fx  # local import: formula imports this module

        try:
            result = fx.scalar(fx.Evaluator(self).evaluate_cell(row, col, formula))
        except (fx.FormulaError, fx.EvalError, RecursionError):
            return None
        except Exception:  # pragma: no cover - defensive
            return None
        if isinstance(result, float) and result == result and result not in (float("inf"), float("-inf")):
            result = float(f"{result:.15g}")
            if result.is_integer() and abs(result) < 2 ** 53:
                result = int(result)
        return result

    def formula(self, row: int, col: int):
        return self._formulas.get((row, col))

    def comment(self, row: int, col: int):
        return self._comments.get((row, col))

    def rows(self):
        """Return list of rows (list of values) from row 1 to max row."""
        if not self._cells:
            return []
        max_row = max(r for r, _ in self._cells)
        max_col = max(c for _, c in self._cells)
        out = []
        for r in range(1, max_row + 1):
            out.append([self._cells.get((r, c)) for c in range(1, max_col + 1)])
        return out


class Workbook:
    def __init__(self, path: str):
        self._zip = zipfile.ZipFile(path)
        self._names = set(self._zip.namelist())
        self._shared = None
        self._sheet_targets: dict[str, str] = {}
        self._cache: dict[str, Sheet] = {}
        self._load_workbook()

    # -- helpers -----------------------------------------------------------
    def _read_xml(self, part: str):
        part = part.lstrip("/")
        if part not in self._names:
            # Case-insensitive fallback.
            lower = {n.lower(): n for n in self._names}
            if part.lower() not in lower:
                return None
            part = lower[part.lower()]
        return ET.fromstring(self._zip.read(part))

    def _rels(self, part: str) -> dict[str, tuple[str, str]]:
        directory, base = posixpath.split(part.lstrip("/"))
        rels_part = posixpath.join(directory, "_rels", base + ".rels")
        root = self._read_xml(rels_part)
        out = {}
        if root is None:
            return out
        for rel in root:
            if _local(rel.tag) != "Relationship":
                continue
            if rel.get("TargetMode") == "External":
                continue
            target = rel.get("Target", "")
            if target.startswith("/"):
                resolved = target.lstrip("/")
            else:
                resolved = posixpath.normpath(posixpath.join(directory, target))
            out[rel.get("Id")] = (rel.get("Type", ""), resolved)
        return out

    def _workbook_part(self) -> str:
        for _id, (typ, target) in self._rels("").items():
            if typ.endswith("/officeDocument"):
                return target
        return "xl/workbook.xml"

    def _load_workbook(self):
        wb_part = self._workbook_part()
        root = self._read_xml(wb_part)
        if root is None:
            raise ValueError("workbook part not found")
        rels = self._rels(wb_part)
        self._wb_rels = rels
        for elem in root.iter():
            if _local(elem.tag) != "sheet":
                continue
            rid = elem.get(f"{{{NS_REL}}}id")
            name = elem.get("name")
            if rid in rels and name is not None:
                self._sheet_targets[name] = rels[rid][1]

    def _shared_strings(self) -> list[str]:
        if self._shared is None:
            self._shared = []
            for _id, (typ, target) in self._wb_rels.items():
                if typ.endswith("/sharedStrings"):
                    root = self._read_xml(target)
                    if root is not None:
                        self._shared = [_text_of(si) for si in root if _local(si.tag) == "si"]
                    break
        return self._shared

    # -- public ------------------------------------------------------------
    @property
    def sheetnames(self) -> list[str]:
        return list(self._sheet_targets)

    def has_sheet(self, name: str) -> bool:
        return name in self._sheet_targets

    def sheet(self, name: str) -> Sheet | None:
        if name not in self._sheet_targets:
            return None
        if name not in self._cache:
            self._cache[name] = self._load_sheet(name, self._sheet_targets[name])
        return self._cache[name]

    def _load_sheet(self, name: str, part: str) -> Sheet:
        root = self._read_xml(part)
        cells = {}
        formulas = {}
        if root is not None:
            shared = None
            for row_elem in root.iter(f"{{{NS_MAIN}}}row"):
                row_idx = row_elem.get("r")
                current_row = int(row_idx) if row_idx else None
                next_col = 1
                for c in row_elem:
                    if _local(c.tag) != "c":
                        continue
                    ref = c.get("r")
                    if ref:
                        r, col = parse_coordinate(ref)
                    else:
                        r, col = current_row, next_col
                    next_col = col + 1
                    typ = c.get("t", "n")
                    f_elem = c.find(f"{{{NS_MAIN}}}f")
                    if f_elem is not None and f_elem.text and f_elem.text.strip():
                        formulas[(r, col)] = f_elem.text
                    v_elem = c.find(f"{{{NS_MAIN}}}v")
                    v = v_elem.text if v_elem is not None else None
                    value = None
                    if typ == "inlineStr":
                        is_elem = c.find(f"{{{NS_MAIN}}}is")
                        value = _text_of(is_elem) if is_elem is not None else ""
                    elif v is None:
                        value = None
                    elif typ == "s":
                        if shared is None:
                            shared = self._shared_strings()
                        value = shared[int(v)]
                    elif typ in ("str", "e"):
                        value = v
                    elif typ == "b":
                        value = v.strip() not in ("0", "false", "")
                    else:
                        try:
                            value = _parse_number(v)
                        except ValueError:
                            value = v
                    if value is not None:
                        cells[(r, col)] = value
        comments = {}
        for _id, (typ, target) in self._rels(part).items():
            if typ.endswith("/comments"):
                croot = self._read_xml(target)
                if croot is None:
                    continue
                for cm in croot.iter(f"{{{NS_MAIN}}}comment"):
                    ref = cm.get("ref")
                    if not ref:
                        continue
                    try:
                        key = parse_coordinate(ref)
                    except InvalidCoordinate:
                        continue
                    text_elem = cm.find(f"{{{NS_MAIN}}}text")
                    comments[key] = _text_of(text_elem) if text_elem is not None else ""
        return Sheet(name, cells, comments, formulas)
