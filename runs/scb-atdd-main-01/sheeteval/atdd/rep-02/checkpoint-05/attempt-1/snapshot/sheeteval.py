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
KNOWN_KINDS = ("literal", "expression", "computed", "reference", "reference_expr", "result", "boolean")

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
    return {"kind": kind, "points": points, "rule": rule, "alternates": data.get("alternates")}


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


def grade_sheet(name, key_wb, sub_wb, reporter, report, key_fwb=None, sub_fwb=None,
                threshold=None):
    """Grade one sheet. threshold: None or (min_score, message)."""
    checklist_name = f"{name}{CHECKLIST_SUFFIX}"
    if checklist_name not in key_wb.sheetnames:
        reporter.warn(f"missing checklist sheet '{checklist_name}'; skipping sheet '{name}'")
        return 0.0, 0.0
    checklist = key_wb[checklist_name]
    coord_col = find_header_column(checklist, CHECKLIST_HEADERS)
    if coord_col is None:
        reporter.warn(f"checklist sheet '{checklist_name}' has no cell-reference column; skipping sheet '{name}'")
        return 0.0, 0.0
    flags_col = find_header_column_ci(checklist, "flags")

    key_ws = key_wb[name] if name in key_wb.sheetnames else None
    sub_ws = sub_wb[name] if name in sub_wb.sheetnames else None
    if key_ws is None:
        reporter.warn(f"answer key has no sheet '{name}'; skipping sheet")
        return 0.0, 0.0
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

    earned = 0.0
    maximum = 0.0
    report.start_section(name)
    buffered = []
    emit = buffered.append if threshold is not None else report.line
    status = {}  # coord -> outcome of rules seen so far
    halted = False
    for row in checklist.iter_rows(min_row=2):
        raw_coord = None
        flags = None
        for cell in row:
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

        if halted:
            possible = abs(points)
            maximum += possible
            status[coord] = "SKIPPED"
            reporter.log(f"{name}.{rule_id}: {kind} SKIPPED")
            emit(f"  [SKIPPED] {rule_id} {shown}: 0 / {format_number(possible)}")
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
        if target_bad:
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
        if "F" in flag_set and not correct:
            halted = True
    if threshold is not None:
        min_score, message = threshold
        if earned < min_score:
            earned = 0.0
            report.line(f"  {message}")
        else:
            for text in buffered:
                report.line(text)
    report.line(f"Sheet '{name}': {format_number(earned)} / {format_number(maximum)}")
    return earned, maximum


def load_workbook(path, data_only=True):
    from openpyxl import load_workbook as _load

    return _load(path, data_only=data_only)


def needs_formulas(key_wb):
    """True if any annotation in the key might use a formula-based rule kind."""
    for ws in key_wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                c = cell.comment
                if c is not None and c.text and re.search(r"expression|computed|reference|result|boolean", c.text):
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

    total_earned = 0.0
    total_max = 0.0
    try:
        for name, threshold in sheet_names:
            earned, maximum = grade_sheet(
                name, key_wb, sub_wb, reporter, report, key_fwb, sub_fwb, threshold
            )
            total_earned += earned
            total_max += maximum
        if report.sections:
            report.line("")
        report.line(f"Total: {format_number(total_earned)} / {format_number(total_max)}")
    except OSError as exc:
        raise FatalError(f"cannot write report file '{args.report_file}': {exc.strerror or exc}")
    finally:
        if report_fh is not None:
            try:
                report_fh.close()
            except OSError:
                pass

    print(f"Assignment Score: {format_number(total_earned)} / {format_number(total_max)}")
    if args.score_file:
        with open(args.score_file, "w", encoding="utf-8") as fh:
            fh.write(format_number(total_earned) + "\n")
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
