#!/usr/bin/env python3
"""sheeteval: grade a submission workbook against an annotated answer key."""
import argparse
import os
import re
import sys
import traceback

import yaml
import openpyxl
from openpyxl.utils.cell import column_index_from_string

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
FLAGS_HEADER = "flags"
SUPPORTED_KINDS = ("literal",)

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
            "alternates": alternates}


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


def load_workbook(path):
    try:
        return openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:
        raise FatalError("could not read workbook '%s': %s" % (path, exc))


def grade_sheet(ctx, report, key_wb, sub_wb, sheet_name):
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

    for row, raw_id in column_values(checklist, id_col):
        if raw_id is None or (isinstance(raw_id, str) and not raw_id.strip()):
            continue
        coord = parse_coordinate(raw_id)
        rule_id = raw_id.strip()

        flags = checklist.cell(row=row, column=flags_col).value if flags_col else None
        if isinstance(flags, str) and flags.strip().lower() == "manual":
            continue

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

        points = abs(float(rule["points"]))
        if mode == "award":
            maximum += points

        expected = key_cell.value
        actual = sub_ws[coord].value if sub_ws is not None else None
        correct = values_equal(expected, actual, tolerance)
        if not correct and rule["alternates"] is not None:
            alternates = rule["alternates"]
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
                alt_value = key_ws[alt_coord].value if key_ws is not None else None
                if values_equal(alt_value, actual, tolerance):
                    correct = True
                    break

        if mode == "award":
            rule_earned = points if correct else 0.0
        else:
            rule_earned = 0.0 if correct else -points
        earned += rule_earned
        ctx.log("%s.%s: %s %s" % (sheet_name, rule_id, kind_norm,
                                  "CORRECT" if correct else "INCORRECT"))
        report.emit("  [%s] %s %s: %s / %s"
                    % ("CORRECT" if correct else "INCORRECT", rule_id, coord,
                       format_number(rule_earned), format_number(points)))
    report.emit("Sheet '%s': %s / %s"
                % (sheet_name, format_number(earned), format_number(maximum)))
    report.emit("")
    return earned, maximum


def run(args, ctx):
    for path in (args.answer_key, args.submission):
        if not os.path.isfile(path):
            raise FatalError("file not found: %s" % path)

    key_wb = load_workbook(args.answer_key)
    sub_wb = load_workbook(args.submission)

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
        for _row, value in column_values(manifest, name_col):
            if value is None:
                continue
            name = str(value).strip()
            if not name:
                continue
            earned, maximum = grade_sheet(ctx, report, key_wb, sub_wb, name)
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
