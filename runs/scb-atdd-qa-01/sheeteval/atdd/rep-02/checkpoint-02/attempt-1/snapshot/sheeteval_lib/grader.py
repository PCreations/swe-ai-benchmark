"""Core grading logic."""
from __future__ import annotations

import sys
import zipfile
from dataclasses import dataclass

from . import yamlish
from .render import render_number
from .xlsx import InvalidCoordinate, Workbook, parse_coordinate

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
FLAGS_HEADER = "flags"
CHECKLIST_SUFFIX = "_Checklist"
SUPPORTED_KINDS = ("literal",)
MODES = ("award", "penalty")


class FatalError(Exception):
    """A user-facing fatal error (exit code 1)."""


@dataclass
class Options:
    log: bool = False
    quiet_warnings: bool = False
    detailed: bool = False
    collect_report: bool = False


@dataclass
class Rule:
    kind: str
    points: float
    tolerance: float | None = None
    mode: str = "award"
    raw_tolerance: object = None
    raw_mode: object = None
    alternates: list | None = None


class Reporter:
    def __init__(self, opts: Options, stream=None):
        self.opts = opts
        self.stream = stream or sys.stderr
        self.report_lines: list[str] = []

    def report(self, line: str) -> None:
        """Emit a report line: streamed to stdout with --detailed, collected for --report-file."""
        if self.opts.collect_report:
            self.report_lines.append(line)
        if self.opts.detailed:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def warn(self, message: str) -> None:
        if not self.opts.quiet_warnings:
            self.stream.write(f"Warning: {message}\n")
            self.stream.flush()

    def log(self, sheet: str, cell: str, kind: str, correct: bool) -> None:
        if self.opts.log:
            outcome = "CORRECT" if correct else "INCORRECT"
            self.stream.write(f"LOG {sheet}.{cell}: {kind} {outcome}\n")
            self.stream.flush()


def _open_workbook(path: str, label: str) -> Workbook:
    try:
        return Workbook(path)
    except zipfile.BadZipFile as exc:
        raise FatalError(f"{label} is not a valid .xlsx workbook: {path}") from exc


def _find_column(header_row: list, names: tuple) -> int | None:
    """Index of the leftmost header cell matching any of names (case-sensitive)."""
    for idx, value in enumerate(header_row):
        if isinstance(value, str) and value in names:
            return idx
    return None


def _cell(row: list, idx: int | None):
    if idx is None or idx >= len(row):
        return None
    return row[idx]


def _is_blank(value) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def read_manifest(key: Workbook) -> list[str]:
    sheet = key.sheet(MANIFEST_SHEET)
    if sheet is None:
        raise FatalError(f"answer key has no '{MANIFEST_SHEET}' worksheet")
    rows = sheet.rows()
    if not rows:
        return []
    col = _find_column(rows[0], MANIFEST_HEADERS)
    if col is None:
        return []
    names = []
    for row in rows[1:]:
        value = _cell(row, col)
        if _is_blank(value):
            continue
        names.append(value if isinstance(value, str) else str(value))
    return names


def read_checklist(sheet) -> list[tuple[object, object]]:
    rows = sheet.rows()
    if not rows:
        return []
    col = _find_column(rows[0], CHECKLIST_HEADERS)
    if col is None:
        return []
    flags_col = _find_column(rows[0], (FLAGS_HEADER,))
    entries = []
    for row in rows[1:]:
        coord = _cell(row, col)
        if _is_blank(coord):
            continue
        entries.append((coord, _cell(row, flags_col)))
    return entries


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_rule(annotation) -> tuple[Rule | None, str | None]:
    """Return (rule, None) or (None, reason)."""
    if annotation is None or not str(annotation).strip():
        return None, "no annotation"
    try:
        data = yamlish.load(annotation)
    except Exception as exc:
        return None, f"annotation is not valid YAML ({str(exc).splitlines()[0] if str(exc) else 'parse error'})"
    if not isinstance(data, dict) or not isinstance(data.get("rule"), dict):
        return None, "annotation has no 'rule' block"
    block = data["rule"]
    if "kind" not in block or block["kind"] is None:
        return None, "rule is missing 'kind'"
    if "points" not in block or not _is_number(block["points"]):
        return None, "rule is missing a numeric 'points'"
    alternates = data.get("alternates")
    if alternates is not None and not isinstance(alternates, list):
        alternates = [alternates]
    return Rule(
        kind=str(block["kind"]),
        points=block["points"],
        raw_tolerance=block.get("tolerance"),
        raw_mode=block.get("mode"),
        alternates=alternates,
    ), None


def resolve_options(rule: Rule, where: str, reporter: Reporter) -> None:
    """Validate tolerance and mode, warning about bad values."""
    tol = rule.raw_tolerance
    if tol is not None:
        if not _is_number(tol):
            reporter.warn(f"{where}: tolerance {tol!r} is not a number; tolerance ignored")
        elif tol < 0:
            reporter.warn(f"{where}: tolerance {tol!r} is negative; tolerance ignored")
        else:
            rule.tolerance = float(tol)
    mode = rule.raw_mode
    if mode is None:
        rule.mode = "award"
    elif isinstance(mode, str) and mode.strip().lower() in MODES:
        rule.mode = mode.strip().lower()
    else:
        reporter.warn(f"{where}: unrecognized mode {mode!r}; defaulting to 'award'")
        rule.mode = "award"


def _value_kind(value) -> str:
    if value is None:
        return "empty"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    return type(value).__name__


def literal_equal(expected, actual, tolerance: float | None = None) -> bool:
    if _value_kind(expected) != _value_kind(actual):
        return False
    if tolerance is not None and _is_number(expected) and _is_number(actual):
        return abs(expected - actual) <= tolerance
    return expected == actual


def evaluate(rule: Rule, expected, actual, key_sheet, where: str, reporter: Reporter) -> bool:
    if literal_equal(expected, actual, rule.tolerance):
        return True
    for alt in rule.alternates or []:
        ref = alt if isinstance(alt, str) else str(alt)
        try:
            arow, acol = parse_coordinate(ref)
        except InvalidCoordinate:
            reporter.warn(f"{where}: alternate cell reference '{ref}' could not be resolved; alternate skipped")
            continue
        alt_value = key_sheet.value(arow, acol) if key_sheet is not None else None
        if literal_equal(alt_value, actual, rule.tolerance):
            return True
    return False


def grade_sheet(name: str, key: Workbook, sub: Workbook, reporter: Reporter) -> tuple[float, float]:
    checklist_name = f"{name}{CHECKLIST_SUFFIX}"
    checklist = key.sheet(checklist_name)
    if checklist is None:
        reporter.warn(f"missing checklist sheet '{checklist_name}'; skipping sheet '{name}'")
        return 0, 0
    key_sheet = key.sheet(name)
    sub_sheet = sub.sheet(name)
    if key_sheet is None:
        reporter.warn(f"answer key has no sheet '{name}'")
    if sub_sheet is None:
        reporter.warn(f"submission has no sheet '{name}'")

    earned = 0
    maximum = 0
    header_done = False
    for raw_coord, flags in read_checklist(checklist):
        row, col = parse_coordinate(raw_coord if isinstance(raw_coord, str) else str(raw_coord))
        cell_id = raw_coord.strip() if isinstance(raw_coord, str) else str(raw_coord)
        if isinstance(flags, str) and flags.strip().lower() == "manual":
            continue
        annotation = key_sheet.comment(row, col) if key_sheet is not None else None
        rule, reason = parse_rule(annotation)
        if rule is None:
            reporter.warn(f"{name}.{cell_id}: {reason}; rule skipped")
            continue
        if rule.kind not in SUPPORTED_KINDS:
            reporter.warn(f"{name}.{cell_id}: unknown rule kind '{rule.kind}'; rule skipped")
            continue
        where = f"{name}.{cell_id}"
        resolve_options(rule, where, reporter)
        expected = key_sheet.value(row, col) if key_sheet is not None else None
        actual = sub_sheet.value(row, col) if sub_sheet is not None else None
        correct = evaluate(rule, expected, actual, key_sheet, where, reporter)
        reporter.log(name, cell_id, rule.kind, correct)
        if rule.mode == "penalty":
            got = 0 if correct else -abs(rule.points)
        else:
            got = rule.points if correct else 0
            maximum += rule.points
        earned += got
        if not header_done:
            reporter.report(f"Sheet '{name}':")
            header_done = True
        outcome = "CORRECT" if correct else "INCORRECT"
        reporter.report(
            f"  [{outcome}] {cell_id} {cell_id}: {render_number(got)} / {render_number(rule.points)}"
        )
    if not header_done:
        reporter.report(f"Sheet '{name}':")
    reporter.report(f"Sheet '{name}': {render_number(earned)} / {render_number(maximum)}")
    reporter.report("")
    return earned, maximum


def grade(key_path: str, sub_path: str, opts: Options, reporter: Reporter | None = None) -> tuple[float, float]:
    reporter = reporter or Reporter(opts)
    key = _open_workbook(key_path, "answer key")
    sub = _open_workbook(sub_path, "submission")
    earned = 0
    maximum = 0
    for name in read_manifest(key):
        e, m = grade_sheet(name, key, sub, reporter)
        earned += e
        maximum += m
    reporter.report(f"Total: {render_number(earned)} / {render_number(maximum)}")
    return earned, maximum
