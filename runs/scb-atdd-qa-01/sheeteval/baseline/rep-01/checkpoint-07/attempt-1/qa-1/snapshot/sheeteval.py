#!/usr/bin/env python3
"""sheeteval - grade a submission spreadsheet against an answer-key spreadsheet."""

import argparse
import html as _html
import os
import re
import sys
import traceback
from decimal import Decimal, ROUND_HALF_UP

import formula_engine as fe

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
FLAGS_HEADER = "flags"
MIN_SCORE_HEADER = "min-score"
THRESHOLD_MSG_HEADER = "threshold-message"
DEFAULT_THRESHOLD_MESSAGE = "Minimum score not met."
SUPPORTED_KINDS = ("literal", "expression", "computed", "reference", "reference_expr",
                   "result", "boolean", "scenario")
CHECK_NAME_HEADER = "check-name"
EXPECTED_OUTCOME_HEADER = "expected-outcome"
FAIL_MESSAGE_HEADER = "fail-message"
EXPECTED_POINTS_HEADER = "expected-points"
FORMULA_KINDS = ("expression", "computed", "reference", "reference_expr", "result", "boolean")

_A1_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")


class FatalError(Exception):
    """A user-facing fatal error."""


class Reporter:
    def __init__(self, quiet_warnings=False, log=False):
        self.quiet_warnings = quiet_warnings
        self.log_enabled = log

    def warn(self, msg):
        if not self.quiet_warnings:
            sys.stderr.write("Warning: %s\n" % msg)
            sys.stderr.flush()

    def log(self, msg):
        if self.log_enabled:
            sys.stderr.write("LOG %s\n" % msg)
            sys.stderr.flush()


def format_number(value):
    """Render integers without decimals, others with up to 2 decimals."""
    if isinstance(value, bool):
        value = int(value)
    d = Decimal(repr(float(value))) if not isinstance(value, int) else Decimal(value)
    d = d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if d == d.to_integral_value():
        return str(int(d))
    s = format(d, "f").rstrip("0").rstrip(".")
    if s in ("-0", ""):
        s = "0"
    return s


def parse_coordinate(raw):
    """Validate an A1 reference and return its normalized form."""
    if raw is None:
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    text = str(raw).strip()
    m = _A1_RE.match(text)
    if not m:
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    col, row = m.group(1).upper(), int(m.group(2))
    from openpyxl.utils.cell import column_index_from_string

    if row < 1 or row > 1048576 or column_index_from_string(col) > 16384:
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    return "%s%d" % (col, row)


def find_header_column(ws, candidates):
    """Return the 1-based column index of the leftmost header matching any candidate."""
    if ws.max_row < 1:
        return None
    for row in ws.iter_rows(min_row=1, max_row=1):
        for cell in row:
            v = cell.value
            if isinstance(v, str) and v.strip() in candidates:
                return cell.column
    return None


def is_blank(v):
    return v is None or (isinstance(v, str) and v.strip() == "")


def is_manual(flags):
    return "M" in parse_flags(flags, None, None)


def parse_flags(flags, rule_id, reporter):
    """Return a set of recognized flag letters ('F', 'C', 'M')."""
    result = set()
    if is_blank(flags):
        return result
    if isinstance(flags, bool):
        flags = str(flags)
    text = str(flags).strip()
    unknown = []
    for token in re.split(r"[\s,;|]+", text):
        if not token:
            continue
        if token.lower() == "manual":
            result.add("M")
            continue
        for ch in token:
            up = ch.upper()
            if up in ("F", "C", "M"):
                result.add(up)
            else:
                unknown.append(ch)
    if unknown and reporter is not None:
        reporter.warn("unrecognized flag(s) %r in flags %r for %s; ignoring them"
                      % ("".join(unknown), text, rule_id))
    return result


def parse_depends(raw, sheet_name, rule_id, reporter):
    """Return list of (display, normalized_coord_or_None) for a rule.depends value."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    elif isinstance(raw, str):
        items = [t for t in re.split(r"[,;\s]+", raw) if t]
    else:
        items = [raw]
    deps = []
    for item in items:
        if item is None:
            continue
        text = str(item).strip()
        if not text:
            continue
        ref = text
        if "!" in text:
            sheet_part, ref = text.rsplit("!", 1)
            sheet_part = sheet_part.strip()
            if len(sheet_part) >= 2 and sheet_part[0] == sheet_part[-1] == "'":
                sheet_part = sheet_part[1:-1].replace("''", "'")
            if sheet_part != sheet_name:
                reporter.warn("dependency %r for %s references a cell not on current sheet '%s'; "
                              "treating as unmet" % (text, rule_id, sheet_name))
                deps.append((text, None))
                continue
        try:
            coord = parse_coordinate(ref)
        except ValueError:
            reporter.warn("dependency %r for %s is not a valid cell / not on current sheet '%s'; "
                          "treating as unmet" % (text, rule_id, sheet_name))
            deps.append((text, None))
            continue
        deps.append((coord, coord))
    return deps


def parse_annotation(comment):
    """Return (kind, points) or None if the annotation is unusable."""
    if comment is None:
        return None
    text = comment.text if hasattr(comment, "text") else comment
    if text is None or not str(text).strip():
        return None
    import yaml

    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    data = None
    try:
        data = yaml.safe_load(text)
    except Exception:
        data = None
    rule = _extract_rule(data)
    if rule is None:
        # Excel legacy comments are often prefixed with "Author:" line(s).
        lines = text.split("\n")
        for i in range(1, len(lines)):
            try:
                data = yaml.safe_load("\n".join(lines[i:]))
            except Exception:
                continue
            rule = _extract_rule(data)
            if rule is not None:
                break
    return rule


def _extract_rule(data):
    if not isinstance(data, dict):
        return None
    rule = data.get("rule")
    if not isinstance(rule, dict):
        return None
    if "kind" not in rule or "points" not in rule:
        return None
    kind = rule.get("kind")
    points = rule.get("points")
    if kind is None:
        return None
    if isinstance(points, bool) or not isinstance(points, (int, float)):
        if isinstance(points, str):
            try:
                points = float(points.strip())
            except ValueError:
                return None
        else:
            return None
    if isinstance(points, float) and points != points:  # NaN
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
    return {
        "scenarios": scenarios,
        "fail_template": fail_template,
        "kind": str(kind),
        "points": points,
        "tolerance": rule.get("tolerance"),
        "mode": rule.get("mode"),
        "alternates": alternates,
        "depends": rule.get("depends"),
        "target": rule.get("target"),
    }


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def resolve_tolerance(rule, rule_id, reporter):
    tol = rule["tolerance"]
    if tol is None:
        return None
    if isinstance(tol, str):
        try:
            tol = float(tol.strip())
        except ValueError:
            reporter.warn("invalid tolerance %r for %s; tolerance ignored" % (rule["tolerance"], rule_id))
            return None
    if not is_number(tol) or tol != tol:
        reporter.warn("invalid tolerance %r for %s; tolerance ignored" % (rule["tolerance"], rule_id))
        return None
    if tol < 0:
        reporter.warn("negative tolerance %s for %s; tolerance ignored" % (tol, rule_id))
        return None
    return float(tol)


def resolve_mode(rule, rule_id, reporter):
    mode = rule["mode"]
    if mode is None:
        return "award"
    text = str(mode).strip().lower()
    if text in ("award", "penalty"):
        return text
    reporter.warn("unrecognized rule mode %r for %s; defaulting to 'award'" % (mode, rule_id))
    return "award"


def compare(expected, actual, tolerance):
    if tolerance is not None and is_number(expected) and is_number(actual):
        return abs(float(expected) - float(actual)) <= tolerance
    return values_equal(expected, actual)


def values_equal(a, b):
    """Exact, type-sensitive equality."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    num = (int, float)
    if isinstance(a, num) and isinstance(b, num):
        return a == b
    if type(a) is not type(b):
        return False
    return a == b


def _formula_workbooks(ctx):
    if "key_f" not in ctx:
        ctx["key_f"] = load_workbook(ctx["key_path"], data_only=False)
        ctx["sub_f"] = load_workbook(ctx["sub_path"], data_only=False)
        ctx["key_eval"] = fe.Evaluator(ctx["key_f"])
        ctx["sub_eval"] = fe.Evaluator(ctx["sub_f"])
    return ctx


def _iter_alternates(rule, rule_id, reporter):
    alts = rule["alternates"]
    if alts is None:
        return
    if not isinstance(alts, list):
        alts = [alts]
    for alt in alts:
        try:
            yield parse_coordinate(alt)
        except Exception:
            reporter.warn("alternate cell reference %r for %s could not be found "
                          "or resolved; skipping alternate" % (alt, rule_id))


def _formula_failure(exc, rule_id, sheet_name, location, reporter):
    where = ""
    if location is not None and location != (sheet_name, rule_id.split(".")[-1]):
        where = " (in referenced cell %s.%s)" % location
    if isinstance(exc, fe.UnsupportedFunction):
        reporter.warn("unsupported function '%s' in formula at %s%s; rule scores 0"
                      % (exc.name, rule_id, where))
    elif isinstance(exc, fe.CircularReference):
        reporter.warn("circular reference detected while evaluating formula at %s; "
                      "rule scores 0" % rule_id)
    else:
        reporter.warn("malformed formula at %s%s: %s; rule scores 0" % (rule_id, where, exc))


def _evaluate(evaluator, sheet_name, coord, rule_id, reporter):
    """Return (ok, value)."""
    evaluator.location = None
    try:
        return True, evaluator.evaluate_cell(sheet_name, coord)
    except fe.FormulaError as e:
        _formula_failure(e, rule_id, sheet_name, evaluator.location, reporter)
    except RecursionError:
        _formula_failure(fe.MalformedFormula("formula nesting too deep"), rule_id,
                         sheet_name, None, reporter)
    return False, None


def _expected_value(ctx, key_ws, sheet_name, coord, rule_id, reporter):
    """Expected value from the answer key (cached value, else evaluated)."""
    val = key_ws[coord].value
    if val is not None:
        return True, val
    kf = ctx["key_f"]
    if sheet_name in kf.sheetnames and fe.is_formula(kf[sheet_name][coord].value):
        return _evaluate(ctx["key_eval"], sheet_name, coord, rule_id, reporter)
    return True, None


def judge_formula_rule(kind, rule, rule_id, sheet_name, coord, key_ws, tolerance, ctx, reporter):
    """Return True/False for a graded outcome, or None when the rule scores 0."""
    ctx = _formula_workbooks(ctx)
    key_f, sub_f = ctx["key_f"], ctx["sub_f"]
    key_fws = key_f[sheet_name] if (key_ws is not None and sheet_name in key_f.sheetnames) else None
    sub_fws = sub_f[sheet_name] if sheet_name in sub_f.sheetnames else None

    if kind in ("reference", "reference_expr", "result", "boolean"):
        return judge_cross_rule(kind, rule, rule_id, sheet_name, coord, key_ws, key_fws,
                                sub_fws, tolerance, ctx, reporter)

    if kind == "expression":
        key_raw = key_fws[coord].value if key_fws is not None else None
        if not fe.is_formula(key_raw):
            reporter.warn("answer key cell %s has no formula for expression rule; rule scores 0"
                          % rule_id)
            return None
        sub_raw = sub_fws[coord].value if sub_fws is not None else None
        ctx["detail"] = (key_raw, sub_raw)
        if not fe.is_formula(sub_raw):
            return False
        actual = fe.normalize_formula(fe.formula_text(sub_raw))
        if fe.normalize_formula(fe.formula_text(key_raw)) == actual:
            return True
        for alt in _iter_alternates(rule, rule_id, reporter):
            alt_raw = key_fws[alt].value
            if not fe.is_formula(alt_raw):
                reporter.warn("alternate cell %s for %s has no formula; skipping alternate"
                              % (alt, rule_id))
                continue
            if fe.normalize_formula(fe.formula_text(alt_raw)) == actual:
                return True
        return False

    # computed
    sub_raw = sub_fws[coord].value if sub_fws is not None else None
    if key_ws is not None:
        ctx["detail"] = (key_ws[coord].value, sub_raw)
    if not fe.is_formula(sub_raw):
        return False
    ok, actual = _evaluate(ctx["sub_eval"], sheet_name, coord, rule_id, reporter)
    if not ok:
        return None
    if key_ws is None:
        ctx["detail"] = (None, actual)
        return False
    ok, expected = _expected_value(ctx, key_ws, sheet_name, coord, rule_id, reporter)
    if not ok:
        return None
    ctx["detail"] = (expected, actual)
    if fe.computed_equal(expected, actual, tolerance):
        return True
    for alt in _iter_alternates(rule, rule_id, reporter):
        ok, alt_val = _expected_value(ctx, key_ws, sheet_name, alt, rule_id, reporter)
        if ok and fe.computed_equal(alt_val, actual, tolerance):
            return True
    return False


def _submission_value(ctx, sub_fws, sheet_name, coord, rule_id, reporter, prefer_eval):
    """Return (ok, value) for the submission graded cell."""
    if sub_fws is None:
        return True, None
    raw = sub_fws[coord].value
    if fe.is_formula(raw):
        cached = None
        sub_wb = ctx.get("sub_wb")
        if sub_wb is not None and sheet_name in sub_wb.sheetnames:
            cached = sub_wb[sheet_name][coord].value
        if not prefer_eval and cached is not None:
            return True, cached
        return _evaluate(ctx["sub_eval"], sheet_name, coord, rule_id, reporter)
    return True, (fe._date_serial(raw) if prefer_eval else raw)


def _eval_key_formula_on_submission(ctx, text, sheet_name, rule_id, reporter):
    """Evaluate answer-key formula text with submission cell values. Return (ok, value)."""
    ev = ctx["sub_eval"]
    if sheet_name not in ctx["sub_f"].sheetnames:
        return True, fe.XLError("#REF!")
    ev.location = None
    try:
        return True, ev.evaluate(text, sheet_name, (sheet_name, rule_id.split(".")[-1]))
    except fe.FormulaError as e:
        _formula_failure(e, rule_id, sheet_name, ev.location, reporter)
    except RecursionError:
        _formula_failure(fe.MalformedFormula("formula nesting too deep"), rule_id,
                         sheet_name, None, reporter)
    return False, None


def is_truthy(v):
    if isinstance(v, bool):
        return v
    if is_number(v):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes")
    return False


def _key_cell_exists(key_ws, key_fws, coord):
    from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
    col, row = coordinate_from_string(coord)
    idx = (row, column_index_from_string(col))
    for ws in (key_ws, key_fws):
        if ws is None:
            continue
        c = getattr(ws, "_cells", {}).get(idx)
        if c is not None and c.value is not None:
            return True
    return False


def judge_cross_rule(kind, rule, rule_id, sheet_name, coord, key_ws, key_fws, sub_fws,
                     tolerance, ctx, reporter):
    if kind == "boolean":
        ok, actual = _submission_value(ctx, sub_fws, sheet_name, coord, rule_id, reporter, False)
        if not ok:
            return None
        ctx["detail"] = (True, actual)
        return is_truthy(actual)

    if kind == "result":
        try:
            target = parse_coordinate(rule["target"])
        except ValueError:
            reporter.warn("rule.target %r for %s is not a valid cell in the answer key; "
                          "rule scores 0" % (rule["target"], rule_id))
            return None
        if key_ws is None or not _key_cell_exists(key_ws, key_fws, target):
            reporter.warn("rule.target %s for %s does not exist in the answer key; rule scores 0"
                          % (target, rule_id))
            return None
        ok, actual = _submission_value(ctx, sub_fws, sheet_name, coord, rule_id, reporter, False)
        if not ok:
            return None
        ok, expected = _expected_value(ctx, key_ws, sheet_name, target, rule_id, reporter)
        if not ok:
            return None
        ctx["detail"] = (expected, actual)
        if compare(expected, actual, tolerance):
            return True
        for alt in _iter_alternates(rule, rule_id, reporter):
            if not _key_cell_exists(key_ws, key_fws, alt):
                reporter.warn("alternate cell %s for %s does not exist in the answer key; "
                              "skipping alternate" % (alt, rule_id))
                continue
            ok, alt_val = _expected_value(ctx, key_ws, sheet_name, alt, rule_id, reporter)
            if ok and compare(alt_val, actual, tolerance):
                return True
        return False

    # reference / reference_expr
    key_raw = key_fws[coord].value if key_fws is not None else None
    if not fe.is_formula(key_raw):
        reporter.warn("answer key cell %s has no formula for %s rule; rule scores 0"
                      % (rule_id, kind))
        return None
    sub_raw = sub_fws[coord].value if sub_fws is not None else None
    if kind == "reference_expr" and not fe.is_formula(sub_raw):
        return False
    ok, actual = _submission_value(ctx, sub_fws, sheet_name, coord, rule_id, reporter, True)
    if not ok:
        return None
    ctx["detail"] = (None, actual)
    if actual is None:
        return False
    ok, expected = _eval_key_formula_on_submission(ctx, fe.formula_text(key_raw), sheet_name,
                                                   rule_id, reporter)
    if not ok:
        return None
    ctx["detail"] = (expected, actual)
    if fe.computed_equal(expected, actual, tolerance):
        return True
    failed = False
    for alt in _iter_alternates(rule, rule_id, reporter):
        alt_raw = key_fws[alt].value
        if not fe.is_formula(alt_raw):
            reporter.warn("alternate cell %s for %s has no formula; skipping alternate"
                          % (alt, rule_id))
            continue
        ok, alt_val = _eval_key_formula_on_submission(ctx, fe.formula_text(alt_raw), sheet_name,
                                                      rule_id, reporter)
        if not ok:
            failed = True
            continue
        if fe.computed_equal(alt_val, actual, tolerance):
            return True
    return None if failed else False


def judge_literal_rule(rule, rule_id, coord, key_ws, sub_ws, tolerance, reporter):
    expected = key_ws[coord].value
    actual = sub_ws[coord].value if sub_ws is not None else None
    if compare(expected, actual, tolerance):
        return True
    if rule["alternates"] is not None:
        alts = rule["alternates"]
        if not isinstance(alts, list):
            alts = [alts]
        for alt in alts:
            try:
                alt_coord = parse_coordinate(alt)
            except Exception:
                reporter.warn("alternate cell reference %r for %s could not be found "
                              "or resolved; skipping alternate" % (alt, rule_id))
                continue
            if compare(key_ws[alt_coord].value, actual, tolerance):
                return True
    return False


def render_value(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if is_number(v):
        return format_number(v)
    if isinstance(v, fe.XLError):
        return v.code
    return str(v)


_PLACEHOLDER_RE = re.compile(
    r"\$(?:(expected|actual)(?![A-Za-z0-9_])"
    r"|((?:'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_.]*)!)?([A-Za-z]{1,3}\$?[0-9]+)(?![A-Za-z0-9_]))")


def _submission_cell_display(ctx, sheet_name, coord, reporter, placeholder):
    sub_wb = ctx.get("sub_wb")
    actual_sheet = None
    if sub_wb is not None:
        for sn in sub_wb.sheetnames:
            if sn == sheet_name:
                actual_sheet = sn
                break
        if actual_sheet is None:
            for sn in sub_wb.sheetnames:
                if sn.lower() == sheet_name.lower():
                    actual_sheet = sn
                    break
    if actual_sheet is None:
        reporter.warn("placeholder '%s' not found in submission (sheet '%s' is missing); "
                      "substituting empty string" % (placeholder, sheet_name))
        return ""
    try:
        norm = parse_coordinate(coord)
    except ValueError:
        reporter.warn("placeholder '%s' not found in submission (invalid cell); "
                      "substituting empty string" % placeholder)
        return ""
    val = sub_wb[actual_sheet][norm].value
    if val is None:
        try:
            ctx = _formula_workbooks(ctx)
            raw = ctx["sub_f"][actual_sheet][norm].value
            if fe.is_formula(raw):
                ok, val = _evaluate(ctx["sub_eval"], actual_sheet, norm,
                                    "%s.%s" % (actual_sheet, norm), reporter)
                if not ok:
                    val = None
                return render_value(val)
        except Exception:
            pass
        reporter.warn("placeholder '%s' not found in submission (cell %s!%s does not exist); "
                      "substituting empty string" % (placeholder, actual_sheet, norm))
        return ""
    return render_value(val)


def render_template(template, expected, actual, sheet_name, ctx, reporter):
    text = str(template)

    def repl(m):
        if m.group(1) == "expected":
            return render_value(expected)
        if m.group(1) == "actual":
            return render_value(actual)
        sheet_part = m.group(2)
        sname = sheet_name
        if sheet_part:
            sname = sheet_part[:-1]
            if len(sname) >= 2 and sname[0] == sname[-1] == "'":
                sname = sname[1:-1].replace("''", "'")
        return _submission_cell_display(ctx, sname, m.group(3), reporter, m.group(0))

    return _PLACEHOLDER_RE.sub(repl, text)


def parse_scenarios(rule, rule_id, reporter):
    """Return list of (case_name, case_dict) for valid cases, in definition order."""
    raw = rule.get("scenarios")
    cases = []
    if raw is None:
        reporter.warn("scenario rule %s has no scenarios; rule scores 0" % rule_id)
        return cases
    if isinstance(raw, dict):
        items = list(raw.items())
    elif isinstance(raw, list):
        items = []
        for i, entry in enumerate(raw, 1):
            if isinstance(entry, dict) and "name" in entry:
                items.append((entry.get("name"), entry))
            elif isinstance(entry, dict) and len(entry) == 1 and isinstance(list(entry.values())[0], dict):
                items.append(list(entry.items())[0])
            else:
                items.append(("case%d" % i, entry))
    else:
        reporter.warn("scenarios for %s is not a mapping; rule scores 0" % rule_id)
        return cases
    for name, case in items:
        name = str(name)
        if not isinstance(case, dict) or "input" not in case or "output" not in case:
            reporter.warn("scenario case '%s' for %s is missing input/output; skipping case"
                          % (name, rule_id))
            continue
        if case.get("input") is not None and not isinstance(case.get("input"), dict):
            reporter.warn("scenario case '%s' for %s has a non-mapping input; skipping case"
                          % (name, rule_id))
            continue
        cases.append((name, case))
    return cases


def _resolve_sheet(wb, name):
    for sn in wb.sheetnames:
        if sn == name:
            return sn
    for sn in wb.sheetnames:
        if sn.lower() == name.lower():
            return sn
    return None


def judge_scenario_case(case, case_name, rule_id, sheet_name, coord, sub_raw, tolerance,
                        ctx, reporter):
    """Return (correct_or_None, expected, actual)."""
    expected = case.get("output")
    tol = tolerance
    if case.get("tolerance") is not None:
        tol = resolve_tolerance({"tolerance": case.get("tolerance")},
                                "%s.%s" % (rule_id, case_name), reporter)
        if tol is None:
            tol = tolerance
    if not fe.is_formula(sub_raw):
        return False, expected, sub_raw
    sub_f = ctx["sub_f"]
    overrides = {}
    for ref, val in (case.get("input") or {}).items():
        text = str(ref).strip()
        sname = sheet_name
        if "!" in text:
            sname, text = text.rsplit("!", 1)
            sname = sname.strip()
            if len(sname) >= 2 and sname[0] == sname[-1] == "'":
                sname = sname[1:-1].replace("''", "'")
        try:
            c = parse_coordinate(text)
        except ValueError:
            reporter.warn("invalid input cell %r in scenario case '%s' for %s; ignoring input"
                          % (ref, case_name, rule_id))
            continue
        real = _resolve_sheet(sub_f, sname)
        if real is None:
            reporter.warn("input cell %r in scenario case '%s' for %s references a missing sheet; "
                          "ignoring input" % (ref, case_name, rule_id))
            continue
        overrides[(real, c)] = fe._date_serial(val)
    ev = fe.Evaluator(sub_f, overrides)
    key = (sheet_name, coord)
    ev.stack.append(key)
    try:
        actual = ev.evaluate(fe.formula_text(sub_raw), sheet_name, key)
    except fe.FormulaError as e:
        _formula_failure(e, rule_id, sheet_name, ev.location, reporter)
        return None, expected, None
    except RecursionError:
        _formula_failure(fe.MalformedFormula("formula nesting too deep"), rule_id,
                         sheet_name, None, reporter)
        return None, expected, None
    if isinstance(expected, bool) or isinstance(actual, bool):
        ok = values_equal(expected, actual) or (
            is_number(expected) and is_number(actual) and fe.computed_equal(expected, actual, tol))
        return ok, expected, actual
    return fe.computed_equal(fe._date_serial(expected), actual, tol), expected, actual


def parse_expected_outcome(raw, rule_id, reporter):
    if is_blank(raw):
        return "pass"
    text = str(raw).strip().lower()
    if text in ("pass", "fail"):
        return text
    reporter.warn("unrecognized expected-outcome %r for %s; defaulting to 'pass'" % (raw, rule_id))
    return "pass"


def parse_expected_points(raw, rule_id, reporter):
    if is_blank(raw):
        return None
    if isinstance(raw, bool):
        val = None
    elif isinstance(raw, (int, float)):
        val = raw
    else:
        try:
            val = float(str(raw).strip())
        except ValueError:
            val = None
    if val is None or val != val or val in (float("inf"), float("-inf")):
        reporter.warn("non-numeric expected-points %r for %s; ignoring expected-points check"
                      % (raw, rule_id))
        return None
    return val


def parse_min_score(raw):
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return None if raw != raw else raw
    try:
        val = float(str(raw).strip())
    except ValueError:
        return None
    if val != val:
        return None
    return val


def load_workbook(path, data_only):
    import openpyxl

    return openpyxl.load_workbook(path, data_only=data_only)


def _earned(mode, points, correct, failed):
    if mode == "penalty":
        return 0 if (correct or failed) else -abs(points)
    return points if correct else 0


def grade(key_path, sub_path, reporter, emit=None, check_mode=False, html_sections=None):
    if emit is None:
        def emit(line):
            pass
    if not os.path.isfile(key_path):
        raise FatalError("Answer key file not found: %s" % key_path)
    if not os.path.isfile(sub_path):
        raise FatalError("Submission file not found: %s" % sub_path)

    key_wb = load_workbook(key_path, data_only=True)
    sub_wb = load_workbook(sub_path, data_only=True)
    formula_ctx = {"key_path": key_path, "sub_path": sub_path, "sub_wb": sub_wb}

    if MANIFEST_SHEET not in key_wb.sheetnames:
        raise FatalError("Answer key is missing the '%s' worksheet" % MANIFEST_SHEET)

    manifest = key_wb[MANIFEST_SHEET]
    name_col = find_header_column(manifest, MANIFEST_HEADERS)
    min_col = find_header_column(manifest, (MIN_SCORE_HEADER,))
    msg_col = find_header_column(manifest, (THRESHOLD_MSG_HEADER,))
    sheet_entries = []
    if name_col is not None:
        for r in range(2, manifest.max_row + 1):
            v = manifest.cell(row=r, column=name_col).value
            if is_blank(v):
                continue
            name = str(v).strip()
            min_score = None
            if min_col is not None:
                raw_min = manifest.cell(row=r, column=min_col).value
                if not is_blank(raw_min):
                    min_score = parse_min_score(raw_min)
                    if min_score is None:
                        reporter.warn("non-numeric min-score %r for sheet '%s'; threshold ignored"
                                      % (raw_min, name))
            message = None
            if msg_col is not None:
                raw_msg = manifest.cell(row=r, column=msg_col).value
                if not is_blank(raw_msg):
                    message = str(raw_msg).strip()
            if not message:
                message = DEFAULT_THRESHOLD_MESSAGE
            sheet_entries.append((name, min_score, message))

    total_earned = 0
    total_max = 0
    total_passed = 0
    total_checks = 0
    first_section = True

    for sheet_name, min_score, threshold_message in sheet_entries:
        checklist_name = "%s_Checklist" % sheet_name
        if checklist_name not in key_wb.sheetnames:
            reporter.warn("missing checklist sheet '%s'; skipping sheet '%s'"
                          % (checklist_name, sheet_name))
            continue
        checklist = key_wb[checklist_name]
        id_col = find_header_column(checklist, CHECKLIST_HEADERS)
        flags_col = find_header_column(checklist, (FLAGS_HEADER,))
        cname_col = find_header_column(checklist, (CHECK_NAME_HEADER,))
        outcome_col = find_header_column(checklist, (EXPECTED_OUTCOME_HEADER,))
        fmsg_col = find_header_column(checklist, (FAIL_MESSAGE_HEADER,))
        epts_col = find_header_column(checklist, (EXPECTED_POINTS_HEADER,))
        if id_col is None:
            reporter.warn("Checklist sheet '%s' has no cell-reference column; skipping sheet '%s'"
                          % (checklist_name, sheet_name))
            continue

        def col_val(r, col):
            return checklist.cell(row=r, column=col).value if col else None

        key_ws = key_wb[sheet_name] if sheet_name in key_wb.sheetnames else None
        sub_ws = sub_wb[sheet_name] if sheet_name in sub_wb.sheetnames else None
        if key_ws is None:
            reporter.warn("Answer key is missing graded sheet '%s'" % sheet_name)
        if sub_ws is None:
            reporter.warn("Submission is missing sheet '%s'" % sheet_name)

        if not first_section and not check_mode:
            emit("")
        first_section = False
        if not check_mode:
            emit("Sheet '%s':" % sheet_name)

        html_rows = []
        rule_lines = []
        if min_score is None and not check_mode:
            rule_emit = emit
        else:
            rule_emit = rule_lines.append

        sheet_earned = 0
        sheet_max = 0
        sheet_passed = 0
        sheet_checks = 0
        outcomes = {}  # coord -> outcome of rules earlier in this sheet
        halted = False

        def feedback_text(template, expected, actual):
            return render_template(template, expected, actual, sheet_name, formula_ctx, reporter)

        def record_check(name, outcome, earned, exp_outcome, exp_points, fail_msg, template,
                         expected, actual):
            nonlocal sheet_passed, sheet_checks
            base = outcome == "CORRECT"
            passed = base if exp_outcome == "pass" else not base
            if exp_points is not None and earned != exp_points:
                passed = False
            sheet_checks += 1
            rendered = ""
            if passed:
                sheet_passed += 1
                rule_emit("PASS: %s" % name)
            else:
                rule_emit("FAIL: %s" % name)
                # Feedback is not part of check-mode output, but rendering it still
                # surfaces placeholder warnings on stderr.
                msg = fail_msg if not is_blank(fail_msg) else template
                if not is_blank(msg):
                    rendered = feedback_text(msg, expected, actual)
            html_rows.append({"cells": [cur["id"], cur["cell"], name,
                                        "PASS" if passed else "FAIL", rendered]})

        for r in range(2, checklist.max_row + 1):
            raw = checklist.cell(row=r, column=id_col).value
            flags = col_val(r, flags_col)
            if is_blank(raw):
                continue
            coord = parse_coordinate(raw)
            rule_id = "%s.%s" % (sheet_name, coord)

            flag_set = parse_flags(flags, rule_id, reporter)
            if "M" in flag_set:
                continue
            concealed = "C" in flag_set
            fatal = "F" in flag_set
            shown = "[concealed]" if concealed else coord
            cur = {"rule_id": rule_id, "id": coord, "cell": ("hint", coord) if concealed else coord}

            comment = key_ws[coord].comment if key_ws is not None else None
            rule = parse_annotation(comment)
            if rule is None:
                reporter.warn("missing or unparseable yaml annotation for %s; skipping rule" % rule_id)
                continue
            kind, points = rule["kind"], rule["points"]
            if kind not in SUPPORTED_KINDS:
                reporter.warn("unknown rule kind '%s' for %s; skipping rule" % (kind, rule_id))
                continue

            if kind == "result" and is_blank(rule["target"]):
                reporter.warn("result rule %s has no rule.target; skipping rule" % rule_id)
                continue

            template = rule.get("fail_template")
            if template is not None and not isinstance(template, str):
                template = render_value(template)
            check_name = rule_id
            exp_outcome = "pass"
            exp_points = None
            fail_msg = None
            if check_mode:
                cn = col_val(r, cname_col)
                if not is_blank(cn):
                    check_name = (format_number(cn) if is_number(cn) else str(cn)).strip()
                exp_outcome = parse_expected_outcome(col_val(r, outcome_col), rule_id, reporter)
                exp_points = parse_expected_points(col_val(r, epts_col), rule_id, reporter)
                fail_msg = col_val(r, fmsg_col)
                if fail_msg is not None and not isinstance(fail_msg, str):
                    fail_msg = render_value(fail_msg)

            cases = None
            if kind == "scenario":
                cases = parse_scenarios(rule, rule_id, reporter)

            def record_all(outcome, earned_each):
                if not check_mode:
                    return
                if cases is None:
                    record_check(check_name, outcome, earned_each, exp_outcome, exp_points,
                                 fail_msg, template, None, None)
                else:
                    for cname, case in cases:
                        tpl = case.get("fail-template", template)
                        record_check("%s.%s" % (check_name, cname), outcome, earned_each,
                                     exp_outcome, exp_points, fail_msg, tpl,
                                     case.get("output"), None)

            if halted:
                sheet_max += abs(points)
                outcomes[coord] = "SKIPPED"
                reporter.log("%s: %s SKIPPED" % (rule_id, kind))
                if check_mode:
                    record_all("SKIPPED", 0)
                else:
                    rule_emit("  [SKIPPED] %s %s: 0 / %s" % (coord, shown, format_number(abs(points))))
                    html_rows.append({"cells": [coord, cur["cell"], "SKIPPED", "0",
                                                format_number(abs(points))]})
                continue

            deps = parse_depends(rule["depends"], sheet_name, rule_id, reporter)
            unmet = None
            for display, dep_coord in deps:
                if dep_coord is not None and dep_coord not in outcomes:
                    reporter.warn("dependency %s for %s is not on current sheet '%s' (no earlier rule); "
                                  "treating as unmet" % (display, rule_id, sheet_name))
                if unmet is None and (dep_coord is None or outcomes.get(dep_coord) != "CORRECT"):
                    unmet = display
            if unmet is not None:
                sheet_max += abs(points)
                outcomes[coord] = "PREREQ"
                reporter.log("%s: %s PREREQ (requires %s)" % (rule_id, kind, unmet))
                if check_mode:
                    record_all("PREREQ", 0)
                else:
                    rule_emit("  [PREREQ] %s %s: 0 / %s (requires %s)"
                              % (coord, shown, format_number(abs(points)), unmet))
                    html_rows.append({"cells": [coord, cur["cell"], "PREREQ", "0",
                                                format_number(abs(points))]})
                if fatal:
                    halted = True
                continue

            tolerance = resolve_tolerance(rule, rule_id, reporter)
            mode = resolve_mode(rule, rule_id, reporter)
            formula_ctx["detail"] = (None, None)

            if kind == "scenario":
                ctx = _formula_workbooks(formula_ctx)
                key_fws = ctx["key_f"][sheet_name] if (key_ws is not None and
                                                       sheet_name in ctx["key_f"].sheetnames) else None
                sub_fws = ctx["sub_f"][sheet_name] if sheet_name in ctx["sub_f"].sheetnames else None
                key_raw = key_fws[coord].value if key_fws is not None else None
                sub_raw = sub_fws[coord].value if sub_fws is not None else None
                case_results = []
                key_ok = fe.is_formula(key_raw)
                if not key_ok:
                    reporter.warn("answer key cell %s has no formula for scenario rule; rule scores 0"
                                  % rule_id)
                for cname, case in cases:
                    if key_ok:
                        c_ok, c_exp, c_act = judge_scenario_case(case, cname, rule_id, sheet_name,
                                                                 coord, sub_raw, tolerance, ctx,
                                                                 reporter)
                        c_failed = c_ok is None
                        c_ok = bool(c_ok)
                    else:
                        c_ok, c_failed, c_exp, c_act = False, True, case.get("output"), None
                    case_results.append((cname, case, c_ok, c_failed, c_exp, c_act))
                failed = (not key_ok) or not cases
                correct = (not failed) and all(cr[2] for cr in case_results)
                if not correct and not failed and mode == "penalty":
                    failed = any(cr[3] for cr in case_results) and not any(
                        not cr[2] and not cr[3] for cr in case_results)
                first_bad = next((cr for cr in case_results if not cr[2]), None)
                if first_bad is not None:
                    formula_ctx["detail"] = (first_bad[4], first_bad[5])
                if check_mode:
                    for cname, case, c_ok, c_failed, c_exp, c_act in case_results:
                        tpl = case.get("fail-template", template)
                        if tpl is not None and not isinstance(tpl, str):
                            tpl = render_value(tpl)
                        record_check("%s.%s" % (check_name, cname),
                                     "CORRECT" if c_ok else "INCORRECT",
                                     _earned(mode, points, c_ok, c_failed),
                                     exp_outcome, exp_points, fail_msg, tpl, c_exp, c_act)
            elif kind in FORMULA_KINDS:
                correct = judge_formula_rule(kind, rule, rule_id, sheet_name, coord,
                                             key_ws, tolerance, formula_ctx, reporter)
                failed = correct is None
                if failed:
                    correct = False
            else:
                failed = False
                formula_ctx["detail"] = (key_ws[coord].value,
                                         sub_ws[coord].value if sub_ws is not None else None)
                correct = judge_literal_rule(rule, rule_id, coord, key_ws, sub_ws,
                                             tolerance, reporter)

            earned = _earned(mode, points, correct, failed)
            if mode != "penalty":
                sheet_max += points
            sheet_earned += earned
            outcome = "CORRECT" if correct else "INCORRECT"
            outcomes[coord] = outcome
            reporter.log("%s: %s %s" % (rule_id, kind, outcome))
            exp_v, act_v = formula_ctx.get("detail", (None, None))
            if check_mode:
                if kind != "scenario":
                    record_check(check_name, outcome, earned, exp_outcome, exp_points, fail_msg,
                                 template, exp_v, act_v)
            else:
                possible_s = format_number(abs(points) if mode == "penalty" else points)
                rule_emit("  [%s] %s %s: %s / %s" % (outcome, coord, shown,
                                                   format_number(earned), possible_s))
                row = {"cells": [coord, cur["cell"], outcome, format_number(earned), possible_s]}
                if not correct and not is_blank(template):
                    fb = feedback_text(template, exp_v, act_v)
                    rule_emit("    Feedback: %s" % fb)
                    row["feedback"] = fb
                html_rows.append(row)
            if fatal and not correct:
                halted = True

        threshold_hit = min_score is not None and sheet_earned < min_score
        if check_mode:
            for line in rule_lines:
                emit(line)
            if threshold_hit:
                sheet_earned = 0
                sheet_passed = 0
                emit("  %s" % threshold_message)
            emit("%s: %d / %d passed" % (sheet_name, sheet_passed, sheet_checks))
        else:
            if min_score is not None:
                if threshold_hit:
                    sheet_earned = 0
                    emit("  %s" % threshold_message)
                else:
                    for line in rule_lines:
                        emit(line)
            emit("Sheet '%s': %s / %s" % (sheet_name, format_number(sheet_earned),
                                         format_number(sheet_max)))
        if html_sections is not None:
            if check_mode:
                subtotal = "%s: %d / %d passed" % (sheet_name, sheet_passed, sheet_checks)
            else:
                subtotal = "Sheet '%s': %s / %s" % (sheet_name, format_number(sheet_earned),
                                                   format_number(sheet_max))
            html_sections.append({"name": sheet_name, "rows": html_rows,
                                  "threshold": threshold_message if threshold_hit else None,
                                  "subtotal": subtotal})
        total_earned += sheet_earned
        total_max += sheet_max
        total_passed += sheet_passed
        total_checks += sheet_checks

    if not first_section and not check_mode:
        emit("")
    if check_mode:
        emit("Total: %d / %d passed" % (total_passed, total_checks))
        return total_passed, total_checks
    emit("Total: %s / %s" % (format_number(total_earned), format_number(total_max)))

    return total_earned, total_max


def render_html(sections, total_text, check_mode):
    def esc(t):
        return _html.escape(t, quote=False)
    if check_mode:
        headers = ("Rule ID", "Cell", "Check Name", "Result", "Fail Message")
    else:
        headers = ("Rule ID", "Cell", "Outcome", "Earned", "Possible")
    out = ["<!DOCTYPE html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
           "<title>sheeteval report</title>", "</head>", "<body>", "<h1>Grading Report</h1>"]

    def cell_html(c):
        if isinstance(c, tuple):
            return '[concealed]<span class="hint" style="display:none">%s</span>' % esc(c[1])
        return esc(str(c))

    for sec in sections:
        out.append('<section class="sheet">')
        out.append("<h2>%s</h2>" % esc(sec["name"]))
        if sec["threshold"] is not None:
            out.append('<p class="threshold">%s</p>' % esc(sec["threshold"]))
        else:
            out.append("<table>")
            out.append("<tr>%s</tr>" % "".join("<th>%s</th>" % h for h in headers))
            for row in sec["rows"]:
                out.append("<tr>%s</tr>" % "".join("<td>%s</td>" % cell_html(c)
                                                    for c in row["cells"]))
                if row.get("feedback") is not None:
                    out.append('<tr class="feedback"><td colspan="%d">%s</td></tr>'
                               % (len(headers), esc(row["feedback"])))
            out.append("</table>")
        out.append('<p class="subtotal">%s</p>' % esc(sec["subtotal"]))
        out.append("</section>")
    out.append('<p class="total">%s</p>' % esc(total_text))
    out.extend(["</body>", "</html>"])
    return "\n".join(out) + "\n"


def build_parser():
    p = argparse.ArgumentParser(prog="sheeteval", description="Grade a spreadsheet submission.")
    p.add_argument("answer_key")
    p.add_argument("submission")
    p.add_argument("--score-file", dest="score_file")
    p.add_argument("--debug", "-d", action="store_true")
    p.add_argument("--log", "-l", action="store_true")
    p.add_argument("--quiet-warnings", dest="quiet_warnings", action="store_true")
    p.add_argument("--report-file", dest="report_file")
    p.add_argument("--detailed", action="store_true")
    p.add_argument("--check-mode", "-C", dest="check_mode", action="store_true")
    p.add_argument("--html-file", dest="html_file")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    reporter = Reporter(quiet_warnings=args.quiet_warnings, log=args.log)
    try:
        report_lines = []
        check_mode = args.check_mode

        def emit(line):
            report_lines.append(line)
            if args.detailed:
                if check_mode and line.startswith("Total: "):
                    return  # printed once below as the assignment summary
                sys.stdout.write(line + "\n")
                sys.stdout.flush()

        html_sections = [] if args.html_file else None
        earned, maximum = grade(args.answer_key, args.submission, reporter, emit,
                                check_mode=check_mode, html_sections=html_sections)
        if args.report_file:
            try:
                with open(args.report_file, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write("".join(line + "\n" for line in report_lines))
            except OSError as e:
                raise FatalError("Cannot write report file '%s': %s"
                                 % (args.report_file, e.strerror or e))
        if args.score_file:
            try:
                with open(args.score_file, "w", encoding="utf-8") as fh:
                    if check_mode:
                        fh.write("%d\n" % earned)
                    else:
                        fh.write(format_number(earned) + "\n")
            except OSError as e:
                raise FatalError("Cannot write score file '%s': %s"
                                 % (args.score_file, e.strerror or e))
        if args.html_file:
            if check_mode:
                total_text = "Total: %d / %d passed" % (earned, maximum)
            else:
                total_text = "Total: %s / %s" % (format_number(earned), format_number(maximum))
            doc = render_html(html_sections, total_text, check_mode)
            try:
                with open(args.html_file, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(doc)
            except OSError as e:
                raise FatalError("Cannot write HTML file '%s': %s"
                                 % (args.html_file, e.strerror or e))
        if check_mode:
            sys.stdout.write("Total: %d / %d passed\n" % (earned, maximum))
        else:
            sys.stdout.write("Assignment Score: %s / %s\n"
                             % (format_number(earned), format_number(maximum)))
        sys.stdout.flush()
        return 0
    except FatalError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except Exception as e:  # unexpected runtime failure
        if args.debug:
            traceback.print_exc(file=sys.stderr)
        else:
            sys.stderr.write("Error: %s\n" % (str(e) or e.__class__.__name__))
        return 1


if __name__ == "__main__":
    sys.exit(main())
