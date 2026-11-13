"""sheeteval: grade a submission workbook against an annotated answer key."""
import argparse
import os
import re
import sys
import traceback
import warnings
from decimal import ROUND_HALF_UP, Decimal
from html import escape

import formula_engine as fe

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
FLAGS_HEADER = "flags"
KNOWN_KINDS = ("literal", "expression", "computed", "reference", "reference_expr", "result",
               "boolean", "scenario")
KNOWN_MODES = ("award", "penalty")
COORD_RE = re.compile(r"([A-Za-z]{1,3})([1-9][0-9]*)")
MAX_COL = 16384
MAX_ROW = 1048576


class FatalError(Exception):
    """A user-facing fatal error."""


class Reporter:
    def __init__(self, log=False, quiet=False):
        self.log_enabled = log
        self.quiet = quiet

    def warn(self, msg):
        if not self.quiet:
            print("Warning: %s" % msg, file=sys.stderr)

    def log(self, msg):
        if self.log_enabled:
            print("LOG %s" % msg, file=sys.stderr)


class Output:
    """Collects report lines; optionally streams them to stdout as they are produced."""

    def __init__(self, detailed=False):
        self.detailed = detailed
        self.lines = []

    def emit(self, line):
        self.lines.append(line)
        if self.detailed:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def text(self):
        return "".join(line + "\n" for line in self.lines)


def format_number(value):
    d = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if d == d.to_integral_value():
        text = str(int(d))
    else:
        text = format(d, "f").rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def parse_coord(raw):
    text = "" if raw is None else str(raw).strip()
    m = COORD_RE.fullmatch(text)
    if not m:
        raise ValueError("invalid cell coordinate: %r" % (raw,))
    letters, digits = m.group(1).upper(), m.group(2)
    col = 0
    for ch in letters:
        col = col * 26 + (ord(ch) - 64)
    row = int(digits)
    if col > MAX_COL or row > MAX_ROW:
        raise ValueError("invalid cell coordinate: %r" % (raw,))
    return letters + digits


def load_workbook(path, data_only):
    import openpyxl

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return openpyxl.load_workbook(path, data_only=data_only)


def header_columns(ws):
    """Map header text -> list of 1-based column indexes, from row 1."""
    result = {}
    for cell in next(ws.iter_rows(min_row=1, max_row=1), ()):
        if cell.value is None:
            continue
        result.setdefault(str(cell.value).strip(), []).append(cell.column)
    return result


def find_column(headers, names):
    cols = [c for n in names for c in headers.get(n, [])]
    return min(cols) if cols else None


def data_rows(ws):
    for row in ws.iter_rows(min_row=2):
        yield {c.column: c.value for c in row if hasattr(c, "column")}


def is_blank(value):
    return value is None or (isinstance(value, str) and value.strip() == "")


class Rule:
    def __init__(self, kind, points, tolerance=None, mode="award", alternates=None,
                 depends=None, target=None, scenarios=None, fail_template=None):
        self.target = target
        self.scenarios = scenarios
        self.fail_template = fail_template
        self.depends = depends or []
        self.kind = kind
        self.points = points
        self.tolerance = tolerance
        self.mode = mode
        self.alternates = alternates or []


def to_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def parse_rule(text, where, reporter):
    """Return a Rule or raise ValueError describing the problem."""
    import yaml

    if text is None or str(text).strip() == "":
        raise ValueError("missing annotation")
    try:
        data = yaml.safe_load(str(text))
    except yaml.YAMLError as exc:
        raise ValueError("annotation is not valid YAML (%s)" % str(exc).splitlines()[0])
    if not isinstance(data, dict) or not isinstance(data.get("rule"), dict):
        raise ValueError("annotation has no 'rule' block")
    block = data["rule"]
    if "kind" not in block or "points" not in block:
        raise ValueError("'rule' block must contain both 'kind' and 'points'")
    points = to_number(block["points"])
    if points is None:
        raise ValueError("'points' must be a number")
    kind = block["kind"]
    kind = "" if kind is None else str(kind)

    tolerance = None
    if block.get("tolerance") is not None:
        tol = to_number(block["tolerance"])
        if tol is None:
            reporter.warn("%s: 'tolerance' must be a number; tolerance ignored" % where)
        elif tol < 0:
            reporter.warn("%s: negative tolerance %s; tolerance ignored" % (where, block["tolerance"]))
        else:
            tolerance = tol

    mode = "award"
    if block.get("mode") is not None:
        raw_mode = str(block["mode"]).strip().lower()
        if raw_mode in KNOWN_MODES:
            mode = raw_mode
        else:
            reporter.warn("%s: unrecognized mode '%s'; defaulting to 'award'" % (where, block["mode"]))

    alternates = data.get("alternates")
    if alternates is None:
        alternates = []
    elif isinstance(alternates, (str, int, float)) and not isinstance(alternates, bool):
        alternates = [alternates]
    elif not isinstance(alternates, list):
        reporter.warn("%s: 'alternates' must be a list of cell coordinates; ignored" % where)
        alternates = []
    depends = block.get("depends")
    if depends is None:
        depends = []
    elif isinstance(depends, (str, int, float)) and not isinstance(depends, bool):
        depends = [depends]
    elif not isinstance(depends, list):
        reporter.warn("%s: 'depends' must be a list of cell coordinates; treated as unmet" % where)
        depends = [str(depends)]
    depends = ["" if d is None else str(d).strip() for d in depends]
    target = block.get("target")
    if target is not None:
        target = str(target).strip()
    fail_template = data.get("fail-template")
    if fail_template is not None and not isinstance(fail_template, str):
        fail_template = str(fail_template)
    return Rule(kind, points, tolerance, mode, alternates, depends, target,
                data.get("scenarios"), fail_template)


def value_category(value):
    if value is None:
        return "empty"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return type(value).__name__


def literal_match(expected, actual, tolerance=None):
    category = value_category(expected)
    if category != value_category(actual):
        return False
    if category == "number" and tolerance is not None:
        return abs(expected - actual) <= tolerance
    return expected == actual


def rule_matches(rule, where, key_ws, expected, actual, reporter):
    """Primary expected value first, then each alternate in order; first match wins."""
    if literal_match(expected, actual, rule.tolerance):
        return True
    for alt in rule.alternates:
        try:
            coord = parse_coord(alt)
        except ValueError:
            reporter.warn("%s: alternate cell reference '%s' could not be found or resolved; "
                          "alternate skipped" % (where, alt))
            continue
        if literal_match(key_ws[coord].value, actual, rule.tolerance):
            return True
    return False


class RuleFailure(Exception):
    """A formula-evaluation failure: warn and score the rule 0 regardless of mode."""


def cell_formula(cell):
    """Return the formula text ('=...') of a cell from a non-data-only workbook, or None."""
    if cell is None or getattr(cell, "data_type", None) != "f":
        return None
    value = cell.value
    if value is None:
        return None
    text = getattr(value, "text", value)  # ArrayFormula and similar objects
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not text:
        return None
    return text if text.startswith("=") else "=" + text


def alternate_coords(rule, where, reporter):
    for alt in rule.alternates:
        try:
            yield parse_coord(alt)
        except ValueError:
            reporter.warn("%s: alternate cell reference '%s' could not be found or resolved; "
                          "alternate skipped" % (where, alt))


def expression_matches(rule, where, coord, key_forms_ws, sub_forms_ws, reporter):
    expected = cell_formula(key_forms_ws[coord])
    if expected is None:
        raise RuleFailure("answer key cell has no formula for 'expression' rule")
    actual = cell_formula(sub_forms_ws[coord]) if sub_forms_ws is not None else None
    if actual is None:
        return False
    target = fe.normalize_formula(actual)
    if fe.normalize_formula(expected) == target:
        return True
    for alt in alternate_coords(rule, where, reporter):
        alt_formula = cell_formula(key_forms_ws[alt])
        if alt_formula is not None and fe.normalize_formula(alt_formula) == target:
            return True
    return False


def sheet_evaluator(ws):
    def get_cell(coord):
        cell = ws[coord]
        formula = cell_formula(cell)
        if formula is not None:
            return True, formula
        return False, cell.value
    return fe.Evaluator(get_cell)


def evaluate_cell(ws, coord, where, formula=None):
    """Evaluate the formula of `ws[coord]`; raise RuleFailure on engine failures."""
    if formula is None:
        formula = cell_formula(ws[coord])
    try:
        return sheet_evaluator(ws).cell_value(coord)
    except fe.UnsupportedFunction as exc:
        raise RuleFailure("unsupported function '%s' in formula %s" % (exc.name, formula))
    except fe.CircularReference as exc:
        raise RuleFailure("circular reference involving %s in formula %s"
                          % (where.rsplit(".", 1)[0] + "." + exc.coord, formula))
    except fe.FormulaSyntaxError as exc:
        raise RuleFailure("malformed formula %s (%s)" % (formula, exc))
    except RecursionError:
        raise RuleFailure("formula %s is nested too deeply to evaluate" % formula)


def computed_value_match(expected, actual, tolerance):
    if isinstance(expected, bool):
        expected = int(expected)
    if isinstance(actual, bool):
        actual = int(actual)
    if fe._is_number(expected) and fe._is_number(actual):
        tol = tolerance if tolerance is not None else 0
        return abs(expected - actual) <= tol
    if expected is None or actual is None:
        return False
    return expected == actual


def key_expected_value(key_vals_ws, key_forms_ws, coord):
    value = key_vals_ws[coord].value
    if value is None and cell_formula(key_forms_ws[coord]) is not None:
        # Formula without a cached value: evaluate it on the answer-key sheet.
        try:
            value = sheet_evaluator(key_forms_ws).cell_value(coord)
        except (fe.FormulaError, RecursionError):
            value = None
    return value


def computed_matches(rule, where, coord, key_vals_ws, key_forms_ws, sub_forms_ws, reporter):
    formula = cell_formula(sub_forms_ws[coord]) if sub_forms_ws is not None else None
    if formula is None:
        return False
    try:
        actual = evaluate_cell(sub_forms_ws, coord, where, formula)
    except fe.EvaluationError:
        return False  # the formula yields an error value: simply not the expected result
    if computed_value_match(key_expected_value(key_vals_ws, key_forms_ws, coord), actual,
                            rule.tolerance):
        return True
    for alt in alternate_coords(rule, where, reporter):
        if computed_value_match(key_expected_value(key_vals_ws, key_forms_ws, alt), actual,
                                rule.tolerance):
            return True
    return False


def submission_evaluator(sub_forms_ws):
    if sub_forms_ws is None:
        return fe.Evaluator(lambda coord: (False, None))
    return sheet_evaluator(sub_forms_ws)


def run_formula(evaluator, formula, coord, where):
    """Evaluate `formula` as if it sat at `coord`; engine failures raise RuleFailure.

    Returns (ok, value); ok is False when the formula yields an error value."""
    try:
        return True, evaluator.evaluate(formula, coord)
    except fe.UnsupportedFunction as exc:
        raise RuleFailure("unsupported function '%s' in formula %s" % (exc.name, formula))
    except fe.CircularReference as exc:
        raise RuleFailure("circular reference involving %s in formula %s"
                          % (where.rsplit(".", 1)[0] + "." + exc.coord, formula))
    except fe.FormulaSyntaxError as exc:
        raise RuleFailure("malformed formula %s (%s)" % (formula, exc))
    except fe.EvaluationError:
        return False, None
    except RecursionError:
        raise RuleFailure("formula %s is nested too deeply to evaluate" % formula)


def reference_matches(rule, where, coord, key_forms_ws, sub_vals_ws, sub_forms_ws, reporter,
                      require_formula):
    key_formula = cell_formula(key_forms_ws[coord])
    if key_formula is None:
        raise RuleFailure("answer key cell has no formula for '%s' rule" % rule.kind)
    sub_formula = cell_formula(sub_forms_ws[coord]) if sub_forms_ws is not None else None
    if require_formula and sub_formula is None:
        return False
    evaluator = submission_evaluator(sub_forms_ws)
    if sub_formula is not None:
        ok, actual = run_formula(evaluator, sub_formula, coord, where)
        if not ok:
            return False
    else:
        actual = sub_vals_ws[coord].value if sub_vals_ws is not None else None
    candidates = [key_formula]
    for alt in alternate_coords(rule, where, reporter):
        alt_formula = cell_formula(key_forms_ws[alt])
        if alt_formula is None:
            reporter.warn("%s: alternate cell %s has no formula; alternate skipped" % (where, alt))
            continue
        candidates.append(alt_formula)
    for formula in candidates:
        ok, expected = run_formula(evaluator, formula, coord, where)
        if ok and computed_value_match(expected, actual, rule.tolerance):
            return True
    return False


def submission_value(sub_vals_ws, sub_forms_ws, coord):
    """Displayed submission value; evaluated if a formula has no cached value."""
    value = sub_vals_ws[coord].value if sub_vals_ws is not None else None
    if value is None and sub_forms_ws is not None and cell_formula(sub_forms_ws[coord]):
        try:
            value = sheet_evaluator(sub_forms_ws).cell_value(coord)
        except (fe.FormulaError, RecursionError):
            value = None
    return value


def is_truthy(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes")
    return False


def result_matches(rule, where, key_vals_ws, key_forms_ws, actual, reporter):
    try:
        target = parse_coord(rule.target)
    except ValueError:
        raise RuleFailure("target cell reference '%s' could not be found or resolved"
                          % rule.target)
    if computed_value_match(key_expected_value(key_vals_ws, key_forms_ws, target), actual,
                            rule.tolerance):
        return True
    for alt in alternate_coords(rule, where, reporter):
        if computed_value_match(key_expected_value(key_vals_ws, key_forms_ws, alt), actual,
                                rule.tolerance):
            return True
    return False


def annotation_text(cell):
    comment = cell.comment
    if comment is None:
        return None
    return comment.text


def parse_flags(raw, where, reporter):
    """Return (manual, fatal, concealed) for a checklist flags value."""
    if raw is None:
        return False, False, False
    text = str(raw).strip()
    if text == "":
        return False, False, False
    if text.lower() == "manual":
        return True, False, False
    upper = text.upper()
    unknown = sorted({ch for ch in upper if ch not in "FCM"})
    if unknown:
        reporter.warn("%s: unrecognized flag character(s) '%s' in flags '%s'; ignored"
                      % (where, "".join(unknown), text))
    return "M" in upper, "F" in upper, "C" in upper


def parse_threshold(row, cols, name, reporter):
    """Return (min_score or None, message) for a manifest row."""
    min_col, msg_col = cols
    min_score = None
    if min_col is not None:
        raw = row.get(min_col)
        if not is_blank(raw):
            min_score = to_number(raw)
            if min_score is None:
                reporter.warn("sheet '%s': non-numeric min-score '%s'; threshold ignored"
                              % (name, raw))
    message = row.get(msg_col) if msg_col is not None else None
    message = "Minimum score not met." if is_blank(message) else str(message).strip()
    return min_score, message


class ScenarioCase:
    def __init__(self, name, inputs, output, tolerance):
        self.name = name
        self.inputs = inputs
        self.output = output
        self.tolerance = tolerance


def parse_scenarios(rule, where, reporter):
    """Return the list of valid ScenarioCase objects, in definition order."""
    raw = rule.scenarios
    if not isinstance(raw, dict):
        reporter.warn("%s: 'scenario' rule has no 'scenarios' mapping" % where)
        return []
    cases = []
    for case_name, spec in raw.items():
        case_name = "" if case_name is None else str(case_name)
        if not isinstance(spec, dict) or "input" not in spec or "output" not in spec:
            reporter.warn("%s: scenario case '%s' is missing 'input' or 'output'; case skipped"
                          % (where, case_name))
            continue
        inputs = spec["input"]
        if inputs is None:
            inputs = {}
        if not isinstance(inputs, dict):
            reporter.warn("%s: scenario case '%s' has a non-mapping 'input'; case skipped"
                          % (where, case_name))
            continue
        overrides = {}
        for ref, value in inputs.items():
            try:
                overrides[parse_coord(ref)] = value
            except ValueError:
                reporter.warn("%s: scenario case '%s': invalid input cell '%s'; ignored"
                              % (where, case_name, ref))
        tolerance = rule.tolerance
        if spec.get("tolerance") is not None:
            tol = to_number(spec["tolerance"])
            if tol is None or tol < 0:
                reporter.warn("%s: scenario case '%s': invalid tolerance '%s'; ignored"
                              % (where, case_name, spec["tolerance"]))
            else:
                tolerance = tol
        cases.append(ScenarioCase(case_name, overrides, spec["output"], tolerance))
    return cases


def scenario_results(rule, where, coord, cases, key_forms_ws, sub_forms_ws, reporter):
    """Return (results, failed): per-case booleans and whether the rule must score 0."""
    if cell_formula(key_forms_ws[coord]) is None:
        reporter.warn("%s: answer key cell has no formula for 'scenario' rule; rule scores 0"
                      % where)
        return [False] * len(cases), True
    formula = cell_formula(sub_forms_ws[coord]) if sub_forms_ws is not None else None
    if formula is None:
        return [False] * len(cases), False
    results = []
    failed = False
    for case in cases:
        overrides = case.inputs

        def get_cell(ref, overrides=overrides):
            if ref in overrides:
                return False, overrides[ref]
            cell = sub_forms_ws[ref]
            f = cell_formula(cell)
            if f is not None:
                return True, f
            return False, cell.value

        try:
            ok, actual = run_formula(fe.Evaluator(get_cell), formula, coord, where)
        except RuleFailure as exc:
            reporter.warn("%s: scenario case '%s': %s; case fails" % (where, case.name, exc))
            failed = True
            ok = False
        results.append(ok and computed_value_match(case.output, actual, case.tolerance))
    return results, failed


PLACEHOLDER_RE = re.compile(r"\$(expected|actual)(?![A-Za-z0-9_])|\$([A-Za-z]{1,3}[1-9][0-9]*)")


def render_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return format_number(value)
    return str(value)


def render_template(template, expected, actual, sub_ws, sheet_name, where, reporter):
    """Single-pass substitution of $expected, $actual and $<CellRef> placeholders."""
    def repl(m):
        if m.group(1) == "expected":
            return render_value(expected)
        if m.group(1) == "actual":
            return render_value(actual)
        ref = m.group(2)
        try:
            coord = parse_coord(ref)
        except ValueError:
            coord = None
        if coord is None or sub_ws is None or sub_ws[coord].value is None:
            reporter.warn("%s: fail-template placeholder '$%s' refers to a cell that does not "
                          "exist in the submission sheet '%s'; substituted with empty text"
                          % (where, ref, sheet_name))
            return ""
        return render_value(sub_ws[coord].value)
    return PLACEHOLDER_RE.sub(repl, template)


def parse_check_options(row, cols, where, reporter):
    """Return (check_name or None, expect_fail, expected_points or None)."""
    name_col, outcome_col, points_col = cols
    check_name = None
    if name_col is not None and not is_blank(row.get(name_col)):
        check_name = str(row.get(name_col)).strip()
    expect_fail = False
    if outcome_col is not None and not is_blank(row.get(outcome_col)):
        raw = str(row.get(outcome_col)).strip()
        if raw.lower() == "fail":
            expect_fail = True
        elif raw.lower() != "pass":
            reporter.warn("%s: unrecognized expected-outcome '%s'; defaulting to 'pass'"
                          % (where, raw))
    expected_points = None
    if points_col is not None and not is_blank(row.get(points_col)):
        raw = row.get(points_col)
        expected_points = to_number(raw)
        if expected_points is None:
            reporter.warn("%s: non-numeric expected-points '%s'; ignored" % (where, raw))
    return check_name, expect_fail, expected_points


def grade_sheet(name, key_vals, key_forms, sub_vals, sub_forms, reporter, out,
                min_score=None, threshold_message="Minimum score not met.", check_out=None,
                html=None):
    """Grade one sheet. Returns (earned, possible, passed_checks, total_checks).

    In check mode (`check_out` given) the regular report goes nowhere and check lines are
    emitted to `check_out` instead."""
    if check_out is not None:
        out = Output()  # discarded
    checklist_name = name + "_Checklist"
    if checklist_name not in key_forms.sheetnames:
        reporter.warn("missing checklist sheet '%s'; skipping sheet '%s'" % (checklist_name, name))
        return 0, 0, 0, 0
    if name not in key_forms.sheetnames:
        raise FatalError("answer key has no worksheet named '%s'" % name)
    checklist = key_vals[checklist_name]
    headers = header_columns(checklist)
    id_col = find_column(headers, CHECKLIST_HEADERS)
    flags_col = find_column(headers, (FLAGS_HEADER,))
    check_cols = (find_column(headers, ("check-name",)),
                  find_column(headers, ("expected-outcome",)),
                  find_column(headers, ("expected-points",)))
    fail_msg_col = find_column(headers, ("fail-message",))
    if id_col is None:
        reporter.warn("checklist sheet '%s' has no cell-reference column" % checklist_name)
        return 0, 0, 0, 0
    checks = []  # (check name, passed)
    html_rows = []  # rows for the HTML report
    ctx = {}  # current rule context for HTML rows

    def record(base_name, opts, outcome, got, case=None, forced_fail=False):
        _, expect_fail, expected_points = opts
        check_name = base_name if case is None else "%s.%s" % (base_name, case)
        passed = outcome == "CORRECT"
        if expect_fail:
            passed = not passed
        if expected_points is not None and got != expected_points:
            passed = False
        if forced_fail:
            passed = False
        checks.append((check_name, passed))
        fail_msg = ""
        if not passed and ctx.get("fail_message") is not None:
            expected, actual = feedback_values(ctx["rule"], ctx["coord"], key_ws_vals,
                                               key_ws_forms, sub_ws, sub_ws_forms)
            fail_msg = render_template(ctx["fail_message"], expected, actual, sub_ws, name,
                                       ctx["where"], reporter)
        html_rows.append(("check", ctx["rule_id"], ctx["coord"], ctx["concealed"], check_name,
                          passed, fail_msg))

    key_ws_vals = key_vals[name]
    key_ws_forms = key_forms[name]
    sub_ws = sub_vals[name] if name in sub_vals.sheetnames else None
    sub_ws_forms = sub_forms[name] if name in sub_forms.sheetnames else None

    out.emit("Sheet '%s':" % name)
    # With a threshold configured, per-rule lines wait until the threshold is decided.
    deferred = [] if min_score is not None else None

    def rule_line(line):
        if deferred is not None:
            deferred.append(line)
        else:
            out.emit(line)

    earned = 0
    possible = 0
    outcomes = {}  # coord -> outcome of the rules seen so far on this sheet
    halted = False
    for row in data_rows(checklist):
        raw = row.get(id_col)
        if is_blank(raw):
            continue
        coord = parse_coord(raw)
        where = "%s.%s" % (name, coord)
        manual, fatal, concealed = parse_flags(
            row.get(flags_col) if flags_col is not None else None, where, reporter)
        if manual:
            continue
        try:
            rule = parse_rule(annotation_text(key_ws_forms[coord]), where, reporter)
        except ValueError as exc:
            reporter.warn("%s: %s; rule skipped" % (where, exc))
            continue
        if rule.kind not in KNOWN_KINDS:
            reporter.warn("%s: unknown rule kind '%s'; rule skipped" % (where, rule.kind))
            continue
        if rule.kind == "result" and (rule.target is None or rule.target == ""):
            reporter.warn("%s: 'result' rule has no 'target' cell; rule skipped" % where)
            continue
        label = "[concealed]" if concealed else coord
        fail_message = None
        if check_out is not None and fail_msg_col is not None \
                and not is_blank(row.get(fail_msg_col)):
            fail_message = str(row.get(fail_msg_col))
        ctx.update(rule=rule, coord=coord, where=where, rule_id=str(raw).strip(),
                   concealed=concealed, fail_message=fail_message)
        opts = parse_check_options(row, check_cols, where, reporter) if check_out else \
            (None, False, None)
        base_name = opts[0] or where
        cases = parse_scenarios(rule, where, reporter) if rule.kind == "scenario" else None
        case_names = [None] if cases is None else [c.name for c in cases]

        if halted:
            shown = abs(rule.points)
            possible += shown
            outcomes[coord] = "SKIPPED"
            reporter.log("%s: %s SKIPPED" % (where, rule.kind))
            rule_line("  [SKIPPED] %s %s: 0 / %s" % (coord, label, format_number(shown)))
            html_rows.append(("rule", ctx["rule_id"], coord, concealed, "SKIPPED", 0, shown, None))
            for case in case_names:
                record(base_name, opts, "SKIPPED", 0, case, forced_fail=True)
            continue

        unmet = None
        for dep in rule.depends:
            try:
                dep_coord = parse_coord(dep)
            except ValueError:
                reporter.warn("%s: dependency '%s' is not a cell on sheet '%s'; treated as unmet"
                              % (where, dep, name))
                unmet = dep
                break
            if outcomes.get(dep_coord) != "CORRECT":
                unmet = dep_coord
                break
        if unmet is not None:
            shown = abs(rule.points)
            possible += shown
            outcomes[coord] = "PREREQ"
            reporter.log("%s: %s PREREQ (requires %s)" % (where, rule.kind, unmet))
            rule_line("  [PREREQ] %s %s: 0 / %s (requires %s)"
                      % (coord, label, format_number(shown), unmet))
            html_rows.append(("rule", ctx["rule_id"], coord, concealed, "PREREQ", 0, shown, None))
            for case in case_names:
                record(base_name, opts, "PREREQ", 0, case)
            continue

        failed = False
        case_results = None
        try:
            if rule.kind == "scenario":
                case_results, failed = scenario_results(rule, where, coord, cases, key_ws_forms,
                                                        sub_ws_forms, reporter)
                correct = bool(case_results) and all(case_results) and not failed
                if not cases:
                    reporter.warn("%s: 'scenario' rule has no valid cases; rule scores 0" % where)
            elif rule.kind == "expression":
                correct = expression_matches(rule, where, coord, key_ws_forms, sub_ws_forms,
                                             reporter)
            elif rule.kind == "computed":
                correct = computed_matches(rule, where, coord, key_ws_vals, key_ws_forms,
                                           sub_ws_forms, reporter)
            elif rule.kind in ("reference", "reference_expr"):
                correct = reference_matches(rule, where, coord, key_ws_forms, sub_ws,
                                            sub_ws_forms, reporter,
                                            rule.kind == "reference_expr")
            elif rule.kind == "boolean":
                correct = is_truthy(submission_value(sub_ws, sub_ws_forms, coord))
            elif rule.kind == "result":
                correct = result_matches(rule, where, key_ws_vals, key_ws_forms,
                                         submission_value(sub_ws, sub_ws_forms, coord),
                                         reporter)
            else:
                expected = key_ws_vals[coord].value
                actual = sub_ws[coord].value if sub_ws is not None else None
                correct = rule_matches(rule, where, key_ws_vals, expected, actual, reporter)
        except RuleFailure as exc:
            reporter.warn("%s: %s; rule scores 0" % (where, exc))
            failed = True
            correct = False
        if rule.mode == "penalty":
            shown = abs(rule.points)
            got = 0 if (correct or failed) else -shown
        else:
            shown = rule.points
            got = rule.points if correct else 0
            possible += rule.points
        earned += got
        outcome = "CORRECT" if correct else "INCORRECT"
        outcomes[coord] = outcome
        reporter.log("%s: %s %s" % (where, rule.kind, outcome))
        rule_line("  [%s] %s %s: %s / %s"
                  % (outcome, coord, label, format_number(got), format_number(shown)))
        if not correct and rule.fail_template is not None and check_out is None:
            expected, actual = feedback_values(rule, coord, key_ws_vals, key_ws_forms, sub_ws,
                                               sub_ws_forms)
            feedback = render_template(rule.fail_template, expected, actual, sub_ws, name,
                                       where, reporter)
            rule_line("    Feedback: %s" % feedback)
        else:
            feedback = None
        html_rows.append(("rule", ctx["rule_id"], coord, concealed, outcome, got, shown,
                          feedback))
        if case_results is not None:
            for case, ok in zip(cases, case_results):
                if rule.mode == "penalty":
                    case_got = 0 if (ok or failed) else -abs(rule.points)
                else:
                    case_got = rule.points if ok else 0
                record(base_name, opts, "CORRECT" if ok else "INCORRECT", case_got, case.name)
        else:
            record(base_name, opts, outcome, got)
        if fatal and not correct:
            halted = True

    threshold_failed = False
    if deferred is not None:
        if earned < min_score:
            earned = 0
            threshold_failed = True
            out.emit("  %s" % threshold_message)
        else:
            for line in deferred:
                out.emit(line)
    out.emit("Sheet '%s': %s / %s" % (name, format_number(earned), format_number(possible)))
    out.emit("")
    passed = sum(1 for _, ok in checks if ok)
    if check_out is not None:
        for check_name, ok in checks:
            check_out.emit("%s: %s" % ("PASS" if ok else "FAIL", check_name))
        if threshold_failed:
            passed = 0
            check_out.emit("  %s" % threshold_message)
        check_out.emit("%s: %d / %d passed" % (name, passed, len(checks)))
        check_out.emit("")
    if html is not None:
        kind = "check" if check_out is not None else "rule"
        if check_out is not None:
            subtotal = "%s: %d / %d passed" % (name, passed, len(checks))
        else:
            subtotal = "%s: %s / %s" % (name, format_number(earned), format_number(possible))
        html.append((kind, [r for r in html_rows if r[0] == kind],
                     threshold_message if threshold_failed else None, subtotal))
    return earned, possible, passed, len(checks)


def feedback_values(rule, coord, key_vals_ws, key_forms_ws, sub_ws, sub_forms_ws):
    """($expected, $actual) values for a fail-template."""
    expected_coord = coord
    if rule.kind == "result":
        try:
            expected_coord = parse_coord(rule.target)
        except ValueError:
            expected_coord = None
    expected = None
    if expected_coord is not None:
        if rule.kind == "literal":
            expected = key_vals_ws[expected_coord].value
        else:
            expected = key_expected_value(key_vals_ws, key_forms_ws, expected_coord)
    if rule.kind == "literal":
        actual = sub_ws[coord].value if sub_ws is not None else None
    else:
        actual = submission_value(sub_ws, sub_forms_ws, coord)
    return expected, actual


def grade(key_path, sub_path, reporter, out, check_out=None, html=None):
    """Grade the submission; in check mode returns (passed, total) checks instead."""
    for path in (key_path, sub_path):
        if not os.path.isfile(path):
            raise FatalError("file not found: %s" % path)
    key_forms = load_workbook(key_path, data_only=False)
    if MANIFEST_SHEET not in key_forms.sheetnames:
        raise FatalError("answer key is missing the '%s' worksheet" % MANIFEST_SHEET)
    key_vals = load_workbook(key_path, data_only=True)
    sub_vals = load_workbook(sub_path, data_only=True)
    sub_forms = load_workbook(sub_path, data_only=False)

    total_earned = 0
    total_possible = 0
    total_passed = 0
    total_checks = 0
    manifest = key_vals[MANIFEST_SHEET]
    manifest_headers = header_columns(manifest)
    name_col = find_column(manifest_headers, MANIFEST_HEADERS)
    threshold_cols = (find_column(manifest_headers, ("min-score",)),
                      find_column(manifest_headers, ("threshold-message",)))
    if name_col is None:
        reporter.warn("'%s' has no sheet-name column" % MANIFEST_SHEET)
    else:
        for row in data_rows(manifest):
            raw = row.get(name_col)
            if is_blank(raw):
                continue
            sheet_name = str(raw).strip()
            min_score, message = parse_threshold(row, threshold_cols, sheet_name, reporter)
            earned, possible, passed, checks = grade_sheet(
                sheet_name, key_vals, key_forms, sub_vals, sub_forms, reporter, out,
                min_score, message, check_out, html)
            total_earned += earned
            total_possible += possible
            total_passed += passed
            total_checks += checks
    if check_out is not None:
        check_out.emit("Total: %d / %d passed" % (total_passed, total_checks))
        return total_passed, total_checks
    out.emit("Total: %s / %s" % (format_number(total_earned), format_number(total_possible)))
    return total_earned, total_possible


def _cell_html(coord, concealed):
    if concealed:
        return '[concealed]<span class="hint" style="display:none">%s</span>' % escape(coord)
    return escape(coord)


def render_html(sections, total_text):
    """Render the collected per-sheet sections into a standalone HTML5 document."""
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        "<title>sheeteval report</title>",
        "</head>",
        "<body>",
    ]
    for kind, rows, threshold, subtotal in sections:
        parts.append('<section class="sheet">')
        if threshold is not None:
            parts.append('<p class="threshold">%s</p>' % escape(threshold))
        else:
            parts.append("<table>")
            if kind == "check":
                heads = ("Rule ID", "Cell", "Check Name", "Result", "Fail Message")
            else:
                heads = ("Rule ID", "Cell", "Outcome", "Earned", "Possible")
            parts.append("<tr>%s</tr>" % "".join("<th>%s</th>" % h for h in heads))
            for row in rows:
                if kind == "check":
                    _, rule_id, coord, concealed, check_name, passed, fail_msg = row
                    cells = (escape(rule_id), _cell_html(coord, concealed), escape(check_name),
                             "PASS" if passed else "FAIL", escape(fail_msg))
                    parts.append("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in cells))
                else:
                    _, rule_id, coord, concealed, outcome, got, shown, feedback = row
                    cells = (escape(rule_id), _cell_html(coord, concealed), outcome,
                             format_number(got), format_number(shown))
                    parts.append("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in cells))
                    if feedback is not None:
                        parts.append('<tr class="feedback"><td colspan="5">%s</td></tr>'
                                     % escape(feedback))
            parts.append("</table>")
        parts.append('<p class="subtotal">%s</p>' % escape(subtotal))
        parts.append("</section>")
    parts.append('<p class="total">%s</p>' % escape(total_text))
    parts.append("</body>")
    parts.append("</html>")
    return "\n".join(parts) + "\n"


def build_parser():
    p = argparse.ArgumentParser(prog="sheeteval", description="Grade a spreadsheet submission.")
    p.add_argument("answer_key")
    p.add_argument("submission")
    p.add_argument("--score-file", dest="score_file")
    p.add_argument("--report-file", dest="report_file")
    p.add_argument("--html-file", dest="html_file")
    p.add_argument("--detailed", action="store_true")
    p.add_argument("--check-mode", "-C", dest="check_mode", action="store_true")
    p.add_argument("--debug", "-d", action="store_true")
    p.add_argument("--log", "-l", action="store_true")
    p.add_argument("--quiet-warnings", dest="quiet_warnings", action="store_true")
    return p


def write_text(path, text, what):
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    except OSError as exc:
        raise FatalError("cannot write %s '%s': %s" % (what, path, exc.strerror or exc))


def main(argv=None):
    args = build_parser().parse_args(argv)
    reporter = Reporter(log=args.log, quiet=args.quiet_warnings)
    try:
        html = [] if args.html_file else None
        if args.check_mode:
            out = Output(detailed=args.detailed)
            passed, total = grade(args.answer_key, args.submission, reporter, Output(), out,
                                  html)
            if args.report_file:
                write_text(args.report_file, out.text(), "report file")
            if args.score_file:
                write_text(args.score_file, "%d\n" % passed, "score file")
            if args.html_file:
                write_text(args.html_file,
                           render_html(html, "Total: %d / %d passed" % (passed, total)),
                           "HTML file")
            if not args.detailed:
                print("Total: %d / %d passed" % (passed, total))
            return 0
        out = Output(detailed=args.detailed)
        earned, possible = grade(args.answer_key, args.submission, reporter, out, html=html)
        if args.report_file:
            write_text(args.report_file, out.text(), "report file")
        if args.score_file:
            write_text(args.score_file, format_number(earned) + "\n", "score file")
        if args.html_file:
            write_text(args.html_file,
                       render_html(html, "Total: %s / %s" % (format_number(earned),
                                                             format_number(possible))),
                       "HTML file")
    except FatalError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        if args.debug:
            traceback.print_exc()
        else:
            print("Error: %s" % (exc or exc.__class__.__name__), file=sys.stderr)
        return 1
    print("Assignment Score: %s / %s" % (format_number(earned), format_number(possible)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
