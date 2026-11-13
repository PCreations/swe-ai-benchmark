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
                   "result", "boolean", "scenario")
CHECK_NAME_HEADER = "check-name"
EXPECTED_OUTCOME_HEADER = "expected-outcome"
FAIL_MESSAGE_HEADER = "fail-message"
EXPECTED_POINTS_HEADER = "expected-points"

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
    scenarios = data.get("scenarios")
    if scenarios is None:
        scenarios = rule.get("scenarios")
    fail_template = data.get("fail-template")
    if fail_template is None:
        fail_template = rule.get("fail-template")
    return {"kind": kind, "points": points,
            "scenarios": scenarios, "fail_template": fail_template,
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


PLACEHOLDER_RE = re.compile(
    r"\$(expected|actual)(?![A-Za-z0-9_])"
    r"|\$(?:('[^']+'|[A-Za-z_][A-Za-z0-9_.]*)!)?\$?([A-Za-z]{1,3})\$?([0-9]+)(?![A-Za-z0-9_])")


def render_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if is_number(value):
        return format_number(value)
    if isinstance(value, tuple):
        return str(value[1])
    return str(value)


def _quiet_cell_value(sub_ws, sub_fws, sub_eval, sheet_name, coord):
    """Value of a submission cell, evaluating formulas; never warns."""
    if sub_ws is None:
        return None
    value = sub_ws[coord].value
    if value is None and sub_eval is not None and _formula_at(sub_fws, coord) is not None:
        try:
            value = sub_eval.evaluate_cell(sheet_name, coord)
        except fe.ValueErr as exc:
            return ("#ERR", str(exc))
        except (fe.FormulaError, RecursionError):
            return None
        if isinstance(value, fe.RangeVal):
            value = value.values[0] if len(value.values) == 1 else ("#ERR", "#VALUE!")
    return value


def render_template(ctx, template, sheet_name, rule_id, sub_wb, sub_fwb, sub_eval,
                    expected, actual):
    def lookup(match):
        if match.group(1) == "expected":
            return render_value(expected)
        if match.group(1) == "actual":
            return render_value(actual)
        raw_sheet = match.group(2)
        target_sheet = sheet_name
        if raw_sheet is not None:
            target_sheet = raw_sheet[1:-1] if raw_sheet.startswith("'") else raw_sheet
        coord = "%s%s" % (match.group(3).upper(), match.group(4))
        resolved = None
        if sub_wb is not None:
            for sn in sub_wb.sheetnames:
                if sn == target_sheet:
                    resolved = sn
                    break
            if resolved is None:
                for sn in sub_wb.sheetnames:
                    if sn.lower() == target_sheet.lower():
                        resolved = sn
                        break
        value = None
        exists = False
        if resolved is not None:
            try:
                coord = parse_coordinate(coord)
                from openpyxl.utils.cell import coordinate_from_string
                col_l, row = coordinate_from_string(coord)
                ws = sub_wb[resolved]
                if (row <= (ws.max_row or 0)
                        and column_index_from_string(col_l) <= (ws.max_column or 0)):
                    fws = sub_fwb[resolved] if sub_fwb is not None else None
                    has_formula = _formula_at(fws, coord) is not None
                    value = _quiet_cell_value(ws, fws, sub_eval, resolved, coord)
                    exists = value is not None or has_formula
            except ValueError:
                exists = False
        if not exists:
            ctx.warn("%s.%s: placeholder '%s' references a cell that does not exist in "
                     "the submission; substituting empty string"
                     % (sheet_name, rule_id, match.group(0)))
            return ""
        return render_value(value)

    return PLACEHOLDER_RE.sub(lookup, str(template))


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def read_check_meta(ctx, checklist, row, cols, sheet_name, rule_id, coord, check_mode):
    name_col, outcome_col, msg_col, points_col = cols
    meta = {"name": "%s.%s" % (sheet_name, coord), "expect_fail": False,
            "expected_points": None, "fail_message": None}
    if name_col:
        raw = checklist.cell(row=row, column=name_col).value
        if not _blank(raw):
            meta["name"] = render_value(raw).strip()
    if msg_col:
        raw = checklist.cell(row=row, column=msg_col).value
        if not _blank(raw):
            meta["fail_message"] = render_value(raw).strip()
    if not check_mode:
        return meta
    if outcome_col:
        raw = checklist.cell(row=row, column=outcome_col).value
        if not _blank(raw):
            text = str(raw).strip().lower()
            if text == "fail":
                meta["expect_fail"] = True
            elif text != "pass":
                ctx.warn("%s.%s: unrecognized expected-outcome '%s'; defaulting to 'pass'"
                         % (sheet_name, rule_id, str(raw).strip()))
    if points_col:
        raw = checklist.cell(row=row, column=points_col).value
        if not _blank(raw):
            value = None
            if is_number(raw):
                value = float(raw)
            elif isinstance(raw, str):
                try:
                    value = float(raw.strip())
                except ValueError:
                    value = None
                if value is not None and (value != value
                                          or value in (float("inf"), float("-inf"))):
                    value = None
            if value is None:
                ctx.warn("%s.%s: non-numeric expected-points %r; ignoring expected-points"
                         % (sheet_name, rule_id, raw))
            else:
                meta["expected_points"] = value
    return meta


def parse_scenario_cases(ctx, sheet_name, rule_id, scenarios):
    """Return a list of (case_name, case_dict) for valid cases, in definition order."""
    items = []
    if isinstance(scenarios, dict):
        items = list(scenarios.items())
    elif isinstance(scenarios, list):
        for idx, case in enumerate(scenarios, 1):
            name = case.get("name", idx) if isinstance(case, dict) else idx
            items.append((name, case))
    elif scenarios is not None:
        ctx.warn("%s.%s: 'scenarios' must be a mapping; ignoring" % (sheet_name, rule_id))
    else:
        ctx.warn("%s.%s: 'scenario' rule has no scenarios" % (sheet_name, rule_id))
    cases = []
    for name, case in items:
        name = render_value(name)
        if (not isinstance(case, dict) or "input" not in case or "output" not in case):
            ctx.warn("%s.%s: scenario case '%s' is missing 'input' or 'output'; "
                     "skipping case" % (sheet_name, rule_id, name))
            continue
        cases.append((name, case))
    return cases


def grade_scenario_case(ctx, sheet_name, rule_id, coord, sub_fws, sub_eval, case_name,
                        case, tolerance):
    """Return (correct, actual)."""
    if sub_fws is None or sub_eval is None or _formula_at(sub_fws, coord) is None:
        return False, None
    case_tol = tolerance
    if "tolerance" in case and case["tolerance"] is not None:
        tol = case["tolerance"]
        if not is_number(tol) or tol < 0:
            ctx.warn("%s.%s: scenario case '%s' has invalid tolerance %r; ignoring"
                     % (sheet_name, rule_id, case_name, tol))
        else:
            case_tol = float(tol)
    overrides = {}
    inputs = case["input"]
    if isinstance(inputs, dict):
        from openpyxl.utils.cell import coordinate_from_string
        for ref, value in inputs.items():
            ref_text = str(ref).strip()
            ref_sheet = None
            if "!" in ref_text:
                ref_sheet, ref_text = ref_text.rsplit("!", 1)
                ref_sheet = ref_sheet.strip()
                if ref_sheet.startswith("'") and ref_sheet.endswith("'"):
                    ref_sheet = ref_sheet[1:-1]
            try:
                ref_coord = parse_coordinate(ref_text)
                target = sub_eval._sheet(ref_sheet, sheet_name)
            except (ValueError, fe.ValueErr):
                ctx.warn("%s.%s: scenario case '%s' input %r is not a valid cell "
                         "reference; ignoring" % (sheet_name, rule_id, case_name, ref))
                continue
            col_l, row = coordinate_from_string(ref_coord)
            overrides[(target, column_index_from_string(col_l), row)] = value
    elif inputs is not None:
        ctx.warn("%s.%s: scenario case '%s' input is not a mapping; ignoring"
                 % (sheet_name, rule_id, case_name))
    sub_eval.cache.clear()
    sub_eval.overrides = overrides
    try:
        actual = sub_eval.evaluate_cell(sheet_name, coord)
    except fe.FormulaError as exc:
        _warn_formula_error(ctx, sheet_name, rule_id, coord, exc)
        return False, None
    except RecursionError:
        ctx.warn("%s.%s: formula at cell %s is nested too deeply; scoring 0"
                 % (sheet_name, rule_id, coord))
        return False, None
    except fe.ValueErr as exc:
        return False, ("#ERR", str(exc))
    finally:
        sub_eval.overrides = {}
        sub_eval.cache.clear()
    if isinstance(actual, fe.RangeVal):
        if len(actual.values) != 1:
            return False, ("#ERR", "#VALUE!")
        actual = actual.values[0]
    if actual is None:
        actual = 0.0
    return _computed_match(case["output"], actual, case_tol), actual


def template_values(kind, coord, rule, key_ws, key_fws, key_eval, sub_ws, sub_fws,
                    sub_eval, sheet_name):
    """Return (expected, actual) used for $expected / $actual substitution."""
    if kind == "expression":
        return _formula_at(key_fws, coord), _formula_at(sub_fws, coord)
    actual = _quiet_cell_value(sub_ws, sub_fws, sub_eval, sheet_name, coord)
    if kind == "literal":
        return (key_ws[coord].value if key_ws is not None else None), actual
    if kind == "boolean":
        return True, actual
    if kind == "result":
        try:
            target = parse_coordinate(rule["target"])
        except ValueError:
            return None, actual
        return _key_value(key_ws, key_eval, sheet_name, target), actual
    return _key_value(key_ws, key_eval, sheet_name, coord), actual


def grade_sheet(ctx, report, key_wb, sub_wb, sheet_name, key_fwb=None, sub_fwb=None,
                threshold=None, check_mode=False, html=None):
    """Return (earned, maximum, checks_passed, checks_total)."""
    earned = 0.0
    maximum = 0.0
    checklist_name = "%s_Checklist" % sheet_name
    if checklist_name not in key_wb.sheetnames:
        ctx.warn("missing checklist sheet '%s'; skipping sheet '%s'"
                 % (checklist_name, sheet_name))
        return earned, maximum, 0, 0

    checklist = key_wb[checklist_name]
    id_col = find_header(checklist, CHECKLIST_HEADERS)
    if id_col is None:
        ctx.warn("checklist sheet '%s' has no cell-reference column; skipping sheet '%s'"
                 % (checklist_name, sheet_name))
        return earned, maximum, 0, 0
    flags_col = find_header(checklist, (FLAGS_HEADER,))
    meta_cols = (find_header(checklist, (CHECK_NAME_HEADER,)),
                 find_header(checklist, (EXPECTED_OUTCOME_HEADER,)),
                 find_header(checklist, (FAIL_MESSAGE_HEADER,)),
                 find_header(checklist, (EXPECTED_POINTS_HEADER,)))
    if not check_mode:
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
    # Evaluator used for template placeholders (may reference other sheets).
    tmpl_eval = sub_eval if sub_eval is not None else (
        fe.Evaluator(sub_fwb, sub_wb) if sub_fwb is not None else None)

    # Rule lines are deferred when a threshold is configured.
    deferred = threshold is not None
    rule_lines = []
    check_lines = []
    checks_passed = 0
    checks_total = 0
    html_rows = []
    cur = {"rule_id": "", "coord": "", "concealed": False}

    def html_rule(outcome, rule_earned, possible):
        if check_mode:
            return
        html_rows.append({"rule_id": cur["rule_id"], "coord": cur["coord"],
                          "concealed": cur["concealed"], "outcome": outcome,
                          "earned": format_number(rule_earned),
                          "possible": format_number(possible), "feedback": None})

    def html_feedback(text):
        if not check_mode and html_rows:
            html_rows[-1]["feedback"] = text

    def emit_rule(line):
        if check_mode:
            return
        if deferred:
            rule_lines.append(line)
        else:
            report.emit(line)

    def render(template, rule_id, expected, actual):
        return render_template(ctx, template, sheet_name, rule_id, sub_wb, sub_fwb,
                               tmpl_eval, expected, actual)

    def add_check(meta, name, base_pass, rule_earned, rule_id, feedback):
        """feedback: callable returning (template, expected, actual) or None."""
        nonlocal checks_passed, checks_total
        passed = (not base_pass) if meta["expect_fail"] else base_pass
        if meta["expected_points"] is not None and rule_earned != meta["expected_points"]:
            passed = False
        checks_total += 1
        hrow = {"rule_id": cur["rule_id"], "coord": cur["coord"],
                "concealed": cur["concealed"], "name": name,
                "result": "PASS" if passed else "FAIL", "message": ""}
        html_rows.append(hrow)
        if passed:
            checks_passed += 1
            check_lines.append("PASS: %s" % name)
            return
        check_lines.append("FAIL: %s" % name)
        if meta["fail_message"] is not None:
            _, expected, actual = feedback() or (None, None, None)
            msg = render(meta["fail_message"], rule_id, expected, actual)
            hrow["message"] = msg
            check_lines.append("    Feedback: %s" % msg)
            return
        info = feedback()
        if info is not None and not _blank(info[0]):
            msg = render(info[0], rule_id, info[1], info[2])
            hrow["message"] = msg
            check_lines.append("    Feedback: %s" % msg)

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
        cur.update(rule_id=rule_id, coord=coord, concealed=concealed)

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

        meta = read_check_meta(ctx, checklist, row, meta_cols, sheet_name, rule_id, coord,
                               check_mode)
        fail_template = rule["fail_template"]
        if _blank(fail_template):
            fail_template = None

        cases = None
        if kind_norm == "scenario":
            cases = parse_scenario_cases(ctx, sheet_name, rule_id, rule["scenarios"])

        def case_template(case):
            tmpl = case.get("fail-template")
            return tmpl if not _blank(tmpl) else fail_template

        def rule_feedback(kind_norm=kind_norm, coord=coord, rule=rule,
                          fail_template=fail_template):
            def fn():
                expected, actual = template_values(kind_norm, coord, rule, key_ws, key_fws,
                                                   key_eval, sub_ws, sub_fws, sub_eval,
                                                   sheet_name)
                return fail_template, expected, actual
            return fn

        def record_unevaluated():
            if not check_mode:
                return
            if cases is None:
                add_check(meta, meta["name"], False, 0.0, rule_id, rule_feedback())
            else:
                for case_name, case in cases:
                    add_check(meta, "%s.%s" % (meta["name"], case_name), False, 0.0,
                              rule_id, lambda case=case: (case_template(case),
                                                          case["output"], None))

        if halted:
            maximum += points
            ctx.log("%s.%s: %s SKIPPED" % (sheet_name, rule_id, kind_norm))
            emit_rule("  [SKIPPED] %s %s: 0 / %s"
                      % (rule_id, shown, format_number(points)))
            html_rule("SKIPPED", 0.0, points)
            record_unevaluated()
            continue

        unmet = check_depends(ctx, sheet_name, rule_id, rule["depends"], outcomes)
        if unmet is not None:
            maximum += points
            ctx.log("%s.%s: %s PREREQ (requires %s)"
                    % (sheet_name, rule_id, kind_norm, unmet))
            emit_rule("  [PREREQ] %s %s: 0 / %s (requires %s)"
                      % (rule_id, shown, format_number(points), unmet))
            html_rule("PREREQ", 0.0, points)
            record_unevaluated()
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

        if kind_norm == "scenario":
            case_results = []  # (name, case, correct, actual)
            key_has_formula = _formula_at(key_fws, coord) is not None
            if not key_has_formula:
                ctx.warn("%s.%s: answer key cell %s has no formula for 'scenario' rule; "
                         "scoring 0" % (sheet_name, rule_id, coord))
                case_results = [(n, c, False, None) for n, c in cases]
                eval_failed = True
            else:
                eval_failed = False
                for case_name, case in cases:
                    ok, actual = grade_scenario_case(ctx, sheet_name, rule_id, coord,
                                                     sub_fws, sub_eval, case_name, case,
                                                     tolerance)
                    case_results.append((case_name, case, ok, actual))
            n = len(case_results)
            share = points / n if n else 0.0
            case_earned = []
            for _, _, ok, _ in case_results:
                if eval_failed:
                    case_earned.append(0.0)
                elif mode == "award":
                    case_earned.append(share if ok else 0.0)
                else:
                    case_earned.append(0.0 if ok else -share)
            correct = n > 0 and not eval_failed and all(r[2] for r in case_results)
            if eval_failed or n == 0:
                rule_earned = 0.0
            elif mode == "award":
                rule_earned = points if correct else sum(case_earned)
            else:
                rule_earned = 0.0 if correct else sum(case_earned)
            earned += rule_earned
            outcomes[coord] = bool(correct)
            ctx.log("%s.%s: %s %s" % (sheet_name, rule_id, kind_norm,
                                      "CORRECT" if correct else "INCORRECT"))
            emit_rule("  [%s] %s %s: %s / %s"
                      % ("CORRECT" if correct else "INCORRECT", rule_id, shown,
                         format_number(rule_earned), format_number(points)))
            html_rule("CORRECT" if correct else "INCORRECT", rule_earned, points)
            if not correct and not check_mode:
                failing = [r for r in case_results if not r[2]]
                first = failing[0] if failing else None
                tmpl = fail_template
                if tmpl is None and first is not None:
                    tmpl = case_template(first[1])
                if tmpl is not None:
                    fb = render(tmpl, rule_id,
                                first[1]["output"] if first else None,
                                first[3] if first else None)
                    emit_rule("    Feedback: %s" % fb)
                    html_feedback(fb)
            if check_mode:
                for (case_name, case, ok, actual), ce in zip(case_results, case_earned):
                    add_check(meta, "%s.%s" % (meta["name"], case_name), ok, ce, rule_id,
                              lambda case=case, actual=actual: (case_template(case),
                                                                case["output"], actual))
            if fatal and not correct:
                halted = True
            continue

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
        html_rule("CORRECT" if correct else "INCORRECT", rule_earned, points)
        if not correct and not check_mode and fail_template is not None:
            _, exp_v, act_v = rule_feedback()()
            fb = render(fail_template, rule_id, exp_v, act_v)
            emit_rule("    Feedback: %s" % fb)
            html_feedback(fb)
        if check_mode:
            add_check(meta, meta["name"], bool(correct), rule_earned, rule_id,
                      rule_feedback())
        if fatal and not correct:
            halted = True

    triggered = False
    section = {"name": sheet_name, "rows": html_rows, "threshold": None, "subtotal": ""}
    if html is not None:
        html.append(section)
    if threshold is not None:
        min_score, message = threshold
        if earned < min_score:
            earned = 0.0
            triggered = True
            section["threshold"] = message
            if not check_mode:
                report.emit("  %s" % message)
        elif not check_mode:
            for line in rule_lines:
                report.emit(line)
    if check_mode:
        for line in check_lines:
            report.emit(line)
        if triggered:
            checks_passed = 0
            report.emit(threshold[1])
        report.emit("%s: %d / %d passed" % (sheet_name, checks_passed, checks_total))
        section["subtotal"] = "%s: %d / %d passed" % (sheet_name, checks_passed, checks_total)
        return earned, maximum, checks_passed, checks_total
    report.emit("Sheet '%s': %s / %s"
                % (sheet_name, format_number(earned), format_number(maximum)))
    report.emit("")
    section["subtotal"] = "%s: %s / %s" % (sheet_name, format_number(earned),
                                           format_number(maximum))
    return earned, maximum, checks_passed, checks_total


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

    check_mode = bool(getattr(args, "check_mode", False))
    report = Report(detailed=args.detailed)
    total_earned = 0.0
    total_max = 0.0
    total_passed = 0
    total_checks = 0
    html_sections = []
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
            earned, maximum, passed, checks = grade_sheet(
                ctx, report, key_wb, sub_wb, name, key_fwb, sub_fwb, threshold,
                check_mode, html_sections)
            total_earned += earned
            total_max += maximum
            total_passed += passed
            total_checks += checks

    if check_mode:
        summary = "Total: %d / %d passed" % (total_passed, total_checks)
        report.emit(summary)
        if not args.detailed:
            sys.stdout.write(summary + "\n")
            sys.stdout.flush()
    else:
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
                fh.write((str(total_passed) if check_mode
                          else format_number(total_earned)) + "\n")
        except OSError as exc:
            raise FatalError("could not write score file '%s': %s"
                             % (args.score_file, exc))
    if getattr(args, "html_file", None):
        if check_mode:
            total_text = "Total: %d / %d passed" % (total_passed, total_checks)
        else:
            total_text = "Total: %s / %s" % (format_number(total_earned),
                                             format_number(total_max))
        doc = render_html(html_sections, total_text, check_mode)
        try:
            with open(args.html_file, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(doc)
        except OSError as exc:
            raise FatalError("could not write HTML file '%s': %s" % (args.html_file, exc))
    return 0


def render_html(sections, total_text, check_mode):
    from html import escape

    def cell_html(row):
        if row["concealed"]:
            return ('[concealed]<span class="hint" style="display:none">%s</span>'
                    % escape(row["coord"]))
        return escape(row["coord"])

    out = ["<!DOCTYPE html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
           "<title>sheeteval report</title>", "</head>", "<body>"]
    for sec in sections:
        out.append('<section class="sheet">')
        out.append("<h2>%s</h2>" % escape(sec["name"]))
        if sec["threshold"] is not None:
            out.append('<p class="threshold">%s</p>' % escape(sec["threshold"]))
        else:
            out.append("<table>")
            if check_mode:
                out.append("<tr><th>Rule ID</th><th>Cell</th><th>Check Name</th>"
                           "<th>Result</th><th>Fail Message</th></tr>")
                for row in sec["rows"]:
                    out.append("<tr><td>%s</td><td>%s</td><td>%s</td>"
                               "<td>%s</td><td>%s</td></tr>"
                               % (escape(row["rule_id"]), cell_html(row),
                                  escape(row["name"]), row["result"],
                                  escape(row["message"])))
            else:
                out.append("<tr><th>Rule ID</th><th>Cell</th><th>Outcome</th>"
                           "<th>Earned</th><th>Possible</th></tr>")
                for row in sec["rows"]:
                    out.append("<tr><td>%s</td><td>%s</td><td>%s</td>"
                               "<td>%s</td><td>%s</td></tr>"
                               % (escape(row["rule_id"]), cell_html(row),
                                  row["outcome"], row["earned"], row["possible"]))
                    if row["feedback"] is not None:
                        out.append('<tr class="feedback"><td colspan="5">%s</td></tr>'
                                   % escape(row["feedback"]))
            out.append("</table>")
        out.append('<p class="subtotal">%s</p>' % escape(sec["subtotal"]))
        out.append("</section>")
    out.append('<p class="total">%s</p>' % escape(total_text))
    out.extend(["</body>", "</html>"])
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sheeteval",
                                     description="Grade a spreadsheet submission.")
    parser.add_argument("answer_key")
    parser.add_argument("submission")
    parser.add_argument("--score-file", dest="score_file")
    parser.add_argument("--report-file", dest="report_file")
    parser.add_argument("--html-file", dest="html_file")
    parser.add_argument("--detailed", action="store_true")
    parser.add_argument("--check-mode", "-C", dest="check_mode", action="store_true")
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
