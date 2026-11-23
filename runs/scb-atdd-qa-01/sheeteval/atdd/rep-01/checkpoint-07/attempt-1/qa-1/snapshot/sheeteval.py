"""sheeteval: grade a submission workbook against an annotated answer key."""
import argparse
import html
import os
import re
import sys
import traceback

import formula_engine

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
FLAGS_HEADER = "flags"
MIN_SCORE_HEADER = "min-score"
THRESHOLD_MSG_HEADER = "threshold-message"
DEFAULT_THRESHOLD_MSG = "Minimum score not met."
RECOGNIZED_FLAGS = ("F", "C", "M")
KNOWN_KINDS = ("literal", "expression", "computed", "reference", "reference_expr", "result", "boolean",
               "scenario")
CHECK_NAME_HEADER = "check-name"
EXPECTED_OUTCOME_HEADER = "expected-outcome"
FAIL_MESSAGE_HEADER = "fail-message"
EXPECTED_POINTS_HEADER = "expected-points"

_COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")


class FatalError(Exception):
    """An expected fatal condition reported as a friendly error."""


def format_number(value):
    value = round(float(value), 2)
    if value == int(value):
        return str(int(value))
    return ("%.2f" % value).rstrip("0").rstrip(".")


def parse_coordinate(raw):
    text = str(raw).strip() if raw is not None else ""
    m = _COORD_RE.match(text)
    if not m:
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    col = m.group(1).upper()
    row = int(m.group(2))
    col_num = 0
    for ch in col:
        col_num = col_num * 26 + (ord(ch) - 64)
    if row < 1 or row > 1048576 or col_num > 16384:
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    return "%s%d" % (col, row)


def find_column(ws, names):
    """Return the 1-based column of the leftmost row-1 header in `names`."""
    for cell in next(ws.iter_rows(min_row=1, max_row=1), ()):
        if isinstance(cell.value, str) and cell.value.strip() in names:
            return cell.column
    return None


def column_values(ws, col):
    for row in ws.iter_rows(min_row=2, min_col=col, max_col=col):
        yield row[0].value


class Reporter:
    def __init__(self, quiet_warnings, log, detailed=False):
        self.quiet_warnings = quiet_warnings
        self.log_enabled = log
        self.detailed = detailed
        self.report_lines = []
        self.html_sections = []

    def emit(self, line):
        """Record a report line and stream it to stdout when --detailed."""
        self.report_lines.append(line)
        if self.detailed:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def warn(self, msg):
        if not self.quiet_warnings:
            print("Warning: %s" % msg, file=sys.stderr)

    def log(self, sheet, cell, kind, correct):
        if self.log_enabled:
            if isinstance(correct, str):
                status = correct
            else:
                status = "CORRECT" if correct else "INCORRECT"
            print("LOG %s.%s: %s %s" % (sheet, cell, kind, status), file=sys.stderr)


class Rule:
    def __init__(self, kind, points, tolerance=None, mode="award", alternates=(), depends=(),
                 target=None, scenarios=None, fail_template=None):
        self.scenarios = scenarios
        self.fail_template = fail_template
        self.depends = list(depends)
        self.target = target
        self.kind = kind
        self.points = points
        self.tolerance = tolerance
        self.mode = mode
        self.alternates = list(alternates)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_rule(comment, reporter=None, where=""):
    """Return a Rule or None if the annotation is unusable."""
    import yaml

    def warn(msg):
        if reporter is not None:
            reporter.warn("%s: %s" % (where, msg) if where else msg)

    if comment is None or not comment.text or not comment.text.strip():
        return None
    try:
        data = yaml.safe_load(comment.text)
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    rule = data.get("rule")
    if not isinstance(rule, dict) or "kind" not in rule or "points" not in rule:
        return None
    points = rule["points"]
    if not _is_number(points):
        return None

    tolerance = None
    if "tolerance" in rule and rule["tolerance"] is not None:
        tol = rule["tolerance"]
        if not _is_number(tol):
            warn("invalid tolerance %r; ignoring" % (tol,))
        elif tol < 0:
            warn("negative tolerance %r; ignoring" % (tol,))
        else:
            tolerance = tol

    mode = "award"
    if "mode" in rule and rule["mode"] is not None:
        raw_mode = rule["mode"]
        norm = raw_mode.strip().lower() if isinstance(raw_mode, str) else None
        if norm in ("award", "penalty"):
            mode = norm
        else:
            warn("unrecognized rule mode %r; defaulting to 'award'" % (raw_mode,))

    alternates = []
    raw_alts = data.get("alternates")
    if raw_alts is not None:
        if isinstance(raw_alts, (list, tuple)):
            alternates = list(raw_alts)
        else:
            alternates = [raw_alts]

    depends = []
    raw_deps = rule.get("depends")
    if raw_deps is not None:
        if isinstance(raw_deps, (list, tuple)):
            depends = [d for d in raw_deps if d is not None]
        else:
            depends = [raw_deps]

    target = rule.get("target")
    if target is not None and not str(target).strip():
        target = None

    fail_template = data.get("fail-template")
    if fail_template is not None and not isinstance(fail_template, str):
        fail_template = str(fail_template)

    return Rule(rule["kind"], points, tolerance, mode, alternates, depends, target,
                data.get("scenarios"), fail_template)


def values_equal(expected, actual, tolerance=None):
    def category(v):
        if v is None:
            return "none"
        if isinstance(v, bool):
            return "bool"
        if isinstance(v, (int, float)):
            return "number"
        return type(v).__name__

    if category(expected) != category(actual):
        return False
    if tolerance is not None and category(expected) == "number":
        return abs(float(expected) - float(actual)) <= tolerance
    return expected == actual


class SheetContext:
    """Everything an evaluator needs about one graded sheet."""

    def __init__(self, sheet, key_ws, sub_ws, key_fws, sub_fws, reporter):
        self.sheet = sheet
        self.key_ws = key_ws          # answer key, cached values
        self.sub_ws = sub_ws          # submission, cached values (may be None)
        self.key_fws = key_fws        # answer key, formulas
        self.sub_fws = sub_fws        # submission, formulas (may be None)
        self.reporter = reporter
        self._evaluator = None
        self._placeholder_warned = set()

    def placeholder_warn(self, coord, token, msg):
        key = (coord, token)
        if key in self._placeholder_warned:
            return
        self._placeholder_warned.add(key)
        self.warn(coord, msg)

    def warn(self, coord, msg):
        self.reporter.warn("%s.%s: %s" % (self.sheet, coord, msg))

    def alternate_coords(self, coord, rule):
        for alt in rule.alternates:
            try:
                yield parse_coordinate(alt)
            except ValueError:
                self.warn(coord, "alternate cell reference %r could not be found or resolved; skipping" % (alt,))

    def evaluator(self):
        if self._evaluator is None:
            self._evaluator = formula_engine.Evaluator(self._sub_cell)
        return self._evaluator

    def _sub_cell(self, coord):
        text = cell_formula(self.sub_fws, coord)
        if text is not None:
            return ("formula", text)
        value = self.sub_ws[coord].value if self.sub_ws is not None else None
        return ("value", value)


def cell_formula(ws, coord):
    """Return the formula text of a cell (starting with '='), or None."""
    if ws is None:
        return None
    value = ws[coord].value
    if isinstance(value, str) and value.startswith("=") and len(value) > 1:
        return value
    text = getattr(value, "text", None)  # ArrayFormula
    if isinstance(text, str) and text.strip():
        return text if text.startswith("=") else "=" + text
    return None


def evaluate_literal(ctx, coord, rule):
    actual = ctx.sub_ws[coord].value if ctx.sub_ws is not None else None
    if values_equal(ctx.key_ws[coord].value, actual, rule.tolerance):
        return True
    for alt_coord in ctx.alternate_coords(coord, rule):
        if values_equal(ctx.key_ws[alt_coord].value, actual, rule.tolerance):
            return True
    return False


def evaluate_expression(ctx, coord, rule):
    expected = cell_formula(ctx.key_fws, coord)
    if expected is None:
        ctx.warn(coord, "answer key cell has no formula for 'expression' rule; scoring 0")
        return None
    submitted = cell_formula(ctx.sub_fws, coord)
    if submitted is None:
        return False
    actual = formula_engine.normalize_formula(submitted)
    if formula_engine.normalize_formula(expected) == actual:
        return True
    for alt_coord in ctx.alternate_coords(coord, rule):
        alt = cell_formula(ctx.key_fws, alt_coord)
        if alt is None:
            ctx.warn(coord, "alternate cell %s has no formula; skipping" % alt_coord)
            continue
        if formula_engine.normalize_formula(alt) == actual:
            return True
    return False


def _computed_equal(expected, actual, tolerance):
    if _is_number(actual) and _is_number(expected):
        return values_equal(float(expected), float(actual), tolerance)
    if isinstance(actual, bool) and _is_number(expected):
        return values_equal(float(expected), float(actual), tolerance)
    return values_equal(expected, actual, tolerance)


def _safe_evaluate(ctx, coord, text, evaluator=None):
    """Evaluate `text` (located at `coord`) against submission values.

    Returns (True, value) on success, or (False, None) after warning.
    """
    try:
        ev = evaluator if evaluator is not None else ctx.evaluator()
        return True, ev.evaluate_cell_formula(coord, text)
    except formula_engine.UnsupportedFunction as exc:
        ctx.warn(coord, "unsupported function '%s' in formula at %s.%s; scoring 0"
                 % (exc.name, ctx.sheet, getattr(exc, "cell", coord)))
    except formula_engine.CircularReference as exc:
        ctx.warn(coord, "circular cell reference in formula (%s); scoring 0" % exc)
    except formula_engine.ParseError as exc:
        ctx.warn(coord, "malformed formula at %s.%s (%s); scoring 0"
                 % (ctx.sheet, getattr(exc, "cell", coord), exc))
    except formula_engine.FormulaError as exc:
        ctx.warn(coord, "formula evaluation failed at %s.%s (%s); scoring 0"
                 % (ctx.sheet, getattr(exc, "cell", coord), exc))
    except RecursionError:
        ctx.warn(coord, "formula too deeply nested to evaluate; scoring 0")
    return False, None


def evaluate_computed(ctx, coord, rule):
    submitted = cell_formula(ctx.sub_fws, coord)
    if submitted is None:
        return False
    ok, actual = _safe_evaluate(ctx, coord, submitted)
    if not ok:
        return None
    if _computed_equal(ctx.key_ws[coord].value, actual, rule.tolerance):
        return True
    for alt_coord in ctx.alternate_coords(coord, rule):
        if _computed_equal(ctx.key_ws[alt_coord].value, actual, rule.tolerance):
            return True
    return False


def _evaluate_reference(ctx, coord, rule, require_formula):
    primary = cell_formula(ctx.key_fws, coord)
    if primary is None:
        ctx.warn(coord, "answer key cell has no formula for '%s' rule; scoring 0" % rule.kind)
        return None
    submitted = cell_formula(ctx.sub_fws, coord)
    if submitted is None:
        if require_formula:
            return False
        actual = ctx.sub_ws[coord].value if ctx.sub_ws is not None else None
    else:
        ok, actual = _safe_evaluate(ctx, coord, submitted)
        if not ok:
            return None
    ok, expected = _safe_evaluate(ctx, coord, primary)
    if not ok:
        return None
    if _computed_equal(expected, actual, rule.tolerance):
        return True
    for alt_coord in ctx.alternate_coords(coord, rule):
        alt = cell_formula(ctx.key_fws, alt_coord)
        if alt is None:
            ctx.warn(coord, "alternate cell %s has no formula; skipping" % alt_coord)
            continue
        ok, expected = _safe_evaluate(ctx, coord, alt)
        if not ok:
            return None
        if _computed_equal(expected, actual, rule.tolerance):
            return True
    return False


def evaluate_reference(ctx, coord, rule):
    return _evaluate_reference(ctx, coord, rule, require_formula=False)


def evaluate_reference_expr(ctx, coord, rule):
    return _evaluate_reference(ctx, coord, rule, require_formula=True)


def is_truthy(value):
    if isinstance(value, bool):
        return value
    if _is_number(value):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes")
    return False


def evaluate_boolean(ctx, coord, rule):
    value = ctx.sub_ws[coord].value if ctx.sub_ws is not None else None
    return is_truthy(value)


def evaluate_result(ctx, coord, rule):
    try:
        target = parse_coordinate(rule.target)
    except ValueError:
        ctx.warn(coord, "target cell %r could not be found in the answer key; scoring 0" % (rule.target,))
        return None
    actual = ctx.sub_ws[coord].value if ctx.sub_ws is not None else None
    if _computed_equal(ctx.key_ws[target].value, actual, rule.tolerance):
        return True
    for alt_coord in ctx.alternate_coords(coord, rule):
        if _computed_equal(ctx.key_ws[alt_coord].value, actual, rule.tolerance):
            return True
    return False


def scenario_cases(ctx, coord, rule):
    """Return the list of valid (name, input_overrides, output, tolerance, template) cases."""
    raw = rule.scenarios
    cases = []
    if not isinstance(raw, dict):
        ctx.warn(coord, "'scenario' rule has no usable 'scenarios' mapping")
        return cases
    for name, body in raw.items():
        name = str(name)
        if not isinstance(body, dict) or "input" not in body or "output" not in body:
            ctx.warn(coord, "scenario case '%s' is missing input/output; skipping" % name)
            continue
        inputs = body.get("input")
        if inputs is None:
            inputs = {}
        if not isinstance(inputs, dict):
            ctx.warn(coord, "scenario case '%s' has a non-mapping 'input'; skipping" % name)
            continue
        overrides = {}
        bad = False
        for ref, value in inputs.items():
            try:
                overrides[parse_coordinate(ref)] = value
            except ValueError:
                ctx.warn(coord, "scenario case '%s' has invalid input cell %r; skipping" % (name, ref))
                bad = True
                break
        if bad:
            continue
        tolerance = rule.tolerance
        if "tolerance" in body and body["tolerance"] is not None:
            tol = body["tolerance"]
            if _is_number(tol) and tol >= 0:
                tolerance = tol
            else:
                ctx.warn(coord, "scenario case '%s' has invalid tolerance %r; ignoring" % (name, tol))
        template = body.get("fail-template")
        if template is not None and not isinstance(template, str):
            template = str(template)
        cases.append((name, overrides, body.get("output"), tolerance, template))
    return cases


def evaluate_scenario(ctx, coord, rule, cases):
    """Return (outcome, [(case_name, passed, actual)])."""
    if cell_formula(ctx.key_fws, coord) is None:
        ctx.warn(coord, "answer key cell has no formula for 'scenario' rule; scoring 0")
        return None, [(c[0], False, None) for c in cases]
    submitted = cell_formula(ctx.sub_fws, coord)
    results = []
    for name, overrides, output, tolerance, _tmpl in cases:
        if submitted is None:
            results.append((name, False, None))
            continue

        def get_cell(ref, _ov=overrides):
            if ref in _ov:
                return ("value", _ov[ref])
            return ctx._sub_cell(ref)

        ok, actual = _safe_evaluate(ctx, coord, submitted, formula_engine.Evaluator(get_cell))
        passed = ok and _computed_equal(output, actual, tolerance)
        results.append((name, passed, actual if ok else None))
    if not results:
        return None, results
    return all(p for _, p, _ in results), results


_PLACEHOLDER_RE = re.compile(r"\$(expected|actual|[A-Za-z]{1,3}[0-9]+)")


def render_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if _is_number(value):
        return format_number(value)
    return str(value)


def render_template(template, ctx, coord, expected, actual):
    def repl(m):
        token = m.group(1)
        if token == "expected":
            return render_value(expected)
        if token == "actual":
            return render_value(actual)
        try:
            ref = parse_coordinate(token)
        except ValueError:
            ctx.placeholder_warn(coord, token, "fail-template placeholder '$%s' not found in submission (not a valid cell); "
                            "substituting empty text" % token)
            return ""
        if ctx.sub_ws is None:
            ctx.placeholder_warn(coord, token, "fail-template placeholder '$%s' not found in submission (missing sheet '%s'); "
                            "substituting empty text" % (token, ctx.sheet))
            return ""
        value = ctx.sub_ws[ref].value
        if value is None:
            ctx.placeholder_warn(coord, token, "fail-template placeholder '$%s' not found in submission; substituting empty text" % token)
            return ""
        return render_value(value)
    return _PLACEHOLDER_RE.sub(repl, template)


def expected_actual(ctx, coord, rule):
    actual = ctx.sub_ws[coord].value if ctx.sub_ws is not None else None
    expected = ctx.key_ws[coord].value
    if rule.kind == "expression":
        expected = cell_formula(ctx.key_fws, coord)
        actual = cell_formula(ctx.sub_fws, coord)
    elif rule.kind == "result":
        try:
            expected = ctx.key_ws[parse_coordinate(rule.target)].value
        except ValueError:
            expected = None
    return expected, actual


def check_placeholders(ctx, coord, rule, cases):
    """Warn about $<CellRef> placeholders missing from the submission in any
    fail-template of the rule, independent of the rule outcome."""
    templates = []
    if rule.fail_template is not None:
        templates.append(rule.fail_template)
    for case in cases or ():
        if case[4] is not None:
            templates.append(case[4])
    for template in templates:
        render_template(template, ctx, coord, None, None)


def unevaluated_feedback(ctx, coord, rule, cases):
    """Feedback lines for a rule that failed without being evaluated (PREREQ/SKIPPED)."""
    lines = []
    if cases:
        for _name, _ov, output, _tol, tmpl in cases:
            template = tmpl if tmpl is not None else rule.fail_template
            if template is not None:
                lines.append("    Feedback: %s" % render_template(template, ctx, coord, output, None))
    elif rule.fail_template is not None:
        expected, actual = expected_actual(ctx, coord, rule)
        lines.append("    Feedback: %s" % render_template(rule.fail_template, ctx, coord, expected, actual))
    return lines


EVALUATORS = {
    "literal": evaluate_literal,
    "expression": evaluate_expression,
    "computed": evaluate_computed,
    "reference": evaluate_reference,
    "reference_expr": evaluate_reference_expr,
    "result": evaluate_result,
    "boolean": evaluate_boolean,
}


def load_workbook(path, data_only=True):
    import openpyxl

    try:
        return openpyxl.load_workbook(path, data_only=data_only)
    except Exception as exc:
        raise FatalError("could not read workbook %s: %s" % (path, exc))


def grade(key_path, sub_path, reporter, check_mode=False):
    for label, path in (("Answer key", key_path), ("Submission", sub_path)):
        if not os.path.isfile(path):
            raise FatalError("%s file not found: %s" % (label, path))

    key_wb = load_workbook(key_path)
    sub_wb = load_workbook(sub_path)
    key_fwb = load_workbook(key_path, data_only=False)
    sub_fwb = load_workbook(sub_path, data_only=False)

    if MANIFEST_SHEET not in key_wb.sheetnames:
        raise FatalError("answer key has no '%s' worksheet" % MANIFEST_SHEET)

    manifest = key_wb[MANIFEST_SHEET]
    name_col = find_column(manifest, MANIFEST_HEADERS)
    min_col = find_column(manifest, (MIN_SCORE_HEADER,))
    msg_col = find_column(manifest, (THRESHOLD_MSG_HEADER,))
    entries = []
    if name_col is None:
        reporter.warn("%s has no sheet-name column (%s)" % (MANIFEST_SHEET, ", ".join(MANIFEST_HEADERS)))
    else:
        for row in manifest.iter_rows(min_row=2):
            def cell(col):
                return row[col - 1].value if col and len(row) >= col else None
            v = cell(name_col)
            if v is None or not str(v).strip():
                continue
            entries.append((str(v).strip(), cell(min_col), cell(msg_col)))

    earned = 0
    maximum = 0
    passed = 0
    total = 0
    for sheet, raw_min, raw_msg in entries:
        threshold = parse_threshold(raw_min, sheet, reporter)
        message = DEFAULT_THRESHOLD_MSG
        if raw_msg is not None and str(raw_msg).strip():
            message = str(raw_msg).strip()
        e, m, p, t = grade_sheet(key_wb, sub_wb, key_fwb, sub_fwb, sheet, reporter, threshold, message,
                                 check_mode)
        earned += e
        maximum += m
        passed += p
        total += t
    if check_mode:
        return passed, total
    reporter.emit("Total: %s / %s" % (format_number(earned), format_number(maximum)))
    return earned, maximum


def parse_threshold(raw, sheet, reporter):
    if raw is None or isinstance(raw, bool):
        if isinstance(raw, bool):
            reporter.warn("non-numeric min-score %r for sheet '%s'; ignoring threshold" % (raw, sheet))
        return None
    if _is_number(raw):
        return float(raw)
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        value = None
    if value is None or value != value or value in (float("inf"), float("-inf")):
        reporter.warn("non-numeric min-score %r for sheet '%s'; ignoring threshold" % (raw, sheet))
        return None
    return value


def parse_flags(raw, sheet, coord, reporter):
    """Return a set of recognized flag letters ('F', 'C', 'M')."""
    if raw is None:
        return set()
    text = str(raw).strip()
    if not text:
        return set()
    if text.lower() == "manual":
        return {"M"}
    flags = set()
    unknown = []
    for ch in text:
        up = ch.upper()
        if up in RECOGNIZED_FLAGS:
            flags.add(up)
        elif not ch.isspace():
            unknown.append(ch)
    if unknown:
        reporter.warn("%s.%s: unrecognized flag character(s) %r in %r; ignoring them"
                      % (sheet, coord, "".join(unknown), text))
    return flags


def resolve_dependency(raw, sheet, coord, reporter):
    """Return (coordinate or None, display text)."""
    text = str(raw).strip()
    target = text
    if "!" in text:
        sheet_part, _, target = text.rpartition("!")
        sheet_part = sheet_part.strip()
        if len(sheet_part) >= 2 and sheet_part[0] == sheet_part[-1] == "'":
            sheet_part = sheet_part[1:-1].replace("''", "'")
        if sheet_part != sheet:
            reporter.warn("%s.%s: dependency %r is not on current sheet '%s'; treating as unmet"
                          % (sheet, coord, text, sheet))
            return None, text
    try:
        return parse_coordinate(target), parse_coordinate(target)
    except ValueError:
        reporter.warn("%s.%s: dependency %r is not a valid cell reference (not on current sheet '%s'); treating as unmet"
                      % (sheet, coord, text, sheet))
        return None, text


def parse_expected_outcome(raw, where, reporter):
    if raw is None or not str(raw).strip():
        return "pass"
    text = str(raw).strip().lower()
    if text in ("pass", "fail"):
        return text
    reporter.warn("%s: unrecognized expected-outcome %r; defaulting to 'pass'" % (where, raw))
    return "pass"


def parse_expected_points(raw, where, reporter):
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if _is_number(raw):
        return float(raw)
    value = None
    if not isinstance(raw, bool):
        try:
            value = float(str(raw).strip())
        except ValueError:
            value = None
    if value is None or value != value or value in (float("inf"), float("-inf")):
        reporter.warn("%s: non-numeric expected-points %r; ignoring" % (where, raw))
        return None
    return value


class RuleRecord:
    def __init__(self, coord, rule, check_name, outcome_opt, expected_points):
        self.coord = coord
        self.rule = rule
        self.check_name = check_name
        self.outcome_opt = outcome_opt
        self.expected_points = expected_points
        self.status = None
        self.got = 0
        self.lines = []
        self.cases = None  # scenario: list of (name, passed, case_points)
        self.possible = None
        self.concealed = False
        self.fail_message = None
        self.case_io = {}
        self.case_templates = {}  # scenario: name -> (expected, actual)

    def checks(self):
        """Return [(name, passed)] for check mode."""
        def judge(base, points):
            if self.status == "SKIPPED":
                return False
            result = base if self.outcome_opt == "pass" else not base
            if self.expected_points is not None and float(points) != self.expected_points:
                result = False
            return result

        if self.cases is not None:
            return [("%s.%s" % (self.check_name, name), judge(passed, pts))
                    for name, passed, pts in self.cases]
        return [(self.check_name, judge(self.status == "CORRECT", self.got))]


def grade_sheet(key_wb, sub_wb, key_fwb, sub_fwb, sheet, reporter, threshold=None,
                threshold_message=DEFAULT_THRESHOLD_MSG, check_mode=False):
    """Return (earned, maximum, passed_checks, total_checks)."""
    checklist_name = "%s_Checklist" % sheet
    if checklist_name not in key_wb.sheetnames:
        reporter.warn("missing checklist sheet '%s'; skipping sheet '%s'" % (checklist_name, sheet))
        return 0, 0, 0, 0
    if sheet not in key_wb.sheetnames:
        reporter.warn("answer key has no sheet '%s'; skipping" % sheet)
        return 0, 0, 0, 0

    checklist = key_wb[checklist_name]
    key_ws = key_wb[sheet]
    sub_ws = sub_wb[sheet] if sheet in sub_wb.sheetnames else None
    if sub_ws is None:
        reporter.warn("submission has no sheet '%s'" % sheet)
    ctx = SheetContext(
        sheet, key_ws, sub_ws, key_fwb[sheet],
        sub_fwb[sheet] if sub_ws is not None else None, reporter,
    )

    id_col = find_column(checklist, CHECKLIST_HEADERS)
    if id_col is None:
        reporter.warn("%s has no cell-reference column (%s)" % (checklist_name, ", ".join(CHECKLIST_HEADERS)))
        return 0, 0, 0, 0
    flags_col = find_column(checklist, (FLAGS_HEADER,))
    name_col = find_column(checklist, (CHECK_NAME_HEADER,))
    outcome_col = find_column(checklist, (EXPECTED_OUTCOME_HEADER,))
    points_col = find_column(checklist, (EXPECTED_POINTS_HEADER,))
    fail_col = find_column(checklist, (FAIL_MESSAGE_HEADER,))

    records = []
    earned = 0
    maximum = 0
    halted = False
    correct_cells = set()  # cells whose rule was fully evaluated and CORRECT
    for row in checklist.iter_rows(min_row=2):
        def cell(col):
            return row[col - 1].value if col and len(row) >= col else None

        raw = cell(id_col)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        coord = parse_coordinate(raw)
        flags = parse_flags(cell(flags_col), sheet, coord, reporter)
        if "M" in flags:
            continue

        where = "%s.%s" % (sheet, coord)
        rule = parse_rule(key_ws[coord].comment, reporter, where)
        if rule is None:
            reporter.warn("%s: missing or invalid YAML rule annotation (yaml could not be parsed into a usable rule); skipping" % where)
            continue
        kind = rule.kind
        is_scenario = kind == "scenario"
        evaluator = EVALUATORS.get(kind) if isinstance(kind, str) else None
        if evaluator is None and not is_scenario:
            reporter.warn("%s: unknown rule kind %r; skipping" % (where, kind))
            continue
        if kind == "result" and rule.target is None:
            reporter.warn("%s: 'result' rule has no rule.target; skipping" % where)
            continue

        raw_name = cell(name_col)
        check_name = str(raw_name).strip() if raw_name is not None and str(raw_name).strip() else where
        outcome_opt = parse_expected_outcome(cell(outcome_col), where, reporter) if check_mode else "pass"
        exp_points = parse_expected_points(cell(points_col), where, reporter) if check_mode else None
        rec = RuleRecord(coord, rule, check_name, outcome_opt, exp_points)
        records.append(rec)
        rec.concealed = "C" in flags
        raw_fail = cell(fail_col)
        if check_mode and raw_fail is not None and str(raw_fail).strip():
            rec.fail_message = str(raw_fail).strip()
        cases = scenario_cases(ctx, coord, rule) if is_scenario else None
        if cases:
            rec.case_io = {c[0]: (c[2], None) for c in cases}
            rec.case_templates = {c[0]: c[4] for c in cases if c[4] is not None}
        n_cases = len(cases) if cases else 0
        check_placeholders(ctx, coord, rule, cases)

        shown = "[concealed]" if "C" in flags else coord

        if halted or (is_scenario and n_cases == 0):
            maximum += abs(rule.points)
            status = "SKIPPED" if halted else "INCORRECT"
            rec.status = status
            if is_scenario:
                rec.cases = [(c[0], False, 0) for c in cases]
            reporter.log(sheet, coord, kind, status)
            rec.lines.append("  [%s] %s %s: 0 / %s" % (status, coord, shown, format_number(abs(rule.points))))
            rec.lines.extend(unevaluated_feedback(ctx, coord, rule, cases))
            if not halted and "F" in flags:
                halted = True
            continue

        unmet = None
        for dep in rule.depends:
            dep_coord, display = resolve_dependency(dep, sheet, coord, reporter)
            if dep_coord is None or dep_coord not in correct_cells:
                if unmet is None:
                    unmet = display
        if unmet is not None:
            maximum += abs(rule.points)
            rec.status = "PREREQ"
            if is_scenario:
                rec.cases = [(c[0], False, 0) for c in cases]
            reporter.log(sheet, coord, kind, "PREREQ")
            rec.lines.append("  [PREREQ] %s %s: 0 / %s (requires %s)"
                             % (coord, shown, format_number(abs(rule.points)), unmet))
            rec.lines.extend(unevaluated_feedback(ctx, coord, rule, cases))
            if "F" in flags:
                # A gated fatal rule never reaches CORRECT, so it halts the sheet.
                halted = True
            continue

        case_results = None
        if is_scenario:
            outcome, case_results = evaluate_scenario(ctx, coord, rule, cases)
            for name, _p, act in case_results or ():
                if name in rec.case_io:
                    rec.case_io[name] = (rec.case_io[name][0], act)
        else:
            outcome = evaluator(ctx, coord, rule)
        correct = outcome is True
        if rule.mode == "penalty":
            # Evaluation failures (outcome None) score 0 regardless of mode.
            got = 0 if (correct or outcome is None) else -abs(rule.points)
            possible = abs(rule.points)
        else:
            if is_scenario and outcome is not None:
                passed_n = sum(1 for _, p, _ in case_results if p)
                got = rule.points * passed_n / n_cases
            else:
                got = rule.points if correct else 0
            possible = rule.points
            maximum += rule.points
        earned += got
        rec.got = got
        rec.possible = possible
        rec.status = "CORRECT" if correct else "INCORRECT"
        if is_scenario:
            share = rule.points / n_cases
            rec.cases = []
            for name, passed, _actual in case_results:
                if rule.mode == "penalty":
                    pts = 0 if (passed or outcome is None) else -abs(share)
                else:
                    pts = share if passed else 0
                rec.cases.append((name, passed, pts))
        if correct:
            correct_cells.add(coord)
        reporter.log(sheet, coord, kind, correct)
        rec.lines.append(
            "  [%s] %s %s: %s / %s"
            % (rec.status, coord, shown, format_number(got), format_number(possible))
        )
        if not correct:
            if is_scenario:
                tmpl_actual = {n: a for n, _, a in case_results}
                for name, _ov, output, _tol, tmpl in cases:
                    template = tmpl if tmpl is not None else rule.fail_template
                    passed = next(p for n, p, _ in case_results if n == name)
                    if template is not None and not passed:
                        rec.lines.append("    Feedback: %s" % render_template(
                            template, ctx, coord, output, tmpl_actual.get(name)))
            elif rule.fail_template is not None:
                expected, actual = expected_actual(ctx, coord, rule)
                rec.lines.append("    Feedback: %s" % render_template(
                    rule.fail_template, ctx, coord, expected, actual))
        if "F" in flags and not correct:
            halted = True

    failed_threshold = threshold is not None and earned < threshold
    if failed_threshold:
        earned = 0

    passed_checks = 0
    total_checks = 0
    html_rows = []
    if check_mode:
        for rec in records:
            checks = rec.checks()
            for idx, (name, passed) in enumerate(checks):
                total_checks += 1
                if passed:
                    passed_checks += 1
                reporter.emit("%s: %s" % ("PASS" if passed else "FAIL", name))
                message = ""
                template = rec.fail_message
                if rec.cases is not None:
                    case_name = rec.cases[idx][0]
                    if template is None:
                        template = rec.case_templates.get(case_name)
                if template is None:
                    template = rec.rule.fail_template
                if not passed and template is not None:
                    if rec.cases is not None:
                        expected, actual = rec.case_io.get(case_name, (None, None))
                    else:
                        expected, actual = expected_actual(ctx, rec.coord, rec.rule)
                    message = render_template(template, ctx, rec.coord, expected, actual)
                html_rows.append(("row", [rec.coord, rec, name, "PASS" if passed else "FAIL", message]))
        if failed_threshold:
            passed_checks = 0
            reporter.emit("  %s" % threshold_message)
        reporter.emit("%s: %d / %d passed" % (sheet, passed_checks, total_checks))
        subtotal = "%s: %d / %d passed" % (sheet, passed_checks, total_checks)
    else:
        for rec in records:
            if rec.status is None:
                continue
            possible = rec.possible if rec.possible is not None else abs(rec.rule.points)
            html_rows.append(("row", [rec.coord, rec, rec.status, format_number(rec.got),
                                      format_number(possible)]))
            for line in rec.lines:
                if line.startswith("    Feedback: "):
                    html_rows.append(("feedback", line[len("    Feedback: "):]))
        if failed_threshold:
            subtotal = "Sheet '%s': %s / %s" % (sheet, format_number(earned), format_number(maximum))
        else:
            subtotal = "%s: %s / %s" % (sheet, format_number(earned), format_number(maximum))
        reporter.emit("Sheet '%s':" % sheet)
        if failed_threshold:
            reporter.emit("  %s" % threshold_message)
        else:
            for rec in records:
                for line in rec.lines:
                    reporter.emit(line)
        reporter.emit("Sheet '%s': %s / %s" % (sheet, format_number(earned), format_number(maximum)))
        reporter.emit("")
    reporter.html_sections.append({
        "sheet": sheet,
        "check_mode": check_mode,
        "threshold": threshold_message if failed_threshold else None,
        "rows": html_rows,
        "subtotal": subtotal,
    })
    return earned, maximum, passed_checks, total_checks


def _esc(text):
    return html.escape(str(text), quote=False)


def _cell_html(rec):
    if rec.concealed:
        return ('[concealed]<span class="hint" style="display:none">%s</span>' % _esc(rec.coord))
    return _esc(rec.coord)


def render_html(sections, total, check_mode):
    if check_mode:
        headers = ("Rule ID", "Cell", "Check Name", "Result", "Fail Message")
    else:
        headers = ("Rule ID", "Cell", "Outcome", "Earned", "Possible")
    out = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        "<title>sheeteval report</title>",
        "</head>",
        "<body>",
        "<h1>sheeteval report</h1>",
    ]
    for sec in sections:
        out.append('<section class="sheet">')
        out.append("<h2>%s</h2>" % _esc(sec["sheet"]))
        if sec["threshold"] is not None:
            out.append('<p class="threshold">%s</p>' % _esc(sec["threshold"]))
        else:
            out.append("<table>")
            out.append("<tr>%s</tr>" % "".join("<th>%s</th>" % _esc(h) for h in headers))
            for kind, data in sec["rows"]:
                if kind == "feedback":
                    out.append('<tr class="feedback"><td colspan="5">%s</td></tr>' % _esc(data))
                    continue
                rid, rec, c3, c4, c5 = data
                cells = [_esc(rid), _cell_html(rec), _esc(c3), _esc(c4), _esc(c5)]
                out.append("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in cells))
            out.append("</table>")
        out.append('<p class="subtotal">%s</p>' % _esc(sec["subtotal"]))
        out.append("</section>")
    out.append('<p class="total">%s</p>' % _esc(total))
    out.append("</body>")
    out.append("</html>")
    return "\n".join(out) + "\n"


def build_parser():
    p = argparse.ArgumentParser(prog="sheeteval", description="Grade a spreadsheet submission.")
    p.add_argument("answer_key")
    p.add_argument("submission")
    p.add_argument("--score-file")
    p.add_argument("--report-file")
    p.add_argument("--html-file")
    p.add_argument("--detailed", action="store_true")
    p.add_argument("-d", "--debug", action="store_true")
    p.add_argument("-l", "--log", action="store_true")
    p.add_argument("--quiet-warnings", action="store_true")
    p.add_argument("-C", "--check-mode", action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    reporter = Reporter(args.quiet_warnings, args.log, args.detailed)
    try:
        earned, maximum = grade(args.answer_key, args.submission, reporter, args.check_mode)
        if args.check_mode:
            summary = "Total: %d / %d passed" % (earned, maximum)
            reporter.report_lines.append(summary)
            print(summary)
            sys.stdout.flush()
        if args.report_file:
            try:
                with open(args.report_file, "w", encoding="utf-8", newline="\n") as fh:
                    for line in reporter.report_lines:
                        fh.write(line + "\n")
            except OSError as exc:
                raise FatalError("could not write report file %s: %s" % (args.report_file, exc))
        if not args.check_mode:
            print("Assignment Score: %s / %s" % (format_number(earned), format_number(maximum)))
        if args.score_file:
            try:
                with open(args.score_file, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write((str(earned) if args.check_mode else format_number(earned)) + "\n")
            except OSError as exc:
                raise FatalError("could not write score file %s: %s" % (args.score_file, exc))
        if args.html_file:
            if args.check_mode:
                total = "Total: %d / %d passed" % (earned, maximum)
            else:
                total = "Total: %s / %s" % (format_number(earned), format_number(maximum))
            document = render_html(reporter.html_sections, total, args.check_mode)
            try:
                with open(args.html_file, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(document)
            except OSError as exc:
                raise FatalError("could not write HTML file %s: %s" % (args.html_file, exc))
    except FatalError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1
    except Exception as exc:  # unexpected runtime failure
        if args.debug:
            traceback.print_exc()
        else:
            print("Error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
