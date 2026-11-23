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
SUPPORTED_KINDS = ("literal", "expression", "computed", "reference", "reference_expr", "result", "boolean",
                   "scenario")
CHECK_COLUMNS = ("check-name", "expected-outcome", "fail-message", "expected-points")
MODES = ("award", "penalty")


class FatalError(Exception):
    """A user-facing fatal error (exit code 1)."""


@dataclass
class Options:
    log: bool = False
    quiet_warnings: bool = False
    detailed: bool = False
    collect_report: bool = False
    check_mode: bool = False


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
    fail_template: object = None
    scenarios: object = None


class Reporter:
    def __init__(self, opts: Options, stream=None):
        self.opts = opts
        self.stream = stream or sys.stderr
        self.report_lines: list[str] = []
        # Structured results for the HTML report.
        self.html_sheets: list[dict] = []
        self.html_total: str = ""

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


def read_checklist_full(sheet) -> list[tuple[object, object, dict]]:
    """Like read_checklist, but also returns the optional check-mode columns."""
    rows = sheet.rows()
    if not rows:
        return []
    col = _find_column(rows[0], CHECKLIST_HEADERS)
    if col is None:
        return []
    flags_col = _find_column(rows[0], (FLAGS_HEADER,))
    extra_cols = {name: _find_column(rows[0], (name,)) for name in CHECK_COLUMNS}
    entries = []
    for row in rows[1:]:
        coord = _cell(row, col)
        if _is_blank(coord):
            continue
        extras = {name: _cell(row, idx) for name, idx in extra_cols.items()}
        entries.append((coord, _cell(row, flags_col), extras))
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
        fail_template=data.get("fail-template"),
        scenarios=data.get("scenarios", block.get("scenarios")),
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


import re as _re

_PLACEHOLDER_RE = _re.compile(
    r"\$(expected|actual|(?:'[^']+'|[A-Za-z_][A-Za-z0-9_.]*)![A-Za-z]{1,3}[0-9]+|[A-Za-z]{1,3}[0-9]+)"
)


def render_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if _is_number(value):
        return render_number(value)
    return str(value)


def render_template(template, expected, actual, sub: Workbook, sheet_name: str, where: str,
                    reporter: Reporter) -> str:
    """Single-pass substitution of $expected, $actual and $<CellRef> placeholders."""
    text = template if isinstance(template, str) else str(template)

    def repl(m):
        token = m.group(1)
        if token == "expected":
            return render_value(expected)
        if token == "actual":
            return render_value(actual)
        target_sheet = sheet_name
        ref = token
        if "!" in token:
            prefix, _, ref = token.rpartition("!")
            target_sheet = prefix.strip("'")
        try:
            row, col = parse_coordinate(ref)
        except InvalidCoordinate:
            return m.group(0)
        sheet = sub.sheet(target_sheet) if sub is not None else None
        if sheet is None or (sheet.value(row, col) is None and sheet.formula(row, col) is None):
            reporter.warn(f"{where}: fail-template placeholder '${token}' not found in submission; "
                          f"substituted with empty text")
            return ""
        return render_value(sheet.value(row, col))

    return _PLACEHOLDER_RE.sub(repl, text)


class _OverlaySheet:
    """A view of a sheet with some cells replaced by plain values."""

    def __init__(self, base, overrides: dict):
        self._base = base
        self._overrides = overrides
        self.name = getattr(base, "name", "")

    def value(self, row, col):
        if (row, col) in self._overrides:
            return self._overrides[(row, col)]
        return self._base.value(row, col) if self._base is not None else None

    def formula(self, row, col):
        if (row, col) in self._overrides:
            return None
        return self._base.formula(row, col) if self._base is not None else None

    def comment(self, row, col):
        return None


def _scenario_cases(rule: Rule, where: str, reporter: Reporter):
    """Return the list of valid (name, overrides, output, tolerance) cases, or None if unusable."""
    raw = rule.scenarios
    if not isinstance(raw, dict) or not raw:
        reporter.warn(f"{where}: 'scenario' rule has no 'scenarios' mapping; rule scores 0")
        return None
    cases = []
    for name, body in raw.items():
        cname = name if isinstance(name, str) else str(name)
        if not isinstance(body, dict) or "input" not in body or "output" not in body:
            reporter.warn(f"{where}: scenario case '{cname}' missing input/output; case skipped")
            continue
        inputs = body.get("input")
        overrides = {}
        if isinstance(inputs, dict):
            for ref, val in inputs.items():
                try:
                    overrides[parse_coordinate(str(ref).strip())] = val
                except InvalidCoordinate:
                    reporter.warn(f"{where}: scenario case '{cname}' has invalid input cell '{ref}'; ignored")
        elif inputs is not None:
            reporter.warn(f"{where}: scenario case '{cname}' input is not a mapping; ignored")
        tol = rule.tolerance
        if body.get("tolerance") is not None:
            raw_tol = body.get("tolerance")
            if _is_number(raw_tol) and raw_tol >= 0:
                tol = float(raw_tol)
            else:
                reporter.warn(f"{where}: scenario case '{cname}' tolerance {raw_tol!r} is invalid; ignored")
        case_tpl = body.get("fail-template")
        if _is_blank(case_tpl):
            case_tpl = rule.fail_template
        cases.append((cname, overrides, body.get("output"), tol, case_tpl))
    return cases


def _evaluate_scenario_case(row, col, sub_sheet, overrides, output, tol, where, reporter):
    """Return (status, actual)."""
    sub_formula = sub_sheet.formula(row, col) if sub_sheet is not None else None
    if sub_formula is None:
        return INCORRECT, (sub_sheet.value(row, col) if sub_sheet is not None else None)
    overlay = _OverlaySheet(sub_sheet, overrides)
    try:
        actual = _eval_formula(overlay, row, col, sub_formula, where, reporter)
    except _EvalFailed as exc:
        return exc.status, None
    return (CORRECT if _computed_equal(output, actual, tol) else INCORRECT), actual


@dataclass
class CheckLine:
    name: str
    passed: bool


def _check_result(base_pass: bool, earned, extras: dict, where: str, reporter: Reporter,
                  force_fail: bool = False) -> bool:
    if force_fail:
        return False
    outcome = extras.get("expected-outcome")
    want_pass = True
    if not _is_blank(outcome):
        text = str(outcome).strip().lower()
        if text == "fail":
            want_pass = False
        elif text != "pass":
            reporter.warn(f"{where}: unrecognized expected-outcome {outcome!r}; defaulting to 'pass'")
    result = base_pass if want_pass else not base_pass
    raw_pts = extras.get("expected-points")
    if not _is_blank(raw_pts):
        num = _to_number(raw_pts) if not isinstance(raw_pts, bool) else None
        if num is None:
            reporter.warn(f"{where}: expected-points {raw_pts!r} is not numeric; ignored")
        elif float(earned) != num:
            result = False
    return result


def grade_sheet(cfg, key: Workbook, sub: Workbook, reporter: Reporter):
    """Grade one sheet. Returns (earned, maximum, passed_checks, total_checks)."""
    if isinstance(cfg, str):
        cfg = SheetConfig(cfg)
    check_mode = reporter.opts.check_mode
    name = cfg.name
    checklist_name = f"{name}{CHECKLIST_SUFFIX}"
    checklist = key.sheet(checklist_name)
    if checklist is None:
        reporter.warn(f"missing checklist sheet '{checklist_name}'; skipping sheet '{name}'")
        if check_mode:
            reporter.report(f"{name}: 0 / 0 passed")
            reporter.report("")
        reporter.html_sheets.append({
            "name": name, "rows": [], "threshold": None,
            "subtotal": f"{name}: 0 / 0 passed" if check_mode else f"Sheet '{name}': 0 / 0",
        })
        return 0, 0, 0, 0
    key_sheet = key.sheet(name)
    sub_sheet = sub.sheet(name)
    if key_sheet is None:
        reporter.warn(f"answer key has no sheet '{name}'")
    if sub_sheet is None:
        reporter.warn(f"submission has no sheet '{name}'")

    earned = 0
    maximum = 0
    rule_lines: list[str] = []
    check_lines: list[CheckLine] = []
    deferred = cfg.min_score is not None
    header_emitted = False
    html_rows: list[dict] = []
    ctx: dict = {}
    quiet = Reporter(Options(quiet_warnings=True))

    def html_rule_row(outcome, got, possible):
        html_rows.append({"rule_id": ctx["cell_id"], "cell": ctx["cell_id"], "concealed": ctx["concealed"],
                          "outcome": outcome, "earned": render_number(got),
                          "possible": render_number(possible), "feedback": []})

    def emit_rule_line(line: str) -> None:
        nonlocal header_emitted
        if check_mode:
            return
        if line.startswith("    Feedback: ") and html_rows:
            html_rows[-1]["feedback"].append(line[len("    Feedback: "):])
        if deferred:
            rule_lines.append(line)
            return
        if not header_emitted:
            reporter.report(f"Sheet '{name}':")
            header_emitted = True
        reporter.report(line)

    def emit_feedback(rule, row, col, where, cases=None):
        if rule.kind == "scenario" and check_mode:
            # Not evaluated (skipped, prerequisite unmet, invalid key): every
            # case fails, so render each case template to report bad placeholders.
            rendered = False
            for cname, _ov, output, _tol, case_tpl in cases or ():
                if not _is_blank(case_tpl):
                    render_template(case_tpl, output, None, sub, name, f"{where}.{cname}", reporter)
                    rendered = True
            if not rendered and not _is_blank(rule.fail_template):
                render_template(rule.fail_template, None, None, sub, name, where, reporter)
            return
        if _is_blank(rule.fail_template):
            return
        expected = key_sheet.value(row, col) if key_sheet is not None else None
        actual = sub_sheet.value(row, col) if sub_sheet is not None else None
        # Rendered in check mode too, so placeholder warnings are still reported.
        text = render_template(rule.fail_template, expected, actual, sub, name, where, reporter)
        emit_rule_line(f"    Feedback: {text}")

    def add_check(check_name, base_pass, got, extras, where, force_fail=False, expected=None,
                  actual=None, use_ctx=True, template=None):
        if check_mode:
            result = _check_result(base_pass, got, extras, where, reporter, force_fail)
            check_lines.append(CheckLine(check_name, result))
            message = ""
            raw_msg = extras.get("fail-message")
            if use_ctx:
                expected, actual = ctx["expected"], ctx["actual"]
            if not result and not _is_blank(raw_msg):
                text = raw_msg if isinstance(raw_msg, str) else render_value(raw_msg)
                message = render_template(text, expected, actual, sub, name, where, reporter)
            elif not result:
                # No fail-message column: fall back to the rule's fail-template
                # (warnings for it are reported where the template is rendered).
                tpl = template if template is not None else ctx["rule"].fail_template
                if not _is_blank(tpl):
                    message = render_template(tpl, expected, actual, sub, name, where, quiet)
            html_rows.append({"rule_id": ctx["cell_id"], "cell": ctx["cell_id"],
                              "concealed": ctx["concealed"], "name": check_name,
                              "passed": result, "message": message})
            return result
        return None

    passed: dict[tuple[int, int], bool] = {}
    halted = False
    entries = read_checklist_full(checklist)
    sheet_cells: set = set()
    for raw_coord, _, _ in entries:
        try:
            sheet_cells.add(parse_coordinate(raw_coord if isinstance(raw_coord, str) else str(raw_coord)))
        except InvalidCoordinate:
            pass
    for raw_coord, raw_flags, extras in entries:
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
        ctx["cell_id"] = cell_id
        ctx["rule"] = rule
        ctx["concealed"] = flags.concealed
        ctx["expected"] = key_sheet.value(row, col) if key_sheet is not None else None
        ctx["actual"] = sub_sheet.value(row, col) if sub_sheet is not None else None
        raw_name = extras.get("check-name")
        check_name = (str(raw_name).strip() if not isinstance(raw_name, float) or not raw_name.is_integer()
                      else str(int(raw_name))) if not _is_blank(raw_name) else f"{name}.{cell_id}"

        # Scenario rules expand into one check per valid case.
        cases = None
        scenario_error = False
        case_feedback: list = []
        if rule.kind == "scenario":
            key_formula = key_sheet.formula(row, col) if key_sheet is not None else None
            if key_formula is None:
                reporter.warn(f"{where}: answer key cell has no formula for 'scenario' rule; rule scores 0")
                scenario_error = True
                cases = _scenario_cases(rule, where, reporter) or None
            else:
                cases = _scenario_cases(rule, where, reporter)
                if cases is None:
                    scenario_error = True
                elif not cases:
                    reporter.warn(f"{where}: all scenario cases were skipped; rule scores 0")
                    scenario_error = True

        def fail_all_checks(force_fail):
            if cases:
                for cname, _ov, output, _tol, case_tpl in cases:
                    add_check(f"{check_name}.{cname}", False, 0, extras, where, force_fail,
                              expected=output, actual=None, use_ctx=False, template=case_tpl)
            else:
                add_check(check_name, False, 0, extras, where, force_fail)

        possible = abs(rule.points) if rule.mode == "penalty" else rule.points
        if halted:
            # The rule is not evaluated, but its prerequisites are still
            # validated so that bad dependencies are reported.
            _check_dependencies(rule, name, where, reporter, sheet_cells)
            passed[(row, col)] = False
            maximum += possible
            reporter.log(name, cell_id, rule.kind, False, "SKIPPED")
            if not check_mode:
                html_rule_row("SKIPPED", 0, possible)
            emit_rule_line(f"  [SKIPPED] {cell_id} {shown}: 0 / {render_number(possible)}")
            emit_feedback(rule, row, col, where, cases)
            fail_all_checks(True)
            continue

        unmet = _unmet_dependency(rule, name, passed, where, reporter, sheet_cells)
        if unmet is not None:
            passed[(row, col)] = False
            maximum += possible
            reporter.log(name, cell_id, rule.kind, False, "PREREQ")
            if not check_mode:
                html_rule_row("PREREQ", 0, possible)
            emit_rule_line(
                f"  [PREREQ] {cell_id} {shown}: 0 / {render_number(possible)} (requires {unmet})"
            )
            emit_feedback(rule, row, col, where, cases)
            fail_all_checks(False)
            if flags.fatal:
                # A gated rule did not reach a CORRECT outcome: the fatal halt fires.
                halted = True
            continue

        def points_for(status):
            if status == ERROR:
                return 0
            if rule.mode == "penalty":
                return 0 if status == CORRECT else -abs(rule.points)
            return rule.points if status == CORRECT else 0

        if rule.kind == "scenario":
            if scenario_error:
                status = ERROR
                fail_all_checks(False)
                if check_mode:
                    emit_feedback(rule, row, col, where, cases)
            else:
                statuses = []
                for cname, overrides, output, tol, case_tpl in cases:
                    st, case_actual = _evaluate_scenario_case(row, col, sub_sheet, overrides, output,
                                                              tol, f"{where}.{cname}", reporter)
                    statuses.append(st)
                    result = add_check(f"{check_name}.{cname}", st == CORRECT, points_for(st),
                                       extras, where, expected=output, actual=case_actual,
                                       use_ctx=False, template=case_tpl)
                    failed = (result is False) if check_mode else st != CORRECT
                    own_tpl = case_tpl is not rule.fail_template
                    if failed and not _is_blank(case_tpl) and (check_mode or own_tpl):
                        text = render_template(case_tpl, output, case_actual, sub, name,
                                               f"{where}.{cname}", reporter)
                        case_feedback.append(text)
                if any(st == ERROR for st in statuses):
                    status = ERROR
                elif all(st == CORRECT for st in statuses):
                    status = CORRECT
                else:
                    status = INCORRECT
        else:
            status = evaluate(rule, row, col, key_sheet, sub_sheet, where, reporter)
        correct = status == CORRECT
        passed[(row, col)] = correct
        reporter.log(name, cell_id, rule.kind, correct)
        if status == ERROR:
            if rule.mode != "penalty":
                maximum += rule.points
        elif rule.mode != "penalty":
            maximum += rule.points
        got = points_for(status)
        earned += got
        check_result = None
        if rule.kind != "scenario":
            check_result = add_check(check_name, correct, got, extras, where)
        outcome = "CORRECT" if correct else "INCORRECT"
        if not check_mode:
            html_rule_row(outcome, got, rule.points)
        emit_rule_line(f"  [{outcome}] {cell_id} {shown}: {render_number(got)} / {render_number(rule.points)}")
        if rule.kind == "scenario" and not check_mode and not scenario_error and case_feedback:
            # Case-level fail-templates give one feedback line per failing case.
            for text in case_feedback:
                emit_rule_line(f"    Feedback: {text}")
        elif rule.kind == "scenario" and check_mode:
            pass  # rendered above, per failing case
        elif not correct or check_result is False:
            if correct:
                # A correct rule whose check fails: render for warnings only.
                expected = key_sheet.value(row, col) if key_sheet is not None else None
                actual = sub_sheet.value(row, col) if sub_sheet is not None else None
                if not _is_blank(rule.fail_template):
                    render_template(rule.fail_template, expected, actual, sub, name, where, reporter)
            else:
                emit_feedback(rule, row, col, where)
        if flags.fatal and not correct:
            halted = True

    threshold_failed = deferred and earned < cfg.min_score
    if threshold_failed:
        earned = 0
    n_passed = 0 if threshold_failed else sum(1 for c in check_lines if c.passed)
    n_total = len(check_lines)
    reporter.html_sheets.append({
        "name": name, "rows": [] if threshold_failed else html_rows,
        "threshold": cfg.message if threshold_failed else None,
        "subtotal": (f"{name}: {n_passed} / {n_total} passed" if check_mode
                     else f"Sheet '{name}': {render_number(earned)} / {render_number(maximum)}"),
    })

    if check_mode:
        for c in check_lines:
            reporter.report(f"{'PASS' if c.passed else 'FAIL'}: {c.name}")
        if threshold_failed:
            reporter.report(cfg.message)
        reporter.report(f"{name}: {n_passed} / {n_total} passed")
        return earned, maximum, n_passed, n_total

    if deferred:
        reporter.report(f"Sheet '{name}':")
        if threshold_failed:
            reporter.report(f"  {cfg.message}")
        else:
            for line in rule_lines:
                reporter.report(line)
    elif not header_emitted:
        reporter.report(f"Sheet '{name}':")
    reporter.report(f"Sheet '{name}': {render_number(earned)} / {render_number(maximum)}")
    reporter.report("")
    return earned, maximum, n_passed, n_total


def grade(key_path: str, sub_path: str, opts: Options, reporter: Reporter | None = None):
    """Returns (earned, maximum) normally, or (passed_checks, total_checks) in check mode."""
    reporter = reporter or Reporter(opts)
    key = _open_workbook(key_path, "answer key")
    sub = _open_workbook(sub_path, "submission")
    earned = maximum = n_passed = n_total = 0
    for cfg in read_manifest_config(key, reporter):
        e, m, p, t = grade_sheet(cfg, key, sub, reporter)
        earned += e
        maximum += m
        n_passed += p
        n_total += t
    if opts.check_mode:
        reporter.report(f"Total: {n_passed} / {n_total} passed")
        reporter.html_total = f"Total: {n_passed} / {n_total} passed"
        return n_passed, n_total
    reporter.report(f"Total: {render_number(earned)} / {render_number(maximum)}")
    reporter.html_total = f"Total: {render_number(earned)} / {render_number(maximum)}"
    return earned, maximum
