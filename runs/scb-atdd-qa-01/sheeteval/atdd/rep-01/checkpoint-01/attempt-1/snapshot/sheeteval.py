"""sheeteval: grade a submission workbook against an annotated answer key."""
import argparse
import os
import re
import sys
import traceback

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
FLAGS_HEADER = "flags"
KNOWN_KINDS = ("literal",)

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
    def __init__(self, quiet_warnings, log):
        self.quiet_warnings = quiet_warnings
        self.log_enabled = log

    def warn(self, msg):
        if not self.quiet_warnings:
            print("Warning: %s" % msg, file=sys.stderr)

    def log(self, sheet, cell, kind, correct):
        if self.log_enabled:
            print(
                "LOG %s.%s: %s %s" % (sheet, cell, kind, "CORRECT" if correct else "INCORRECT"),
                file=sys.stderr,
            )


def parse_rule(comment):
    """Return (kind, points) or None if the annotation is unusable."""
    import yaml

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
    if isinstance(points, bool) or not isinstance(points, (int, float)):
        return None
    return rule["kind"], points


def values_equal(expected, actual):
    def category(v):
        if v is None:
            return "none"
        if isinstance(v, bool):
            return "bool"
        if isinstance(v, (int, float)):
            return "number"
        return type(v).__name__

    return category(expected) == category(actual) and expected == actual


def evaluate_literal(key_ws, sub_ws, coord):
    expected = key_ws[coord].value
    actual = sub_ws[coord].value if sub_ws is not None else None
    return values_equal(expected, actual)


EVALUATORS = {"literal": evaluate_literal}


def load_workbook(path):
    import openpyxl

    try:
        return openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:
        raise FatalError("could not read workbook %s: %s" % (path, exc))


def grade(key_path, sub_path, reporter):
    for label, path in (("Answer key", key_path), ("Submission", sub_path)):
        if not os.path.isfile(path):
            raise FatalError("%s file not found: %s" % (label, path))

    key_wb = load_workbook(key_path)
    sub_wb = load_workbook(sub_path)

    if MANIFEST_SHEET not in key_wb.sheetnames:
        raise FatalError("answer key has no '%s' worksheet" % MANIFEST_SHEET)

    manifest = key_wb[MANIFEST_SHEET]
    name_col = find_column(manifest, MANIFEST_HEADERS)
    if name_col is None:
        reporter.warn("%s has no sheet-name column (%s)" % (MANIFEST_SHEET, ", ".join(MANIFEST_HEADERS)))
        sheet_names = []
    else:
        sheet_names = [
            str(v).strip() for v in column_values(manifest, name_col) if v is not None and str(v).strip()
        ]

    earned = 0
    maximum = 0
    for sheet in sheet_names:
        e, m = grade_sheet(key_wb, sub_wb, sheet, reporter)
        earned += e
        maximum += m
    return earned, maximum


def grade_sheet(key_wb, sub_wb, sheet, reporter):
    checklist_name = "%s_Checklist" % sheet
    if checklist_name not in key_wb.sheetnames:
        reporter.warn("missing checklist sheet '%s'; skipping sheet '%s'" % (checklist_name, sheet))
        return 0, 0
    if sheet not in key_wb.sheetnames:
        reporter.warn("answer key has no sheet '%s'; skipping" % sheet)
        return 0, 0

    checklist = key_wb[checklist_name]
    key_ws = key_wb[sheet]
    sub_ws = sub_wb[sheet] if sheet in sub_wb.sheetnames else None
    if sub_ws is None:
        reporter.warn("submission has no sheet '%s'" % sheet)

    id_col = find_column(checklist, CHECKLIST_HEADERS)
    if id_col is None:
        reporter.warn("%s has no cell-reference column (%s)" % (checklist_name, ", ".join(CHECKLIST_HEADERS)))
        return 0, 0
    flags_col = find_column(checklist, (FLAGS_HEADER,))

    earned = 0
    maximum = 0
    for row in checklist.iter_rows(min_row=2):
        raw = row[id_col - 1].value if len(row) >= id_col else None
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        coord = parse_coordinate(raw)
        flags = row[flags_col - 1].value if flags_col and len(row) >= flags_col else None
        if isinstance(flags, str) and flags.strip().lower() == "manual":
            continue

        rule = parse_rule(key_ws[coord].comment)
        if rule is None:
            reporter.warn("%s.%s: missing or invalid rule annotation; skipping" % (sheet, coord))
            continue
        kind, points = rule
        evaluator = EVALUATORS.get(kind) if isinstance(kind, str) else None
        if evaluator is None:
            reporter.warn("%s.%s: unknown rule kind %r; skipping" % (sheet, coord, kind))
            continue

        correct = evaluator(key_ws, sub_ws, coord)
        maximum += points
        if correct:
            earned += points
        reporter.log(sheet, coord, kind, correct)
    return earned, maximum


def build_parser():
    p = argparse.ArgumentParser(prog="sheeteval", description="Grade a spreadsheet submission.")
    p.add_argument("answer_key")
    p.add_argument("submission")
    p.add_argument("--score-file")
    p.add_argument("-d", "--debug", action="store_true")
    p.add_argument("-l", "--log", action="store_true")
    p.add_argument("--quiet-warnings", action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    reporter = Reporter(args.quiet_warnings, args.log)
    try:
        earned, maximum = grade(args.answer_key, args.submission, reporter)
        print("Assignment Score: %s / %s" % (format_number(earned), format_number(maximum)))
        if args.score_file:
            with open(args.score_file, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(format_number(earned) + "\n")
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
