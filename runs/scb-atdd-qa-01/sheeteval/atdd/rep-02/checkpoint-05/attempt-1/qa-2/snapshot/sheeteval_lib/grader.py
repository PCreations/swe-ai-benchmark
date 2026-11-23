"""Core grading logic."""
from __future__ import annotations

import sys
import zipfile
from dataclasses import dataclass

from . import yamlish
from .render import render_number
from . import formula as fx
from .xlsx import InvalidCoordinate, Workbook, col_letter, parse_coordinate

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
FLAGS_HEADER = "flags"
CHECKLIST_SUFFIX = "_Checklist"
SUPPORTED_KINDS = ("literal", "expression", "computed", "reference", "reference_expr", "result", "boolean")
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
    depends: object = None
    target: object = None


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

    def log(self, sheet: str, cell: str, kind: str, correct, outcome: str | None = None) -> None:
        if self.opts.log:
            if outcome is None:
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
        depends=block.get("depends"),
        target=block.get("target"),
    ), None


def resolve_options(rule: Rule, where: str, reporter: Reporter) -> None:
    """Validate tolerance and mode, warning about bad values."""
    tol = rule.raw_tolerance
    if tol is not None:
        if not _is_number(tol):
            reporter.warn(f"{where}: tolerance {tol!r} is not a number; tolerance ignored")
        elif tol < 0:
            reporter.warn(f"{where}: negative tolerance {tol!r}; tolerance ignored")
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


CORRECT = "correct"
INCORRECT = "incorrect"
ERROR = "error"


def _alternate_cells(rule: Rule, where: str, reporter: Reporter):
    """Yield (row, col) for each resolvable alternate, warning about bad ones."""
    for alt in rule.alternates or []:
        ref = alt if isinstance(alt, str) else str(alt)
        try:
            yield parse_coordinate(ref)
        except InvalidCoordinate:
            reporter.warn(f"{where}: alternate cell reference '{ref}' could not be resolved; alternate skipped")


def _evaluate_literal(rule, expected, actual, key_sheet, where, reporter) -> str:
    if literal_equal(expected, actual, rule.tolerance):
        return CORRECT
    for arow, acol in _alternate_cells(rule, where, reporter):
        alt_value = key_sheet.value(arow, acol) if key_sheet is not None else None
        if literal_equal(alt_value, actual, rule.tolerance):
            return CORRECT
    return INCORRECT


def _evaluate_expression(rule, row, col, key_sheet, sub_sheet, where, reporter) -> str:
    key_formula = key_sheet.formula(row, col) if key_sheet is not None else None
    if key_formula is None:
        reporter.warn(f"{where}: answer key cell has no formula for 'expression' rule; rule scores 0")
        return ERROR
    sub_formula = sub_sheet.formula(row, col) if sub_sheet is not None else None
    if sub_formula is None:
        return INCORRECT
    actual = fx.normalize(sub_formula)
    if fx.normalize(key_formula) == actual:
        return CORRECT
    for arow, acol in _alternate_cells(rule, where, reporter):
        alt_formula = key_sheet.formula(arow, acol)
        if alt_formula is None:
            reporter.warn(f"{where}: alternate cell {col_letter(acol)}{arow} has no formula; alternate skipped")
            continue
        if fx.normalize(alt_formula) == actual:
            return CORRECT
    return INCORRECT


def _numeric_result(value):
    # Spreadsheets carry 15 significant digits: 2+12/5-1 is 3.4, not
    # 3.4000000000000004.  Round evaluated results accordingly.
    if isinstance(value, float) and value == value and value not in (float("inf"), float("-inf")):
        value = float(f"{value:.15g}")
    if isinstance(value, float) and value.is_integer() and abs(value) < 2 ** 53:
        return int(value)
    return value


def _evaluate_computed(rule, row, col, expected, key_sheet, sub_sheet, where, reporter) -> str:
    sub_formula = sub_sheet.formula(row, col) if sub_sheet is not None else None
    if sub_formula is None:
        return INCORRECT
    try:
        actual = _numeric_result(fx.scalar(fx.Evaluator(sub_sheet).evaluate_cell(row, col, sub_formula)))
    except fx.UnsupportedFunction as exc:
        reporter.warn(f"{where}: unsupported function '{exc.name}' in formula; rule scores 0")
        return ERROR
    except fx.CircularReference:
        reporter.warn(f"{where}: circular reference in formula; rule scores 0")
        return ERROR
    except fx.FormulaSyntaxError as exc:
        reporter.warn(f"{where}: malformed formula '{sub_formula}' ({exc}); rule scores 0")
        return ERROR
    except fx.EvalError:
        return INCORRECT
    except RecursionError:
        reporter.warn(f"{where}: formula is too deeply nested; rule scores 0")
        return ERROR
    if _computed_equal(expected, actual, rule.tolerance):
        return CORRECT
    for arow, acol in _alternate_cells(rule, where, reporter):
        alt_value = key_sheet.value(arow, acol) if key_sheet is not None else None
        if _computed_equal(alt_value, actual, rule.tolerance):
            return CORRECT
    return INCORRECT


def _computed_equal(expected, actual, tolerance) -> bool:
    if literal_equal(expected, actual, tolerance):
        return True
    # Evaluated results carry 15 significant digits; an answer-key value
    # stored at full binary precision (e.g. 10/3 = 3.3333333333333335)
    # must still match, so compare both sides at the same precision.
    if _value_kind(expected) == "number" and _value_kind(actual) == "number":
        if literal_equal(_numeric_result(float(expected)), _numeric_result(float(actual)), tolerance):
            return True
    # A comparison result (TRUE/FALSE) also matches a key holding its
    # numeric equivalent 1/0.
    if isinstance(actual, bool) and _value_kind(expected) == "number":
        return literal_equal(expected, int(actual), tolerance)
    return False


class _EvalFailed(Exception):
    """Formula evaluation failed; carries the grading status to return."""

    def __init__(self, status):
        super().__init__(status)
        self.status = status


def _eval_formula(sheet, row, col, formula, where, reporter):
    """Evaluate `formula` as the content of (row, col) on `sheet`; raise _EvalFailed on errors."""
    try:
        return _numeric_result(fx.scalar(fx.Evaluator(sheet).evaluate_cell(row, col, formula)))
    except fx.UnsupportedFunction as exc:
        reporter.warn(f"{where}: unsupported function '{exc.name}' in formula; rule scores 0")
        raise _EvalFailed(ERROR)
    except fx.CircularReference:
        reporter.warn(f"{where}: circular reference in formula; rule scores 0")
        raise _EvalFailed(ERROR)
    except fx.FormulaSyntaxError as exc:
        reporter.warn(f"{where}: malformed formula '{formula}' ({exc}); rule scores 0")
        raise _EvalFailed(ERROR)
    except fx.EvalError:
        raise _EvalFailed(INCORRECT)
    except RecursionError:
        reporter.warn(f"{where}: formula is too deeply nested; rule scores 0")
        raise _EvalFailed(ERROR)


def _reference_equal(expected, actual, tolerance) -> bool:
    return _computed_equal(expected, actual, tolerance) or _computed_equal(actual, expected, tolerance)


def _evaluate_reference(rule, row, col, key_sheet, sub_sheet, where, reporter, require_formula) -> str:
    key_formula = key_sheet.formula(row, col) if key_sheet is not None else None
    if key_formula is None:
        reporter.warn(f"{where}: answer key cell has no formula for '{rule.kind}' rule; rule scores 0")
        return ERROR
    sub_formula = sub_sheet.formula(row, col) if sub_sheet is not None else None
    if require_formula and sub_formula is None:
        return INCORRECT
    try:
        if sub_formula is not None:
            actual = _eval_formula(sub_sheet, row, col, sub_formula, where, reporter)
        else:
            actual = sub_sheet.value(row, col) if sub_sheet is not None else None
        expected = _eval_formula(sub_sheet, row, col, key_formula, where, reporter)
        if _reference_equal(expected, actual, rule.tolerance):
            return CORRECT
        for arow, acol in _alternate_cells(rule, where, reporter):
            alt_formula = key_sheet.formula(arow, acol)
            if alt_formula is None:
                reporter.warn(f"{where}: alternate cell {col_letter(acol)}{arow} has no formula; alternate skipped")
                continue
            expected = _eval_formula(sub_sheet, row, col, alt_formula, where, reporter)
            if _reference_equal(expected, actual, rule.tolerance):
                return CORRECT
    except _EvalFailed as exc:
        return exc.status
    return INCORRECT


def _key_cell_exists(key_sheet, row, col) -> bool:
    return key_sheet is not None and (
        key_sheet.value(row, col) is not None or key_sheet.formula(row, col) is not None
    )


def _evaluate_result(rule, row, col, key_sheet, sub_sheet, where, reporter) -> str:
    actual = sub_sheet.value(row, col) if sub_sheet is not None else None
    raw = rule.target if isinstance(rule.target, str) else str(rule.target)
    try:
        trow, tcol = parse_coordinate(raw.strip())
    except InvalidCoordinate:
        reporter.warn(f"{where}: target cell reference '{raw}' could not be resolved; rule scores 0")
        return ERROR
    if not _key_cell_exists(key_sheet, trow, tcol):
        reporter.warn(f"{where}: target cell {col_letter(tcol)}{trow} does not exist in the answer key; rule scores 0")
        return ERROR
    if literal_equal(key_sheet.value(trow, tcol), actual, rule.tolerance):
        return CORRECT
    for arow, acol in _alternate_cells(rule, where, reporter):
        if not _key_cell_exists(key_sheet, arow, acol):
            reporter.warn(
                f"{where}: alternate target cell {col_letter(acol)}{arow} does not exist in the answer key; "
                "alternate skipped"
            )
            continue
        if literal_equal(key_sheet.value(arow, acol), actual, rule.tolerance):
            return CORRECT
    return INCORRECT


def is_truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if _is_number(value):
        return value != 0
    if isinstance(value, str):
        return value.lower() in ("true", "yes")
    return False


def evaluate(rule: Rule, row: int, col: int, key_sheet, sub_sheet, where: str, reporter: Reporter) -> str:
    expected = key_sheet.value(row, col) if key_sheet is not None else None
    if rule.kind == "expression":
        return _evaluate_expression(rule, row, col, key_sheet, sub_sheet, where, reporter)
    if rule.kind == "computed":
        return _evaluate_computed(rule, row, col, expected, key_sheet, sub_sheet, where, reporter)
    if rule.kind in ("reference", "reference_expr"):
        return _evaluate_reference(rule, row, col, key_sheet, sub_sheet, where, reporter,
                                   rule.kind == "reference_expr")
    if rule.kind == "result":
        return _evaluate_result(rule, row, col, key_sheet, sub_sheet, where, reporter)
    if rule.kind == "boolean":
        value = sub_sheet.value(row, col) if sub_sheet is not None else None
        return CORRECT if is_truthy(value) else INCORRECT
    actual = sub_sheet.value(row, col) if sub_sheet is not None else None
    return _evaluate_literal(rule, expected, actual, key_sheet, where, reporter)




# ---------------------------------------------------------------- flags / manifest config

RECOGNIZED_FLAGS = "FCM"
DEFAULT_THRESHOLD_MESSAGE = "Minimum score not met."


@dataclass
class Flags:
    fatal: bool = False
    concealed: bool = False
    manual: bool = False


def parse_flags(raw, where: str, reporter: Reporter) -> Flags:
    flags = Flags()
    if _is_blank(raw):
        return flags
    text = raw if isinstance(raw, str) else render_number(raw) if _is_number(raw) else str(raw)
    text = text.strip()
    if text.lower() == "manual":  # long form kept for backwards compatibility
        flags.manual = True
        return flags
    unknown = []
    for ch in text:
        up = ch.upper()
        if up == "F":
            flags.fatal = True
        elif up == "C":
            flags.concealed = True
        elif up == "M":
            flags.manual = True
        elif not ch.isspace():
            unknown.append(ch)
    if unknown:
        reporter.warn(f"{where}: unrecognized flag character(s) {''.join(unknown)!r} in {text!r}; ignored")
    return flags


@dataclass
class SheetConfig:
    name: str
    min_score: float | None = None
    message: str = DEFAULT_THRESHOLD_MESSAGE


def _to_number(value):
    if _is_number(value):
        return float(value)
    if isinstance(value, str):
        try:
            num = float(value.strip())
        except ValueError:
            return None
        if num != num or num in (float("inf"), float("-inf")):
            return None
        return num
    return None


def read_manifest_config(key: Workbook, reporter: Reporter) -> list[SheetConfig]:
    sheet = key.sheet(MANIFEST_SHEET)
    if sheet is None:
        raise FatalError(f"answer key has no '{MANIFEST_SHEET}' worksheet")
    rows = sheet.rows()
    if not rows:
        return []
    col = _find_column(rows[0], MANIFEST_HEADERS)
    if col is None:
        return []
    min_col = _find_column(rows[0], ("min-score",))
    msg_col = _find_column(rows[0], ("threshold-message",))
    configs = []
    for row in rows[1:]:
        value = _cell(row, col)
        if _is_blank(value):
            continue
        cfg = SheetConfig(value if isinstance(value, str) else str(value))
        raw_min = _cell(row, min_col)
        if not _is_blank(raw_min):
            num = _to_number(raw_min)
            if num is None:
                reporter.warn(f"sheet '{cfg.name}': min-score {raw_min!r} is not numeric; threshold ignored")
            else:
                cfg.min_score = num
        raw_msg = _cell(row, msg_col)
        if not _is_blank(raw_msg):
            cfg.message = (raw_msg if isinstance(raw_msg, str) else str(raw_msg)).strip()
        configs.append(cfg)
    return configs


# ---------------------------------------------------------------- sheet grading


def _dependency_list(rule: Rule) -> list:
    deps = rule.depends
    if deps is None:
        return []
    if not isinstance(deps, list):
        deps = [deps]
    return [d for d in deps if not _is_blank(d)]


def _unmet_dependency(rule: Rule, sheet_name: str, passed: dict, where: str, reporter: Reporter,
                      sheet_cells: set | None = None):
    """Return the display text of the first unmet dependency, or None if all are met."""
    unmet = None
    for dep in _dependency_list(rule):
        text = dep.strip() if isinstance(dep, str) else str(dep)
        ref = text
        if "!" in text:
            prefix, _, ref = text.rpartition("!")
            if prefix.strip().strip("'") != sheet_name:
                reporter.warn(f"{where}: dependency '{text}' is not on current sheet '{sheet_name}'; treated as unmet")
                unmet = unmet or text
                continue
        try:
            key = parse_coordinate(ref)
        except InvalidCoordinate:
            reporter.warn(f"{where}: dependency '{text}' is not a valid cell (not on current sheet '{sheet_name}'); treated as unmet")
            unmet = unmet or text
            continue
        if key not in passed:
            # No evaluated rule for that cell on this sheet (no rule at all,
            # a manual/skipped rule, or one that comes later in the checklist).
            reporter.warn(f"{where}: dependency '{text}' is not on current sheet '{sheet_name}' "
                          f"(no evaluated rule for that cell); treated as unmet")
        if not passed.get(key, False):
            unmet = unmet or ref.strip().upper()
    return unmet


def _check_dependencies(rule: Rule, sheet_name: str, where: str, reporter: Reporter, sheet_cells: set) -> None:
    """Warn about dependencies that cannot refer to a rule on the current sheet."""
    for dep in _dependency_list(rule):
        text = dep.strip() if isinstance(dep, str) else str(dep)
        ref = text
        if "!" in text:
            prefix, _, ref = text.rpartition("!")
            if prefix.strip().strip("'") != sheet_name:
                reporter.warn(f"{where}: dependency '{text}' is not on current sheet '{sheet_name}'; treated as unmet")
                continue
        try:
            key = parse_coordinate(ref)
        except InvalidCoordinate:
            reporter.warn(f"{where}: dependency '{text}' is not a valid cell (not on current sheet '{sheet_name}'); treated as unmet")
            continue
        if key not in sheet_cells:
            reporter.warn(f"{where}: dependency '{text}' is not on current sheet '{sheet_name}' "
                          f"(no rule for that cell); treated as unmet")


def grade_sheet(cfg, key: Workbook, sub: Workbook, reporter: Reporter) -> tuple[float, float]:
    if isinstance(cfg, str):
        cfg = SheetConfig(cfg)
    name = cfg.name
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
    rule_lines: list[str] = []
    deferred = cfg.min_score is not None
    header_emitted = False

    def emit_rule_line(line: str) -> None:
        nonlocal header_emitted
        if deferred:
            rule_lines.append(line)
            return
        if not header_emitted:
            reporter.report(f"Sheet '{name}':")
            header_emitted = True
        reporter.report(line)

    passed: dict[tuple[int, int], bool] = {}
    halted = False
    entries = read_checklist(checklist)
    sheet_cells: set = set()
    for raw_coord, _ in entries:
        try:
            sheet_cells.add(parse_coordinate(raw_coord if isinstance(raw_coord, str) else str(raw_coord)))
        except InvalidCoordinate:
            pass
    for raw_coord, raw_flags in entries:
        row, col = parse_coordinate(raw_coord if isinstance(raw_coord, str) else str(raw_coord))
        cell_id = raw_coord.strip() if isinstance(raw_coord, str) else str(raw_coord)
        where = f"{name}.{cell_id}"
        flags = parse_flags(raw_flags, where, reporter)
        if flags.manual:
            continue
        annotation = key_sheet.comment(row, col) if key_sheet is not None else None
        rule, reason = parse_rule(annotation)
        if rule is None:
            reporter.warn(f"{where}: {reason}; rule skipped")
            continue
        if rule.kind not in SUPPORTED_KINDS:
            reporter.warn(f"{where}: unknown rule kind '{rule.kind}'; rule skipped")
            continue
        if rule.kind == "result" and (
            rule.target is None or (isinstance(rule.target, str) and not rule.target.strip())
        ):
            reporter.warn(f"{where}: 'result' rule is missing 'rule.target'; rule skipped")
            continue
        resolve_options(rule, where, reporter)
        shown = "[concealed]" if flags.concealed else cell_id

        if halted:
            # The rule is not evaluated, but its prerequisites are still
            # validated so that bad dependencies are reported.
            _check_dependencies(rule, name, where, reporter, sheet_cells)
            passed[(row, col)] = False
            possible = abs(rule.points) if rule.mode == "penalty" else rule.points
            maximum += possible
            reporter.log(name, cell_id, rule.kind, False, "SKIPPED")
            emit_rule_line(f"  [SKIPPED] {cell_id} {shown}: 0 / {render_number(possible)}")
            continue

        unmet = _unmet_dependency(rule, name, passed, where, reporter, sheet_cells)
        if unmet is not None:
            passed[(row, col)] = False
            possible = abs(rule.points) if rule.mode == "penalty" else rule.points
            maximum += possible
            reporter.log(name, cell_id, rule.kind, False, "PREREQ")
            emit_rule_line(
                f"  [PREREQ] {cell_id} {shown}: 0 / {render_number(possible)} (requires {unmet})"
            )
            if flags.fatal:
                # A gated rule did not reach a CORRECT outcome: the fatal halt fires.
                halted = True
            continue

        status = evaluate(rule, row, col, key_sheet, sub_sheet, where, reporter)
        correct = status == CORRECT
        passed[(row, col)] = correct
        reporter.log(name, cell_id, rule.kind, correct)
        if status == ERROR:
            got = 0
            if rule.mode != "penalty":
                maximum += rule.points
        elif rule.mode == "penalty":
            got = 0 if correct else -abs(rule.points)
        else:
            got = rule.points if correct else 0
            maximum += rule.points
        earned += got
        outcome = "CORRECT" if correct else "INCORRECT"
        emit_rule_line(f"  [{outcome}] {cell_id} {shown}: {render_number(got)} / {render_number(rule.points)}")
        if flags.fatal and not correct:
            halted = True

    if deferred:
        reporter.report(f"Sheet '{name}':")
        if earned < cfg.min_score:
            earned = 0
            reporter.report(f"  {cfg.message}")
        else:
            for line in rule_lines:
                reporter.report(line)
    elif not header_emitted:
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
    for cfg in read_manifest_config(key, reporter):
        e, m = grade_sheet(cfg, key, sub, reporter)
        earned += e
        maximum += m
    reporter.report(f"Total: {render_number(earned)} / {render_number(maximum)}")
    return earned, maximum
