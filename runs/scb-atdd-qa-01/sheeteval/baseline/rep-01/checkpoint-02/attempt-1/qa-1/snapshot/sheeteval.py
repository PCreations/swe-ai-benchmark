#!/usr/bin/env python3
"""sheeteval - grade a submission spreadsheet against an answer-key spreadsheet."""

import argparse
import os
import re
import sys
import traceback
from decimal import Decimal, ROUND_HALF_UP

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
FLAGS_HEADER = "flags"
SUPPORTED_KINDS = ("literal",)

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
    if flags is None:
        return False
    tokens = [t for t in re.split(r"[\s,;|]+", str(flags).strip()) if t]
    return any(t.lower() == "manual" for t in tokens)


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
    return {
        "kind": str(kind),
        "points": points,
        "tolerance": rule.get("tolerance"),
        "mode": rule.get("mode"),
        "alternates": alternates,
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


def load_workbook(path, data_only):
    import openpyxl

    return openpyxl.load_workbook(path, data_only=data_only)


def grade(key_path, sub_path, reporter, emit=None):
    if emit is None:
        def emit(line):
            pass
    if not os.path.isfile(key_path):
        raise FatalError("Answer key file not found: %s" % key_path)
    if not os.path.isfile(sub_path):
        raise FatalError("Submission file not found: %s" % sub_path)

    key_wb = load_workbook(key_path, data_only=True)
    sub_wb = load_workbook(sub_path, data_only=True)

    if MANIFEST_SHEET not in key_wb.sheetnames:
        raise FatalError("Answer key is missing the '%s' worksheet" % MANIFEST_SHEET)

    manifest = key_wb[MANIFEST_SHEET]
    name_col = find_header_column(manifest, MANIFEST_HEADERS)
    sheet_names = []
    if name_col is not None:
        for r in range(2, manifest.max_row + 1):
            v = manifest.cell(row=r, column=name_col).value
            if is_blank(v):
                continue
            sheet_names.append(str(v).strip())

    total_earned = 0
    total_max = 0
    first_section = True

    for sheet_name in sheet_names:
        checklist_name = "%s_Checklist" % sheet_name
        if checklist_name not in key_wb.sheetnames:
            reporter.warn("missing checklist sheet '%s'; skipping sheet '%s'"
                          % (checklist_name, sheet_name))
            continue
        checklist = key_wb[checklist_name]
        id_col = find_header_column(checklist, CHECKLIST_HEADERS)
        flags_col = find_header_column(checklist, (FLAGS_HEADER,))
        if id_col is None:
            reporter.warn("Checklist sheet '%s' has no cell-reference column; skipping sheet '%s'"
                          % (checklist_name, sheet_name))
            continue

        key_ws = key_wb[sheet_name] if sheet_name in key_wb.sheetnames else None
        sub_ws = sub_wb[sheet_name] if sheet_name in sub_wb.sheetnames else None
        if key_ws is None:
            reporter.warn("Answer key is missing graded sheet '%s'" % sheet_name)
        if sub_ws is None:
            reporter.warn("Submission is missing sheet '%s'" % sheet_name)

        if not first_section:
            emit("")
        first_section = False
        emit("Sheet '%s':" % sheet_name)

        sheet_earned = 0
        sheet_max = 0
        for r in range(2, checklist.max_row + 1):
            raw = checklist.cell(row=r, column=id_col).value
            flags = checklist.cell(row=r, column=flags_col).value if flags_col else None
            if is_blank(raw):
                continue
            coord = parse_coordinate(raw)
            rule_id = "%s.%s" % (sheet_name, coord)

            if is_manual(flags):
                continue

            comment = key_ws[coord].comment if key_ws is not None else None
            rule = parse_annotation(comment)
            if rule is None:
                reporter.warn("missing or unparseable yaml annotation for %s; skipping rule" % rule_id)
                continue
            kind, points = rule["kind"], rule["points"]
            if kind not in SUPPORTED_KINDS:
                reporter.warn("unknown rule kind '%s' for %s; skipping rule" % (kind, rule_id))
                continue

            tolerance = resolve_tolerance(rule, rule_id, reporter)
            mode = resolve_mode(rule, rule_id, reporter)

            expected = key_ws[coord].value
            actual = sub_ws[coord].value if sub_ws is not None else None
            correct = compare(expected, actual, tolerance)
            if not correct and rule["alternates"] is not None:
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
                        correct = True
                        break

            if mode == "penalty":
                earned = 0 if correct else -abs(points)
            else:
                earned = points if correct else 0
                sheet_max += points
            sheet_earned += earned
            outcome = "CORRECT" if correct else "INCORRECT"
            reporter.log("%s: %s %s" % (rule_id, kind, outcome))
            emit("  [%s] %s %s: %s / %s" % (outcome, coord, coord,
                                          format_number(earned),
                                          format_number(abs(points) if mode == "penalty" else points)))

        emit("Sheet '%s': %s / %s" % (sheet_name, format_number(sheet_earned),
                                     format_number(sheet_max)))
        total_earned += sheet_earned
        total_max += sheet_max

    if not first_section:
        emit("")
    emit("Total: %s / %s" % (format_number(total_earned), format_number(total_max)))

    return total_earned, total_max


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
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    reporter = Reporter(quiet_warnings=args.quiet_warnings, log=args.log)
    try:
        report_lines = []

        def emit(line):
            report_lines.append(line)
            if args.detailed:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()

        earned, maximum = grade(args.answer_key, args.submission, reporter, emit)
        if args.report_file:
            try:
                with open(args.report_file, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write("".join(line + "\n" for line in report_lines))
            except OSError as e:
                raise FatalError("Cannot write report file '%s': %s"
                                 % (args.report_file, e.strerror or e))
        if args.score_file:
            with open(args.score_file, "w", encoding="utf-8") as fh:
                fh.write(format_number(earned) + "\n")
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
