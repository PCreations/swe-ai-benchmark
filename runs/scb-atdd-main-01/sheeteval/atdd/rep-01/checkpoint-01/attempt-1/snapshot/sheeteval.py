"""sheeteval: grade a submission workbook against an annotated answer key."""
import argparse
import os
import re
import sys
import traceback
import warnings
from decimal import ROUND_HALF_UP, Decimal

MANIFEST_SHEET = "EvalManifest"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")
FLAGS_HEADER = "flags"
KNOWN_KINDS = ("literal",)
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


def format_number(value):
    d = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if d == d.to_integral_value():
        return str(int(d))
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


def parse_rule(text):
    """Return (kind, points) or raise ValueError describing the problem."""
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
    points = block["points"]
    if isinstance(points, bool):
        raise ValueError("'points' must be a number")
    if isinstance(points, str):
        try:
            points = float(points.strip())
        except ValueError:
            raise ValueError("'points' must be a number")
    if not isinstance(points, (int, float)):
        raise ValueError("'points' must be a number")
    kind = block["kind"]
    return ("" if kind is None else str(kind)), points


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


def literal_match(expected, actual):
    if value_category(expected) != value_category(actual):
        return False
    return expected == actual


def annotation_text(cell):
    comment = cell.comment
    if comment is None:
        return None
    return comment.text


def grade_sheet(name, key_vals, key_forms, sub_vals, reporter):
    checklist_name = name + "_Checklist"
    if checklist_name not in key_forms.sheetnames:
        reporter.warn("missing checklist sheet '%s'; skipping sheet '%s'" % (checklist_name, name))
        return 0, 0
    if name not in key_forms.sheetnames:
        raise FatalError("answer key has no worksheet named '%s'" % name)
    checklist = key_vals[checklist_name]
    headers = header_columns(checklist)
    id_col = find_column(headers, CHECKLIST_HEADERS)
    flags_col = find_column(headers, (FLAGS_HEADER,))
    if id_col is None:
        reporter.warn("checklist sheet '%s' has no cell-reference column" % checklist_name)
        return 0, 0

    key_ws_vals = key_vals[name]
    key_ws_forms = key_forms[name]
    sub_ws = sub_vals[name] if name in sub_vals.sheetnames else None

    earned = 0
    possible = 0
    for row in data_rows(checklist):
        raw = row.get(id_col)
        if is_blank(raw):
            continue
        coord = parse_coord(raw)
        flag = row.get(flags_col) if flags_col is not None else None
        if isinstance(flag, str) and flag.strip().lower() == "manual":
            continue
        try:
            kind, points = parse_rule(annotation_text(key_ws_forms[coord]))
        except ValueError as exc:
            reporter.warn("%s.%s: %s; rule skipped" % (name, coord, exc))
            continue
        if kind not in KNOWN_KINDS:
            reporter.warn("%s.%s: unknown rule kind '%s'; rule skipped" % (name, coord, kind))
            continue
        expected = key_ws_vals[coord].value
        actual = sub_ws[coord].value if sub_ws is not None else None
        correct = literal_match(expected, actual)
        possible += points
        if correct:
            earned += points
        reporter.log("%s.%s: %s %s" % (name, coord, kind, "CORRECT" if correct else "INCORRECT"))
    return earned, possible


def grade(key_path, sub_path, reporter):
    for path in (key_path, sub_path):
        if not os.path.isfile(path):
            raise FatalError("file not found: %s" % path)
    key_forms = load_workbook(key_path, data_only=False)
    if MANIFEST_SHEET not in key_forms.sheetnames:
        raise FatalError("answer key is missing the '%s' worksheet" % MANIFEST_SHEET)
    key_vals = load_workbook(key_path, data_only=True)
    sub_vals = load_workbook(sub_path, data_only=True)

    manifest = key_vals[MANIFEST_SHEET]
    name_col = find_column(header_columns(manifest), MANIFEST_HEADERS)
    if name_col is None:
        reporter.warn("'%s' has no sheet-name column" % MANIFEST_SHEET)
        return 0, 0

    total_earned = 0
    total_possible = 0
    for row in data_rows(manifest):
        raw = row.get(name_col)
        if is_blank(raw):
            continue
        earned, possible = grade_sheet(str(raw).strip(), key_vals, key_forms, sub_vals, reporter)
        total_earned += earned
        total_possible += possible
    return total_earned, total_possible


def build_parser():
    p = argparse.ArgumentParser(prog="sheeteval", description="Grade a spreadsheet submission.")
    p.add_argument("answer_key")
    p.add_argument("submission")
    p.add_argument("--score-file", dest="score_file")
    p.add_argument("--debug", "-d", action="store_true")
    p.add_argument("--log", "-l", action="store_true")
    p.add_argument("--quiet-warnings", dest="quiet_warnings", action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    reporter = Reporter(log=args.log, quiet=args.quiet_warnings)
    try:
        earned, possible = grade(args.answer_key, args.submission, reporter)
        if args.score_file:
            with open(args.score_file, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(format_number(earned) + "\n")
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
