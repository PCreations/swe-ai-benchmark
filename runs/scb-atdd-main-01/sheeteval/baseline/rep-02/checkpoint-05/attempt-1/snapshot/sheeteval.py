#!/usr/bin/env python3
"""sheeteval: grade a submission workbook against an annotated answer key."""
import argparse
import os
import re
import sys
import traceback

import yaml
import openpyxl

import formula_engine as fe
from openpyxl.utils.cell import column_index_from_string

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
FLAGS_HEADER = "flags"
SUPPORTED_KINDS = ("literal", "expression", "computed", "reference", "reference_expr",
                   "result", "boolean")

COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")


class FatalError(Exception):
    pass


class Context:
    def __init__(self, log=False, quiet=False):
        self.log_enabled = log
        self.quiet = quiet

    def warn(self, msg):
        if not self.quiet:
            sys.stderr.write("Warning: %s\n" % msg)

    def log(self, msg):
        if self.log_enabled:
            sys.stderr.write("LOG %s\n" % msg)


class Report:
    def __init__(self, detailed=False):
        self.detailed = detailed
        self.lines = []

    def emit(self, line):
        self.lines.append(line)
        if self.detailed:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()


def format_number(value):
    value = round(float(value), 2)
    if value == 0:
        return "0"
    if value == int(value):
        return str(int(value))
    text = ("%.2f" % value).rstrip("0").rstrip(".")
    return text


def header_column(ws, candidates, case_sensitive=True):
    """Return the 1-based index of the leftmost header matching candidates."""
    for idx, cell in enumerate(next(ws.iter_rows(min_row=1, max_row=1), ()), 1):
        val = cell.value
        if not isinstance(val, str):
            continue
        text = val.strip()
        if case_sensitive:
            if text in candidates:
                return idx
        elif text.lower() in [c.lower() for c in candidates]:
            return idx
    return None


def find_header(ws, candidates):
    col = header_column(ws, candidates, case_sensitive=True)
    if col is None:
        col = header_column(ws, candidates, case_sensitive=False)
    return col


def column_values(ws, col):
    for row in range(2, (ws.max_row or 1) + 1):
        yield row, ws.cell(row=row, column=col).value


def parse_coordinate(value):
    if not isinstance(value, str):
        raise ValueError("Invalid cell coordinate: %r" % (value,))
    m = COORD_RE.match(value.strip())
    if not m:
        raise ValueError("Invalid cell coordinate: %r" % (value,))
    col_letters, row_text = m.group(1).upper(), m.group(2)
    col = column_index_from_string(col_letters)
    row = int(row_text)
    if col < 1 or col > 16384 or row < 1 or row > 1048576:
        raise ValueError("Invalid cell coordinate: %r" % (value,))
    return "%s%d" % (col_letters, row)


def _rule_from_yaml(text):
    try:
        data = yaml.safe_load(text)
    except Exception:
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
    if kind is None or isinstance(points, bool) or not isinstance(points, (int, float)):
        return None
    alternates = data.get("alternates")
    if alternates is None:
        alternates = rule.get("alternates")
    return {"kind": kind, "points": points,
            "tolerance": rule.get("tolerance"), "has_tolerance": "tolerance" in rule,
            "mode": rule.get("mode"), "has_mode": "mode" in rule,
            "alternates": alternates,
            "depends": rule.get("depends"),
            "target": rule.get("target")}


def parse_annotation(text):
    if not isinstance(text, str) or not text.strip():
        return None
    rule = _rule_from_yaml(text)
    if rule is not None:
        return rule
    # Excel notes often carry an "Author:" prefix line; try dropping leading lines.
    lines = text.splitlines()
    for i in range(1, min(len(lines), 5)):
        rule = _rule_from_yaml("\n".join(lines[i:]))
        if rule is not None:
            return rule
    return None


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def values_equal(a, b, tolerance=None):
    if tolerance is not None and is_number(a) and is_number(b):
        return abs(float(a) - float(b)) <= tolerance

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

    if category(a) != category(b):
        return False
    return a == b


def load_workbook(path, data_only=True):
    try:
        return openpyxl.load_workbook(path, data_only=data_only)
    except Exception as exc:
        raise FatalError("could not read workbook '%s': %s" % (path, exc))


FLAG_CHARS = set("FCM")


def parse_flags(ctx, sheet_name, rule_id, flags):
    """Return (fatal, concealed, manual)."""
    if flags is None:
        return False, False, False
    text = str(flags).strip()
    if not text:
        return False, False, False
    if text.lower() == "manual":
        return False, False, True
    upper = text.upper()
    bad = sorted(set(ch for ch in upper if ch not in FLAG_CHARS and not ch.isspace()))
    if bad:
        ctx.warn("%s.%s: unrecognized flag character(s) '%s' in flags '%s'; ignoring"
                 % (sheet_name, rule_id, "".join(bad), text))
    return "F" in upper, "C" in upper, "M" in upper


def check_depends(ctx, sheet_name, rule_id, depends, outcomes):
    """Return the first unmet dependency cell, or None if all are satisfied."""
    if depends is None:
        return None
    if not isinstance(depends, (list, tuple)):
        depends = [depends]
    for dep in depends:
        try:
            dep_coord = parse_coordinate(dep)
        except ValueError:
            ctx.warn("%s.%s: dependency %r does not reference a cell on sheet '%s'; "
                     "treating as unmet" % (sheet_name, rule_id, dep, sheet_name))
            return str(dep).strip()
        if outcomes.get(dep_coord) is not True:
            return dep_coord
    return None


def parse_threshold(ctx, sheet_name, raw_min, raw_msg):
    """Return (min_score, message) or None."""
    if raw_min is None or (isinstance(raw_min, str) and not raw_min.strip()):
        return None
    value = None
    if isinstance(raw_min, bool):
        value = None
    elif isinstance(raw_min, (int, float)):
        value = float(raw_min)
    else:
        try:
            value = float(str(raw_min).strip())
        except ValueError:
            value = None
        if value is not None and (value != value or value in (float("inf"), float("-inf"))):
            value = None
    if value is None:
        ctx.warn("sheet '%s': non-numeric min-score %r; ignoring threshold"
                 % (sheet_name, raw_min))
        return None
    message = "Minimum score not met."
    if raw_msg is not None:
        text = format_number(raw_msg) if is_number(raw_msg) else str(raw_msg).strip()
        if text:
            message = text
    return value, message


def grade_sheet(ctx, report, key_wb, sub_wb, sheet_name, key_fwb=None, sub_fwb=None,
                threshold=None):
    earned = 0.0
    maximum = 0.0
    checklist_name = "%s_Checklist" % sheet_name
    if checklist_name not in key_wb.sheetnames:
        ctx.warn("missing checklist sheet '%s'; skipping sheet '%s'"
                 % (checklist_name, sheet_name))
        return earned, maximum

    checklist = key_wb[checklist_name]
    id_col = find_header(checklist, CHECKLIST_HEADERS)
    if id_col is None:
        ctx.warn("checklist sheet '%s' has no cell-reference column; skipping sheet '%s'"
                 % (checklist_name, sheet_name))
        return earned, maximum
    flags_col = find_header(checklist, (FLAGS_HEADER,))
    report.emit("Sheet '%s':" % sheet_name)

    key_ws = key_wb[sheet_name] if sheet_name in key_wb.sheetnames else None
    sub_ws = sub_wb[sheet_name] if sheet_name in sub_wb.sheetnames else None
    if key_ws is None:
        ctx.warn("answer key has no sheet '%s'" % sheet_name)
    if sub_ws is None:
        ctx.warn("submission has no sheet '%s'" % sheet_name)

    key_fws = key_fwb[sheet_name] if key_fwb is not None and key_ws is not None else None
    sub_fws = sub_fwb[sheet_name] if sub_fwb is not None and sub_ws is not None else None
    key_eval = fe.Evaluator(key_fwb, key_wb) if key_fws is not None else None
    sub_eval = fe.Evaluator(sub_fwb, sub_wb) if sub_fws is not None else None

    # Rule lines are deferred when a threshold is configured.
    deferred = threshold is not None
    rule_lines = []

    def emit_rule(line):
        if deferred:
            rule_lines.append(line)
        else:
            report.emit(line)

    outcomes = {}  # coord -> outcome of the latest earlier fully-evaluated rule
    halted = False

    for row, raw_id in column_values(checklist, id_col):
        if raw_id is None or (isinstance(raw_id, str) and not raw_id.strip()):
            continue
        coord = parse_coordinate(raw_id)
        rule_id = raw_id.strip()

        flags = checklist.cell(row=row, column=flags_col).value if flags_col else None
        fatal, concealed, manual = parse_flags(ctx, sheet_name, rule_id, flags)
        if manual:
            continue
        shown = "[concealed]" if concealed else coord

        key_cell = key_ws[coord] if key_ws is not None else None
        comment = key_cell.comment if key_cell is not None else None
        rule = parse_annotation(comment.text if comment is not None else None)
        if rule is None:
            ctx.warn("%s.%s: missing or unparseable rule annotation; skipping"
                     % (sheet_name, rule_id))
            continue

        kind = rule["kind"]
        kind_norm = str(kind).strip().lower()
        if kind_norm not in SUPPORTED_KINDS:
            ctx.warn("%s.%s: unknown rule kind '%s'; skipping"
                     % (sheet_name, rule_id, kind))
            continue

        points = abs(float(rule["points"]))

        if kind_norm == "result" and (rule["target"] is None or
                                      (isinstance(rule["target"], str)
                                       and not rule["target"].strip())):
            ctx.warn("%s.%s: 'result' rule has no rule.target; skipping"
                     % (sheet_name, rule_id))
            continue

        if halted:
            maximum += points
            ctx.log("%s.%s: %s SKIPPED" % (sheet_name, rule_id, kind_norm))
            emit_rule("  [SKIPPED] %s %s: 0 / %s"
                      % (rule_id, shown, format_number(points)))
            continue

        unmet = check_depends(ctx, sheet_name, rule_id, rule["depends"], outcomes)
        if unmet is not None:
            maximum += points
            ctx.log("%s.%s: %s PREREQ (requires %s)"
                    % (sheet_name, rule_id, kind_norm, unmet))
            emit_rule("  [PREREQ] %s %s: 0 / %s (requires %s)"
                      % (rule_id, shown, format_number(points), unmet))
            outcomes[coord] = False
            continue

        tolerance = None
        if rule["has_tolerance"] and rule["tolerance"] is not None:
            tol = rule["tolerance"]
            if not is_number(tol):
                ctx.warn("%s.%s: invalid tolerance %r; ignoring tolerance"
                         % (sheet_name, rule_id, tol))
            elif tol < 0:
                ctx.warn("%s.%s: negative tolerance %s; ignoring tolerance"
                         % (sheet_name, rule_id, tol))
            else:
                tolerance = float(tol)

        mode = "award"
        if rule["has_mode"]:
            raw_mode = rule["mode"]
            mode_norm = str(raw_mode).strip().lower() if raw_mode is not None else ""
            if mode_norm in ("award", "penalty"):
                mode = mode_norm
            else:
                ctx.warn("%s.%s: unrecognized rule mode '%s'; defaulting to 'award'"
                         % (sheet_name, rule_id, raw_mode))

        if mode == "award":
            maximum += points

        def alternate_coords():
            alternates = rule["alternates"]
            if alternates is None:
                return
            if not isinstance(alternates, list):
                alternates = [alternates]
            for alt in alternates:
                try:
                    alt_coord = parse_coordinate(alt)
                except ValueError:
                    ctx.warn("%s.%s: alternate cell reference %r could not be "
                             "found or resolved; skipping alternate"
                             % (sheet_name, rule_id, alt))
                    continue
                yield alt_coord

        eval_failed = False
        if kind_norm == "literal":
            expected = key_cell.value
            actual = sub_ws[coord].value if sub_ws is not None else None
            correct = values_equal(expected, actual, tolerance)
            if not correct:
                for alt_coord in alternate_coords():
                    alt_value = key_ws[alt_coord].value if key_ws is not None else None
                    if values_equal(alt_value, actual, tolerance):
                        correct = True
                        break
        elif kind_norm == "expression":
            correct, eval_failed = grade_expression(
                ctx, sheet_name, rule_id, coord, key_fws, sub_fws, alternate_coords)
        elif kind_norm in ("reference", "reference_expr"):
            correct, eval_failed = grade_reference(
                ctx, sheet_name, rule_id, coord, key_fws, sub_ws, sub_fws, sub_eval,
                tolerance, alternate_coords, kind_norm == "reference_expr")
        elif kind_norm == "result":
            correct, eval_failed = grade_result(
                ctx, sheet_name, rule_id, coord, rule["target"], key_ws, key_eval,
                sub_ws, sub_fws, sub_eval, tolerance, alternate_coords)
        elif kind_norm == "boolean":
            correct, eval_failed = grade_boolean(
                ctx, sheet_name, rule_id, coord, sub_ws, sub_fws, sub_eval)
        else:
            correct, eval_failed = grade_computed(
                ctx, sheet_name, rule_id, coord, key_ws, key_fws, sub_fws,
                key_eval, sub_eval, tolerance, alternate_coords)

        if eval_failed:
            correct = False
            rule_earned = 0.0
        elif mode == "award":
            rule_earned = points if correct else 0.0
        else:
            rule_earned = 0.0 if correct else -points
        earned += rule_earned
        outcomes[coord] = bool(correct)
        ctx.log("%s.%s: %s %s" % (sheet_name, rule_id, kind_norm,
                                  "CORRECT" if correct else "INCORRECT"))
        emit_rule("  [%s] %s %s: %s / %s"
                  % ("CORRECT" if correct else "INCORRECT", rule_id, shown,
                     format_number(rule_earned), format_number(points)))
        if fatal and not correct:
            halted = True

    if threshold is not None:
        min_score, message = threshold
        if earned < min_score:
            earned = 0.0
            report.emit("  %s" % message)
        else:
            for line in rule_lines:
                report.emit(line)
    report.emit("Sheet '%s': %s / %s"
                % (sheet_name, format_number(earned), format_number(maximum)))
    report.emit("")
    return earned, maximum


def _formula_at(fws, coord):
    if fws is None:
        return None
    return fe.formula_text(fws[coord])


def _warn_formula_error(ctx, sheet_name, rule_id, coord, exc):
    where = exc.cell or "%s!%s" % (sheet_name, coord)
    if exc.kind == "unsupported":
        ctx.warn("%s.%s: unsupported function '%s' in formula at cell %s; scoring 0"
                 % (sheet_name, rule_id, exc.name, where))
    elif exc.kind == "circular":
        ctx.warn("%s.%s: circular reference detected in formula at cell %s (%s); "
                 "scoring 0" % (sheet_name, rule_id, where, exc))
    else:
        ctx.warn("%s.%s: malformed formula at cell %s (%s); scoring 0"
                 % (sheet_name, rule_id, where, exc))


def grade_expression(ctx, sheet_name, rule_id, coord, key_fws, sub_fws, alternate_coords):
    """Return (correct, eval_failed)."""
    expected = _formula_at(key_fws, coord)
    if expected is None:
        ctx.warn("%s.%s: answer key cell %s has no formula for 'expression' rule; "
                 "scoring 0" % (sheet_name, rule_id, coord))
        return False, True
    actual = _formula_at(sub_fws, coord)
    if actual is None:
        return False, False
    actual_norm = fe.normalize_formula(actual)
    if fe.normalize_formula(expected) == actual_norm:
        return True, False
    for alt_coord in alternate_coords():
        alt = _formula_at(key_fws, alt_coord)
        if alt is not None and fe.normalize_formula(alt) == actual_norm:
            return True, False
    return False, False


def _key_value(key_ws, key_eval, sheet_name, alt_coord):
    value = key_ws[alt_coord].value if key_ws is not None else None
    if value is None and key_eval is not None:
        if fe.formula_text(key_eval.formula_wb[sheet_name][alt_coord]) is not None:
            try:
                value = key_eval.evaluate_cell(sheet_name, alt_coord)
            except (fe.FormulaError, fe.ValueErr, RecursionError):
                value = None
    return value


def _computed_match(expected, actual, tolerance):
    if is_number(expected) and is_number(actual):
        diff = abs(float(expected) - float(actual))
        if tolerance is not None:
            return diff <= tolerance + 1e-12
        return diff <= 1e-9 * max(1.0, abs(float(expected)))
    if isinstance(expected, bool) and is_number(actual):
        return float(expected) == float(actual)
    if isinstance(expected, str) and isinstance(actual, str):
        return expected == actual
    return values_equal(expected, actual, tolerance)


def grade_computed(ctx, sheet_name, rule_id, coord, key_ws, key_fws, sub_fws,
                   key_eval, sub_eval, tolerance, alternate_coords):
    """Return (correct, eval_failed)."""
    formula = _formula_at(sub_fws, coord)
    if formula is None:
        return False, False
    try:
        actual = sub_eval.evaluate_cell(sheet_name, coord)
    except fe.FormulaError as exc:
        _warn_formula_error(ctx, sheet_name, rule_id, coord, exc)
        return False, True
    except RecursionError:
        ctx.warn("%s.%s: formula at cell %s is nested too deeply; scoring 0"
                 % (sheet_name, rule_id, coord))
        return False, True
    except fe.ValueErr:
        return False, False
    if isinstance(actual, fe.RangeVal):
        if len(actual.values) != 1:
            return False, False
        actual = actual.values[0]
    if actual is None:
        actual = 0.0
    expected = _key_value(key_ws, key_eval, sheet_name, coord)
    if _computed_match(expected, actual, tolerance):
        return True, False
    for alt_coord in alternate_coords():
        alt_value = _key_value(key_ws, key_eval, sheet_name, alt_coord)
        if _computed_match(alt_value, actual, tolerance):
            return True, False
    return False, False


def _eval_submission_cell(ctx, sheet_name, rule_id, coord, sub_ws, sub_fws, sub_eval):
    """Return (value, failed). Formula cells are evaluated; plain cells give their value.

    A spreadsheet error value is returned as the tuple ("#ERR", text)."""
    if sub_ws is None:
        return None, False
    formula = _formula_at(sub_fws, coord)
    if formula is None or sub_eval is None:
        return sub_ws[coord].value, False
    try:
        value = sub_eval.evaluate_cell(sheet_name, coord)
    except fe.FormulaError as exc:
        _warn_formula_error(ctx, sheet_name, rule_id, coord, exc)
        return None, True
    except RecursionError:
        ctx.warn("%s.%s: formula at cell %s is nested too deeply; scoring 0"
                 % (sheet_name, rule_id, coord))
        return None, True
    except fe.ValueErr as exc:
        return ("#ERR", str(exc)), False
    if isinstance(value, fe.RangeVal):
        value = value.values[0] if len(value.values) == 1 else ("#ERR", "#VALUE!")
    return value, False


def grade_reference(ctx, sheet_name, rule_id, coord, key_fws, sub_ws, sub_fws, sub_eval,
                    tolerance, alternate_coords, require_formula):
    """Return (correct, eval_failed)."""
    kind_name = "reference_expr" if require_formula else "reference"
    primary = _formula_at(key_fws, coord)
    if primary is None:
        ctx.warn("%s.%s: answer key cell %s has no formula for '%s' rule; scoring 0"
                 % (sheet_name, rule_id, coord, kind_name))
        return False, True
    if sub_ws is None or sub_eval is None:
        return False, False
    if require_formula and _formula_at(sub_fws, coord) is None:
        return False, False
    actual, failed = _eval_submission_cell(ctx, sheet_name, rule_id, coord,
                                           sub_ws, sub_fws, sub_eval)
    if failed:
        return False, True
    if isinstance(actual, tuple):
        return False, False
    if actual is None:
        actual = 0.0

    from openpyxl.utils.cell import coordinate_from_string
    col_l, row = coordinate_from_string(coord)
    self_key = (sheet_name, column_index_from_string(col_l), row)

    def evaluate(formula):
        # The key formula is evaluated "in place" of the graded cell, so a
        # reference back to the graded cell is circular.
        sub_eval.cache.clear()
        sub_eval.stack.append(self_key)
        try:
            value = sub_eval.evaluate(formula, sheet_name, coord)
        finally:
            sub_eval.stack.pop()
            sub_eval.cache.clear()
        if isinstance(value, fe.RangeVal):
            if len(value.values) != 1:
                raise fe.ValueErr("#VALUE!")
            value = value.values[0]
        return 0.0 if value is None else value

    def candidates():
        yield primary
        for alt_coord in alternate_coords():
            alt = _formula_at(key_fws, alt_coord)
            if alt is None:
                ctx.warn("%s.%s: alternate cell %s has no formula; skipping alternate"
                         % (sheet_name, rule_id, alt_coord))
                continue
            yield alt

    for formula in candidates():
        try:
            expected = evaluate(formula)
        except fe.FormulaError as exc:
            _warn_formula_error(ctx, sheet_name, rule_id, coord, exc)
            return False, True
        except RecursionError:
            ctx.warn("%s.%s: formula at cell %s is nested too deeply; scoring 0"
                     % (sheet_name, rule_id, coord))
            return False, True
        except fe.ValueErr:
            continue
        if _computed_match(expected, actual, tolerance):
            return True, False
    return False, False


def _result_match(expected, actual, tolerance):
    if is_number(expected) and is_number(actual):
        diff = abs(float(expected) - float(actual))
        if tolerance is not None:
            return diff <= tolerance + 1e-12
        return diff <= 1e-9 * max(1.0, abs(float(expected)))
    return values_equal(expected, actual, None)


def grade_result(ctx, sheet_name, rule_id, coord, target, key_ws, key_eval,
                 sub_ws, sub_fws, sub_eval, tolerance, alternate_coords):
    """Return (correct, eval_failed)."""
    try:
        target_coord = parse_coordinate(target)
    except ValueError:
        target_coord = None
    if target_coord is not None and key_ws is not None:
        from openpyxl.utils.cell import coordinate_from_string
        col_l, row = coordinate_from_string(target_coord)
        if (row > (key_ws.max_row or 0)
                or column_index_from_string(col_l) > (key_ws.max_column or 0)):
            target_coord = None
    if target_coord is None or key_ws is None:
        ctx.warn("%s.%s: rule.target %r does not reference a cell in the answer key; "
                 "scoring 0" % (sheet_name, rule_id, target))
        return False, True
    actual, failed = _eval_submission_cell(ctx, sheet_name, rule_id, coord,
                                           sub_ws, sub_fws, sub_eval)
    if failed:
        return False, True
    if isinstance(actual, tuple):
        return False, False
    if _result_match(_key_value(key_ws, key_eval, sheet_name, target_coord),
                     actual, tolerance):
        return True, False
    for alt_coord in alternate_coords():
        if _result_match(_key_value(key_ws, key_eval, sheet_name, alt_coord),
                         actual, tolerance):
            return True, False
    return False, False


def is_truthy(value):
    if isinstance(value, bool):
        return value
    if is_number(value):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes")
    return False


def grade_boolean(ctx, sheet_name, rule_id, coord, sub_ws, sub_fws, sub_eval):
    """Return (correct, eval_failed)."""
    value = sub_ws[coord].value if sub_ws is not None else None
    if value is None and _formula_at(sub_fws, coord) is not None:
        value, failed = _eval_submission_cell(ctx, sheet_name, rule_id, coord,
                                              sub_ws, sub_fws, sub_eval)
        if failed:
            return False, True
    return is_truthy(value), False


def run(args, ctx):
    for path in (args.answer_key, args.submission):
        if not os.path.isfile(path):
            raise FatalError("file not found: %s" % path)

    key_wb = load_workbook(args.answer_key)
    sub_wb = load_workbook(args.submission)
    key_fwb = load_workbook(args.answer_key, data_only=False)
    sub_fwb = load_workbook(args.submission, data_only=False)

    if MANIFEST_SHEET not in key_wb.sheetnames:
        raise FatalError("answer key has no '%s' worksheet" % MANIFEST_SHEET)
    manifest = key_wb[MANIFEST_SHEET]
    name_col = header_column(manifest, MANIFEST_HEADERS, case_sensitive=True)

    report = Report(detailed=args.detailed)
    total_earned = 0.0
    total_max = 0.0
    if name_col is None:
        ctx.warn("'%s' has no sheet-name column (name/sheet/tab)" % MANIFEST_SHEET)
    else:
        min_col = find_header(manifest, ("min-score",))
        msg_col = find_header(manifest, ("threshold-message",))
        for row, value in column_values(manifest, name_col):
            if value is None:
                continue
            name = str(value).strip()
            if not name:
                continue
            threshold = None
            if min_col is not None:
                raw_min = manifest.cell(row=row, column=min_col).value
                raw_msg = manifest.cell(row=row, column=msg_col).value if msg_col else None
                threshold = parse_threshold(ctx, name, raw_min, raw_msg)
            earned, maximum = grade_sheet(ctx, report, key_wb, sub_wb, name, key_fwb,
                                          sub_fwb, threshold)
            total_earned += earned
            total_max += maximum

    report.emit("Total: %s / %s"
                % (format_number(total_earned), format_number(total_max)))
    sys.stdout.write("Assignment Score: %s / %s\n"
                     % (format_number(total_earned), format_number(total_max)))
    sys.stdout.flush()
    if args.report_file:
        try:
            with open(args.report_file, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("".join(line + "\n" for line in report.lines))
        except OSError as exc:
            raise FatalError("could not write report file '%s': %s"
                             % (args.report_file, exc))
    if args.score_file:
        try:
            with open(args.score_file, "w", encoding="utf-8") as fh:
                fh.write(format_number(total_earned) + "\n")
        except OSError as exc:
            raise FatalError("could not write score file '%s': %s"
                             % (args.score_file, exc))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sheeteval",
                                     description="Grade a spreadsheet submission.")
    parser.add_argument("answer_key")
    parser.add_argument("submission")
    parser.add_argument("--score-file", dest="score_file")
    parser.add_argument("--report-file", dest="report_file")
    parser.add_argument("--detailed", action="store_true")
    parser.add_argument("--debug", "-d", action="store_true")
    parser.add_argument("--log", "-l", action="store_true")
    parser.add_argument("--quiet-warnings", dest="quiet_warnings", action="store_true")
    args = parser.parse_args(argv)
    ctx = Context(log=args.log, quiet=args.quiet_warnings)
    try:
        return run(args, ctx)
    except FatalError as exc:
        if args.debug:
            traceback.print_exc()
        else:
            sys.stderr.write("Error: %s\n" % exc)
        return 1
    except Exception as exc:
        if args.debug:
            traceback.print_exc()
        else:
            sys.stderr.write("Error: %s\n" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
