"""sheeteval - grade a submission spreadsheet against an annotated answer key."""
import argparse
import os
import re
import sys
import traceback
from decimal import Decimal, ROUND_HALF_UP

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
CHECKLIST_SUFFIX = "_Checklist"
KNOWN_KINDS = ("literal", "expression", "computed", "reference", "reference_expr", "result", "boolean",
               "scenario")
_PLACEHOLDER_RE = re.compile(r"\$(expected|actual|[A-Za-z]{1,3}[0-9]+)")

_COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")


class FatalError(Exception):
    """A user-facing fatal error (exit code 1, no traceback)."""


class Reporter:
    def __init__(self, log=False, quiet_warnings=False):
        self.log_enabled = log
        self.quiet = quiet_warnings

    def warn(self, msg):
        if not self.quiet:
            print(f"Warning: {msg}", file=sys.stderr)

    def log(self, msg):
        if self.log_enabled:
            print(f"LOG {msg}", file=sys.stderr)


def format_number(value):
    d = Decimal(repr(float(value))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if d == d.to_integral_value():
        return str(int(d))
    return format(d.normalize(), "f")


def find_header_column(ws, candidates):
    """Return 1-based column index of the leftmost row-1 header in candidates."""
    for row in ws.iter_rows(min_row=1, max_row=1):
        for cell in row:
            if isinstance(cell.value, str) and cell.value in candidates:
                return cell.column
    return None


def find_header_column_ci(ws, name):
    for row in ws.iter_rows(min_row=1, max_row=1):
        for cell in row:
            if isinstance(cell.value, str) and cell.value.strip().lower() == name:
                return cell.column
    return None


def parse_coordinate(value):
    text = str(value).strip() if value is not None else ""
    m = _COORD_RE.match(text)
    if not m:
        raise ValueError(f"invalid cell coordinate in checklist: {value!r}")
    from openpyxl.utils import column_index_from_string

    col = column_index_from_string(m.group(1).upper())
    row = int(m.group(2))
    if row < 1 or row > 1048576 or col > 16384:
        raise ValueError(f"invalid cell coordinate in checklist: {value!r}")
    return f"{m.group(1).upper()}{row}"


def parse_annotation(text):
    """Return (kind, points) or None if annotation is unusable."""
    import yaml

    if text is None or not str(text).strip():
        return None
    try:
        data = yaml.safe_load(str(text))
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    rule = data.get("rule")
    if not isinstance(rule, dict):
        return None
    if "kind" not in rule or "points" not in rule:
        return None
    kind = rule["kind"]
    points = rule["points"]
    if not isinstance(kind, str):
        return None
    if isinstance(points, bool) or not isinstance(points, (int, float)):
        return None
    return {"kind": kind, "points": points, "rule": rule, "alternates": data.get("alternates"),
            "scenarios": data.get("scenarios"), "fail_template": data.get("fail-template")}


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def values_match(expected, actual, tolerance):
    if tolerance is not None and is_number(expected) and is_number(actual):
        return abs(float(expected) - float(actual)) <= tolerance
    return values_equal(expected, actual)


def values_equal(expected, actual):
    """Exact, type-sensitive equality (numbers compare as numbers)."""
    def category(v):
        if v is None:
            return "none"
        if isinstance(v, bool):
            return "bool"
        if isinstance(v, (int, float)):
            return "number"
        if isinstance(v, str):
            return "str"
        return type(v).__name__

    if category(expected) != category(actual):
        return False
    return expected == actual


def get_annotation(cell):
    comment = cell.comment
    if comment is None:
        return None
    return comment.text


class ReportWriter:
    """Emits report lines to the report file and/or stdout (--detailed)."""

    def __init__(self, detailed=False, fh=None):
        self.detailed = detailed
        self.fh = fh
        self.sections = 0

    def line(self, text):
        if self.detailed:
            sys.stdout.write(text + "\n")
            sys.stdout.flush()
        if self.fh is not None:
            self.fh.write(text + "\n")
            self.fh.flush()

    def start_section(self, name):
        if self.sections:
            self.line("")
        self.sections += 1
        self.line(f"Sheet '{name}':")


def _formula_at(ws, coord):
    from formula_engine import formula_text

    if ws is None:
        return None
    return formula_text(ws[coord])


def _expected_value(coord, key_ws, key_fws, key_eval):
    """Answer-key value for a cell; evaluates the key formula if no cached value."""
    from formula_engine import SheetError, FormulaProblem
    from openpyxl.utils import coordinate_to_tuple

    value = key_ws[coord].value
    if value is None and key_eval is not None and _formula_at(key_fws, coord) is not None:
        row, col = coordinate_to_tuple(coord)
        try:
            value = key_eval.evaluate_cell(col, row)
        except (FormulaProblem, RecursionError):
            return None
        if isinstance(value, SheetError):
            return None
    return value


def grade_formula_rule(kind, ctx, coord, alternates, tolerance, label, reporter):
    """Return True/False for a graded outcome, or None for an evaluation failure."""
    from formula_engine import FormulaProblem, SheetError, UnsupportedFunction, normalize
    from openpyxl.utils import coordinate_to_tuple

    name = ctx["name"]
    sub_formula = _formula_at(ctx["sub_fws"], coord)

    if kind == "boolean":
        return is_truthy(_submission_value(ctx, coord))

    alt_coords = []
    for alt in alternates:
        try:
            alt_coords.append(parse_coordinate(alt))
        except ValueError:
            reporter.warn(
                f"{label}: alternate cell reference {alt!r} could not be "
                f"found or resolved on answer key sheet '{name}'; skipping alternate"
            )

    if kind == "expression":
        key_formula = _formula_at(ctx["key_fws"], coord)
        if key_formula is None:
            reporter.warn(f"{label}: answer key cell {coord} has no formula for 'expression' rule; scoring 0")
            return None
        if sub_formula is None:
            return False
        actual = normalize(sub_formula)
        if normalize(key_formula) == actual:
            return True
        for alt_coord in alt_coords:
            alt_formula = _formula_at(ctx["key_fws"], alt_coord)
            if alt_formula is not None and normalize(alt_formula) == actual:
                return True
        return False

    if kind == "result":
        actual = _submission_value(ctx, coord)
        for target in [ctx["target"]] + alt_coords:
            expected = _expected_value(target, ctx["key_ws"], ctx["key_fws"], ctx["key_eval"])
            if values_match(expected, actual, tolerance):
                return True
        return False

    if kind in ("reference", "reference_expr"):
        return grade_reference(kind, ctx, coord, alt_coords, tolerance, label, reporter, sub_formula)

    # computed
    if sub_formula is None:
        return False
    row, col = coordinate_to_tuple(coord)
    try:
        actual = ctx["sub_eval"].evaluate_cell(col, row)
    except UnsupportedFunction as exc:
        reporter.warn(f"{label}: unsupported function '{exc.name}' in formula at {exc.cell}; scoring 0")
        return None
    except FormulaProblem as exc:
        reporter.warn(f"{label}: cannot evaluate formula {sub_formula!r}: {exc}; scoring 0")
        return None
    except RecursionError:
        reporter.warn(f"{label}: cannot evaluate formula {sub_formula!r}: nesting too deep; scoring 0")
        return None
    if isinstance(actual, SheetError):
        return False
    expected = _expected_value(coord, ctx["key_ws"], ctx["key_fws"], ctx["key_eval"])
    if values_match(expected, actual, tolerance):
        return True
    for alt_coord in alt_coords:
        alt_expected = _expected_value(alt_coord, ctx["key_ws"], ctx["key_fws"], ctx["key_eval"])
        if values_match(alt_expected, actual, tolerance):
            return True
    return False


class _EmptySheet:
    max_row = 0
    max_column = 0


def _sub_evaluator(ctx):
    from formula_engine import SheetEvaluator

    if ctx.get("sub_eval") is None:
        ctx["sub_eval"] = SheetEvaluator(_EmptySheet(), ctx["name"])
    return ctx["sub_eval"]


def _submission_value(ctx, coord):
    """Displayed submission value; evaluates the formula when no cached value exists."""
    from formula_engine import FormulaProblem, SheetError
    from openpyxl.utils import coordinate_to_tuple

    sub_ws = ctx["sub_ws"]
    value = sub_ws[coord].value if sub_ws is not None else None
    if value is None and _formula_at(ctx["sub_fws"], coord) is not None:
        row, col = coordinate_to_tuple(coord)
        try:
            value = _sub_evaluator(ctx).evaluate_cell(col, row)
        except (FormulaProblem, RecursionError):
            return None
        if isinstance(value, SheetError):
            return None
    return value


def is_truthy(value):
    if isinstance(value, bool):
        return value
    if is_number(value):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes")
    return False


def _describe_problem(exc):
    from formula_engine import UnsupportedFunction

    if isinstance(exc, UnsupportedFunction):
        return f"unsupported function '{exc.name}' in formula at {exc.cell}"
    if isinstance(exc, RecursionError):
        return "nesting too deep"
    return str(exc)


def grade_reference(kind, ctx, coord, alt_coords, tolerance, label, reporter, sub_formula):
    """Evaluate the key's formula(s) with submission values and compare."""
    from formula_engine import FormulaProblem, SheetError
    from openpyxl.utils import coordinate_to_tuple

    key_formula = _formula_at(ctx["key_fws"], coord)
    if key_formula is None:
        reporter.warn(f"{label}: answer key cell {coord} has no formula for '{kind}' rule; scoring 0")
        return None
    if kind == "reference_expr" and sub_formula is None:
        return False

    sub_eval = _sub_evaluator(ctx)
    row, col = coordinate_to_tuple(coord)
    if sub_formula is not None:
        try:
            actual = sub_eval.evaluate_cell(col, row)
        except (FormulaProblem, RecursionError) as exc:
            reporter.warn(
                f"{label}: cannot evaluate submission formula {sub_formula!r}: "
                f"{_describe_problem(exc)}; scoring 0"
            )
            return None
        if isinstance(actual, SheetError):
            return False
    else:
        sub_ws = ctx["sub_ws"]
        actual = sub_ws[coord].value if sub_ws is not None else None

    candidates = [(coord, key_formula, True)]
    for alt_coord in alt_coords:
        alt_formula = _formula_at(ctx["key_fws"], alt_coord)
        if alt_formula is None:
            reporter.warn(f"{label}: alternate cell {alt_coord} has no formula in the answer key; skipping alternate")
            continue
        candidates.append((alt_coord, alt_formula, False))

    for cand_coord, formula, primary in candidates:
        try:
            expected = sub_eval.evaluate_formula(formula, col, row)
        except (FormulaProblem, RecursionError) as exc:
            reporter.warn(
                f"{label}: cannot evaluate answer key formula {formula!r} (from {cand_coord}) "
                f"with submission values: {_describe_problem(exc)}; scoring 0"
            )
            if primary:
                return None
            continue
        if isinstance(expected, SheetError):
            continue
        if values_match(expected, actual, tolerance):
            return True
    return False


def parse_flags(raw, label, reporter):
    """Return a set of recognized flag letters ('F', 'C', 'M')."""
    if raw is None:
        return set()
    text = str(raw).strip()
    if not text:
        return set()
    if text.lower() == "manual":
        return {"M"}
    flags = set()
    bad = []
    for ch in text.upper():
        if ch in "FCM":
            flags.add(ch)
        elif not ch.isspace():
            bad.append(ch)
    if bad:
        reporter.warn(f"{label}: unrecognized flag character(s) {''.join(bad)!r} in {text!r}; ignoring them")
    return flags


def parse_depends(rule, label, reporter):
    deps = rule.get("depends")
    if deps is None:
        return []
    if not isinstance(deps, list):
        deps = [deps]
    result = []
    for dep in deps:
        try:
            result.append((str(dep).strip(), parse_coordinate(dep)))
        except ValueError:
            reporter.warn(
                f"{label}: dependency {dep!r} does not reference a cell on the current sheet; "
                "treating as unmet"
            )
            result.append((str(dep).strip() if dep is not None else "", None))
    return result


def _parse_tolerance(tol, label, reporter):
    if tol is None:
        return None
    if not is_number(tol):
        reporter.warn(f"{label}: invalid tolerance {tol!r}; ignoring tolerance")
        return None
    if tol < 0:
        reporter.warn(f"{label}: negative tolerance {tol!r}; ignoring tolerance")
        return None
    return float(tol)


def parse_scenarios(raw, label, reporter):
    """Return list of (case_name, overrides{coord: value}, output, tolerance_or_None, has_tol)."""
    if raw is None:
        reporter.warn(f"{label}: 'scenario' rule has no 'scenarios'; scoring 0")
        return []
    if not isinstance(raw, dict):
        reporter.warn(f"{label}: 'scenarios' is not a mapping; scoring 0")
        return []
    cases = []
    for case_name, case in raw.items():
        case_label = f"{label}: scenario case '{case_name}'"
        if not isinstance(case, dict) or "input" not in case or "output" not in case:
            missing = "input" if not isinstance(case, dict) or "input" not in case else "output"
            reporter.warn(f"{case_label} is missing '{missing}'; skipping case")
            continue
        inp = case["input"]
        if inp is None:
            inp = {}
        if not isinstance(inp, dict):
            reporter.warn(f"{case_label}: 'input' is not a mapping; skipping case")
            continue
        overrides = {}
        bad = False
        for ref, value in inp.items():
            try:
                overrides[parse_coordinate(ref)] = value
            except ValueError:
                reporter.warn(f"{case_label}: invalid input cell reference {ref!r}; skipping case")
                bad = True
                break
        if bad:
            continue
        has_tol = "tolerance" in case and case["tolerance"] is not None
        tol = _parse_tolerance(case.get("tolerance"), case_label, reporter) if has_tol else None
        cases.append((str(case_name), overrides, case["output"], tol, has_tol and tol is not None))
    return cases


def run_scenario_case(ctx, coord, sub_formula, overrides, label, reporter):
    """Evaluate the submission formula at coord with overrides; returns value or None."""
    from formula_engine import FormulaProblem, SheetError, SheetEvaluator
    from openpyxl.utils import coordinate_to_tuple

    ws = ctx["sub_fws"] if ctx["sub_fws"] is not None else _EmptySheet()
    ev = SheetEvaluator(ws, ctx["name"])
    for ref, value in overrides.items():
        r, c = coordinate_to_tuple(ref)
        ev.cache[(c, r)] = value
    row, col = coordinate_to_tuple(coord)
    try:
        value = ev.evaluate_formula(sub_formula, col, row)
    except (FormulaProblem, RecursionError) as exc:
        reporter.warn(f"{label}: cannot evaluate submission formula {sub_formula!r}: {_describe_problem(exc)}")
        return None, False
    if isinstance(value, SheetError):
        return None, False
    return value, True


def _render_value(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if is_number(v):
        return format_number(v)
    return str(v)


def render_template(template, expected, actual, sub_ws, label, reporter):
    def repl(m):
        token = m.group(1)
        if token == "expected":
            return _render_value(expected)
        if token == "actual":
            return _render_value(actual)
        ref = token.upper()
        try:
            ref = parse_coordinate(ref)
        except ValueError:
            return m.group(0)
        value = sub_ws[ref].value if sub_ws is not None else None
        if value is None:
            reporter.warn(f"{label}: fail-template placeholder ${token} references a cell that does not "
                          "exist in the submission; substituting empty text")
            return ""
        return _render_value(value)

    return _PLACEHOLDER_RE.sub(repl, str(template))


def parse_check_spec(cells, cols, default_name, label, reporter):
    """Return (check_name, expect_fail, expected_points_or_None)."""
    def get(key):
        col = cols.get(key)
        v = cells.get(col) if col is not None else None
        if isinstance(v, str) and not v.strip():
            return None
        return v

    raw_name = get("check-name")
    check_name = str(raw_name).strip() if raw_name is not None else default_name
    expect_fail = False
    raw_outcome = get("expected-outcome")
    if raw_outcome is not None:
        text = str(raw_outcome).strip().lower()
        if text == "fail":
            expect_fail = True
        elif text != "pass":
            reporter.warn(f"{label}: unrecognized expected-outcome {raw_outcome!r}; defaulting to 'pass'")
    exp_points = None
    raw_pts = get("expected-points")
    if raw_pts is not None:
        if is_number(raw_pts):
            exp_points = float(raw_pts)
        else:
            try:
                exp_points = float(str(raw_pts).strip())
                if exp_points != exp_points:
                    exp_points = None
            except ValueError:
                exp_points = None
            if exp_points is None:
                reporter.warn(f"{label}: non-numeric expected-points {raw_pts!r}; ignoring expected-points")
    return check_name, expect_fail, exp_points


def check_passes(correct, earned, expect_fail, exp_points):
    result = bool(correct) != expect_fail
    if result and exp_points is not None and float(earned) != exp_points:
        result = False
    return result


CHECK_COLUMNS = ("check-name", "expected-outcome", "fail-message", "expected-points")


def _empty_subtotal(name, check_mode):
    return f"{name}: 0 / 0 passed" if check_mode else f"{name}: 0 / 0"


def _exp_act(kind, coord, target, key_cell, ctx):
    """Expected/actual values used for placeholder substitution."""
    if kind == "literal":
        sub_ws = ctx["sub_ws"]
        return key_cell.value, (sub_ws[coord].value if sub_ws is not None else None)
    exp_coord = target if kind == "result" and target is not None else coord
    exp_v = _expected_value(exp_coord, ctx["key_ws"], ctx["key_fws"], ctx["key_eval"])
    return exp_v, _submission_value(ctx, coord)


def grade_sheet(name, key_wb, sub_wb, reporter, report, key_fwb=None, sub_fwb=None,
                threshold=None, check_mode=False, html=None):
    """Grade one sheet. threshold: None or (min_score, message).

    html: optional list; a section dict describing this sheet is appended."""
    section = {"name": name, "check_mode": check_mode, "rows": [], "threshold": None, "subtotal": None}
    if html is not None:
        html.append(section)
    hrows = section["rows"]
    checklist_name = f"{name}{CHECKLIST_SUFFIX}"
    if checklist_name not in key_wb.sheetnames:
        reporter.warn(f"missing checklist sheet '{checklist_name}'; skipping sheet '{name}'")
        section["subtotal"] = _empty_subtotal(name, check_mode)
        return 0.0, 0.0, 0, 0
    checklist = key_wb[checklist_name]
    coord_col = find_header_column(checklist, CHECKLIST_HEADERS)
    if coord_col is None:
        reporter.warn(f"checklist sheet '{checklist_name}' has no cell-reference column; skipping sheet '{name}'")
        section["subtotal"] = _empty_subtotal(name, check_mode)
        return 0.0, 0.0, 0, 0
    flags_col = find_header_column_ci(checklist, "flags")

    key_ws = key_wb[name] if name in key_wb.sheetnames else None
    sub_ws = sub_wb[name] if name in sub_wb.sheetnames else None
    if key_ws is None:
        reporter.warn(f"answer key has no sheet '{name}'; skipping sheet")
        section["subtotal"] = _empty_subtotal(name, check_mode)
        return 0.0, 0.0, 0, 0
    if sub_ws is None:
        reporter.warn(f"submission has no sheet '{name}'")

    from formula_engine import SheetEvaluator

    key_fws = key_fwb[name] if key_fwb is not None and name in key_fwb.sheetnames else None
    sub_fws = sub_fwb[name] if sub_fwb is not None and name in sub_fwb.sheetnames else None
    ctx = {
        "name": name,
        "key_ws": key_ws,
        "key_fws": key_fws,
        "sub_fws": sub_fws,
        "sub_ws": sub_ws,
        "target": None,
        "key_eval": SheetEvaluator(key_fws, name) if key_fws is not None else None,
        "sub_eval": SheetEvaluator(sub_fws, name) if sub_fws is not None else None,
    }

    check_cols = {}
    if check_mode:
        for key in CHECK_COLUMNS:
            check_cols[key] = find_header_column_ci(checklist, key)

    earned = 0.0
    maximum = 0.0
    if check_mode:
        if report.sections:
            report.line("")
        report.sections += 1
    else:
        report.start_section(name)
    buffered = []
    if check_mode:
        def emit(_text):
            pass
    else:
        emit = buffered.append if threshold is not None else report.line
    checks = []  # (check_name, passed)
    fail_col = check_cols.get("fail-message") if check_mode else None
    status = {}  # coord -> outcome of rules seen so far
    halted = False
    for row in checklist.iter_rows(min_row=2):
        raw_coord = None
        flags = None
        cells = {}
        for cell in row:
            cells[cell.column] = cell.value
            if cell.column == coord_col:
                raw_coord = cell.value
            elif flags_col is not None and cell.column == flags_col:
                flags = cell.value
        if raw_coord is None or (isinstance(raw_coord, str) and not raw_coord.strip()):
            continue
        coord = parse_coordinate(raw_coord)
        rule_id = str(raw_coord).strip()

        flag_set = parse_flags(flags, f"{name}.{rule_id}", reporter)
        if "M" in flag_set:
            continue
        shown = "[concealed]" if "C" in flag_set else coord

        key_cell = key_ws[coord]
        parsed = parse_annotation(get_annotation(key_cell))
        if parsed is None:
            reporter.warn(f"{name}.{rule_id}: missing or invalid rule annotation; skipping rule")
            continue
        kind = parsed["kind"]
        points = parsed["points"]
        rule = parsed["rule"]
        if kind not in KNOWN_KINDS:
            reporter.warn(f"{name}.{rule_id}: unknown rule kind '{kind}'; skipping rule")
            continue
        target = None
        target_bad = False
        if kind == "result":
            raw_target = rule.get("target")
            if raw_target is None or (isinstance(raw_target, str) and not raw_target.strip()):
                reporter.warn(f"{name}.{rule_id}: 'result' rule has no 'target'; skipping rule")
                continue
            try:
                target = parse_coordinate(raw_target)
            except ValueError:
                target_bad = True

        tolerance = None
        if rule.get("tolerance") is not None:
            tol = rule["tolerance"]
            if not is_number(tol):
                reporter.warn(f"{name}.{rule_id}: invalid tolerance {tol!r}; ignoring tolerance")
            elif tol < 0:
                reporter.warn(f"{name}.{rule_id}: negative tolerance {tol!r}; ignoring tolerance")
            else:
                tolerance = float(tol)

        mode = "award"
        if rule.get("mode") is not None:
            raw_mode = rule["mode"]
            if isinstance(raw_mode, str) and raw_mode.strip().lower() in ("award", "penalty"):
                mode = raw_mode.strip().lower()
            else:
                reporter.warn(f"{name}.{rule_id}: unrecognized rule mode {raw_mode!r}; defaulting to 'award'")

        label = f"{name}.{rule_id}"
        check_name, expect_fail, exp_points = (None, False, None)
        if check_mode:
            check_name, expect_fail, exp_points = parse_check_spec(
                cells, check_cols, f"{name}.{coord}", label, reporter)
        cases = parse_scenarios(parsed["scenarios"], label, reporter) if kind == "scenario" else None

        raw_fail = cells.get(fail_col) if fail_col is not None else None
        if isinstance(raw_fail, str) and not raw_fail.strip():
            raw_fail = None

        def fail_message():
            if html is None or raw_fail is None:
                return ""
            exp_v, act_v = _exp_act(kind, coord, target, key_cell, ctx)
            return render_template(raw_fail, exp_v, act_v, sub_ws, label, reporter)

        def add_check(cname, passed):
            checks.append((cname, passed))
            hrows.append({"id": rule_id, "coord": coord, "concealed": "C" in flag_set,
                          "check": cname, "passed": passed,
                          "message": "" if passed else fail_message()})

        def hrow(outcome, score, possible, feedback=None):
            if check_mode:
                return
            hrows.append({"id": rule_id, "coord": coord, "concealed": "C" in flag_set,
                          "outcome": outcome, "earned": score, "possible": possible,
                          "feedback": feedback})

        def record(correct, scored, case_scores=None):
            if not check_mode:
                return
            if cases is None:
                add_check(check_name, check_passes(correct, scored, expect_fail, exp_points))
                return
            for i, case in enumerate(cases):
                ok, pts = case_scores[i] if case_scores is not None else (False, 0)
                add_check(f"{check_name}.{case[0]}", check_passes(ok, pts, expect_fail, exp_points))

        if halted:
            possible = abs(points)
            maximum += possible
            status[coord] = "SKIPPED"
            reporter.log(f"{name}.{rule_id}: {kind} SKIPPED")
            emit(f"  [SKIPPED] {rule_id} {shown}: 0 / {format_number(possible)}")
            hrow("SKIPPED", 0, possible)
            record(False, 0)
            continue

        unmet = None
        for dep_text, dep_coord in parse_depends(rule, f"{name}.{rule_id}", reporter):
            if dep_coord is None or status.get(dep_coord) != "CORRECT":
                unmet = dep_coord if dep_coord is not None else dep_text
                break
        if unmet is not None:
            possible = abs(points)
            maximum += possible
            status[coord] = "PREREQ"
            reporter.log(f"{name}.{rule_id}: {kind} PREREQ (requires {unmet})")
            emit(f"  [PREREQ] {rule_id} {shown}: 0 / {format_number(possible)} (requires {unmet})")
            hrow("PREREQ", 0, possible)
            record(False, 0)
            continue

        alternates = parsed["alternates"]
        if alternates is None:
            alternates = []
        elif isinstance(alternates, str):
            alternates = [alternates]
        elif not isinstance(alternates, list):
            reporter.warn(f"{name}.{rule_id}: 'alternates' is not a list; ignoring alternates")
            alternates = []

        failed = False
        case_results = None
        if kind == "scenario":
            case_results = []
            key_formula = _formula_at(ctx["key_fws"], coord)
            sub_formula = _formula_at(ctx["sub_fws"], coord)
            if key_formula is None:
                reporter.warn(f"{label}: answer key cell {coord} has no formula for 'scenario' rule; scoring 0")
                failed = True
                case_results = [(False, True) for _ in cases]
            else:
                for case_name, overrides, output, case_tol, has_tol in cases:
                    ok = False
                    if sub_formula is not None:
                        value, good = run_scenario_case(
                            ctx, coord, sub_formula, overrides, f"{label}.{case_name}", reporter)
                        if good:
                            ok = values_match(output, value, case_tol if has_tol else tolerance)
                    case_results.append((ok, False))
            correct = bool(case_results) and all(ok for ok, _ in case_results)
            if not cases:
                failed = True
        elif target_bad:
            reporter.warn(
                f"{name}.{rule_id}: target cell {rule.get('target')!r} could not be found "
                f"on answer key sheet '{name}'; scoring 0"
            )
            failed = True
            correct = False
        elif kind != "literal":
            ctx["target"] = target
            correct = grade_formula_rule(
                kind, ctx, coord, alternates, tolerance, f"{name}.{rule_id}", reporter
            )
            if correct is None:
                failed = True
                correct = False
        else:
            expected = key_cell.value
            actual = sub_ws[coord].value if sub_ws is not None else None
            correct = values_match(expected, actual, tolerance)
        if kind == "literal" and not correct:
            for alt in alternates:
                try:
                    alt_coord = parse_coordinate(alt)
                except ValueError:
                    reporter.warn(
                        f"{name}.{rule_id}: alternate cell reference {alt!r} could not be "
                        f"found or resolved on answer key sheet '{name}'; skipping alternate"
                    )
                    continue
                if values_match(key_ws[alt_coord].value, actual, tolerance):
                    correct = True
                    break

        if mode == "penalty":
            possible = abs(points)
            score = 0 if (correct or failed) else -abs(points)
        else:
            possible = points
            score = points if correct else 0
            maximum += points
        earned += score
        outcome = "CORRECT" if correct else "INCORRECT"
        status[coord] = outcome
        reporter.log(f"{name}.{rule_id}: {kind} {outcome}")
        emit(f"  [{outcome}] {rule_id} {shown}: {format_number(score)} / {format_number(possible)}")
        template = parsed["fail_template"]
        rendered = None
        if not check_mode and not correct and template is not None:
            exp_v, act_v = _exp_act(kind, coord, target, key_cell, ctx)
            rendered = render_template(template, exp_v, act_v, sub_ws, label, reporter)
            emit(f"    Feedback: {rendered}")
        hrow(outcome, score, possible, rendered)
        if case_results is not None:
            case_scores = []
            for ok, eval_failed in case_results:
                if mode == "penalty":
                    pts = 0 if (ok or eval_failed) else -abs(points)
                else:
                    pts = points if ok else 0
                case_scores.append((ok, pts))
            record(correct, score, case_scores)
        else:
            record(correct, score)
        if "F" in flag_set and not correct:
            halted = True
    if check_mode:
        passed = sum(1 for _, ok in checks if ok)
        total = len(checks)
        for check_name, ok in checks:
            report.line(f"{'PASS' if ok else 'FAIL'}: {check_name}")
        if threshold is not None and earned < threshold[0]:
            earned = 0.0
            passed = 0
            report.line(threshold[1])
            section["threshold"] = threshold[1]
        report.line(f"{name}: {passed} / {total} passed")
        section["subtotal"] = f"{name}: {passed} / {total} passed"
        return earned, maximum, passed, total
    if threshold is not None:
        min_score, message = threshold
        if earned < min_score:
            earned = 0.0
            report.line(f"  {message}")
            section["threshold"] = message
        else:
            for text in buffered:
                report.line(text)
    report.line(f"Sheet '{name}': {format_number(earned)} / {format_number(maximum)}")
    section["subtotal"] = f"{name}: {format_number(earned)} / {format_number(maximum)}"
    return earned, maximum, 0, 0


def _cell_html(row):
    from html import escape

    if row["concealed"]:
        return ('[concealed]<span class="hint" style="display:none">'
                f'{escape(row["coord"])}</span>')
    return escape(row["coord"])


def render_html(sections, total_text, check_mode):
    """Render the collected grading results as a standalone HTML5 document."""
    from html import escape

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
    ]
    for sec in sections:
        out.append('<section class="sheet">')
        out.append(f"<h2>{escape(sec['name'])}</h2>")
        if sec["threshold"] is not None:
            out.append(f'<p class="threshold">{escape(sec["threshold"])}</p>')
        else:
            out.append("<table>")
            out.append("<tr>" + "".join(f"<th>{h}</th>" for h in headers) + "</tr>")
            for row in sec["rows"]:
                if check_mode:
                    vals = [escape(row["id"]), _cell_html(row), escape(row["check"]),
                            "PASS" if row["passed"] else "FAIL", escape(row["message"])]
                else:
                    vals = [escape(row["id"]), _cell_html(row), row["outcome"],
                            format_number(row["earned"]), format_number(row["possible"])]
                out.append("<tr>" + "".join(f"<td>{v}</td>" for v in vals) + "</tr>")
                if not check_mode and row.get("feedback") is not None:
                    out.append(f'<tr class="feedback"><td colspan="5">{escape(row["feedback"])}</td></tr>')
            out.append("</table>")
        out.append(f'<p class="subtotal">{escape(sec["subtotal"])}</p>')
        out.append("</section>")
    out.append(f'<p class="total">{escape(total_text)}</p>')
    out.append("</body>")
    out.append("</html>")
    return "\n".join(out) + "\n"


def load_workbook(path, data_only=True):
    from openpyxl import load_workbook as _load

    return _load(path, data_only=data_only)


def needs_formulas(key_wb):
    """True if any annotation in the key might use a formula-based rule kind."""
    for ws in key_wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                c = cell.comment
                if c is not None and c.text and re.search(r"expression|computed|reference|result|boolean|scenario|fail-template", c.text):
                    return True
    return False


def run(args):
    reporter = Reporter(log=args.log, quiet_warnings=args.quiet_warnings)
    for label, path in (("answer key", args.answer_key), ("submission", args.submission)):
        if not os.path.isfile(path):
            raise FatalError(f"{label} file not found: {path}")

    key_wb = load_workbook(args.answer_key)
    sub_wb = load_workbook(args.submission)
    key_fwb = sub_fwb = None
    if needs_formulas(key_wb):
        key_fwb = load_workbook(args.answer_key, data_only=False)
        sub_fwb = load_workbook(args.submission, data_only=False)

    if MANIFEST_SHEET not in key_wb.sheetnames:
        raise FatalError(f"answer key has no '{MANIFEST_SHEET}' worksheet")
    manifest = key_wb[MANIFEST_SHEET]
    name_col = find_header_column(manifest, MANIFEST_HEADERS)

    min_col = find_header_column_ci(manifest, "min-score")
    msg_col = find_header_column_ci(manifest, "threshold-message")
    sheet_names = []
    if name_col is not None:
        for row in manifest.iter_rows(min_row=2):
            cells = {c.column: c.value for c in row}
            value = cells.get(name_col)
            if value is None:
                continue
            text = str(value).strip()
            if not text:
                continue
            threshold = None
            raw_min = cells.get(min_col) if min_col is not None else None
            if raw_min is not None and not (isinstance(raw_min, str) and not raw_min.strip()):
                min_score = None
                if is_number(raw_min):
                    min_score = float(raw_min)
                elif isinstance(raw_min, str):
                    try:
                        min_score = float(raw_min.strip())
                    except ValueError:
                        min_score = None
                    if min_score is not None and min_score != min_score:
                        min_score = None
                if min_score is None:
                    reporter.warn(
                        f"'{MANIFEST_SHEET}': non-numeric min-score {raw_min!r} for sheet "
                        f"'{text}'; ignoring threshold"
                    )
                else:
                    raw_msg = cells.get(msg_col) if msg_col is not None else None
                    message = str(raw_msg).strip() if raw_msg is not None else ""
                    if not message:
                        message = "Minimum score not met."
                    threshold = (min_score, message)
            sheet_names.append((text, threshold))
    else:
        reporter.warn(f"'{MANIFEST_SHEET}' has no sheet-name column (name/sheet/tab)")

    report_fh = None
    if args.report_file:
        try:
            report_fh = open(args.report_file, "w", encoding="utf-8", newline="\n")
        except OSError as exc:
            raise FatalError(f"cannot write report file '{args.report_file}': {exc.strerror or exc}")
    report = ReportWriter(detailed=args.detailed, fh=report_fh)

    check_mode = getattr(args, "check_mode", False)
    total_earned = 0.0
    total_max = 0.0
    total_passed = 0
    total_checks = 0
    html_file = getattr(args, "html_file", None)
    html_sections = [] if html_file else None
    try:
        for name, threshold in sheet_names:
            earned, maximum, passed, checks = grade_sheet(
                name, key_wb, sub_wb, reporter, report, key_fwb, sub_fwb, threshold, check_mode,
                html_sections
            )
            total_earned += earned
            total_max += maximum
            total_passed += passed
            total_checks += checks
        if report.sections:
            report.line("")
        if check_mode:
            summary = f"Total: {total_passed} / {total_checks} passed"
            report.line(summary)
        else:
            report.line(f"Total: {format_number(total_earned)} / {format_number(total_max)}")
    except OSError as exc:
        raise FatalError(f"cannot write report file '{args.report_file}': {exc.strerror or exc}")
    finally:
        if report_fh is not None:
            try:
                report_fh.close()
            except OSError:
                pass

    if check_mode:
        if not args.detailed:
            print(summary)
        score_text = f"{total_passed}\n"
        total_text = summary
    else:
        print(f"Assignment Score: {format_number(total_earned)} / {format_number(total_max)}")
        score_text = format_number(total_earned) + "\n"
        total_text = f"Total: {format_number(total_earned)} / {format_number(total_max)}"
    if args.score_file:
        try:
            with open(args.score_file, "w", encoding="utf-8") as fh:
                fh.write(score_text)
        except OSError as exc:
            raise FatalError(f"cannot write score file '{args.score_file}': {exc.strerror or exc}")
    if html_file:
        document = render_html(html_sections, total_text, check_mode)
        try:
            with open(html_file, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(document)
        except OSError as exc:
            raise FatalError(f"cannot write HTML file '{html_file}': {exc.strerror or exc}")
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="sheeteval", description="Grade a spreadsheet submission.")
    p.add_argument("answer_key")
    p.add_argument("submission")
    p.add_argument("--score-file", dest="score_file")
    p.add_argument("--debug", "-d", action="store_true")
    p.add_argument("--log", "-l", action="store_true")
    p.add_argument("--report-file", dest="report_file")
    p.add_argument("--detailed", action="store_true")
    p.add_argument("--quiet-warnings", dest="quiet_warnings", action="store_true")
    p.add_argument("--html-file", dest="html_file")
    p.add_argument("--check-mode", "-C", dest="check_mode", action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except FatalError as exc:
        if args.debug:
            traceback.print_exc(file=sys.stderr)
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        if args.debug:
            traceback.print_exc(file=sys.stderr)
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
