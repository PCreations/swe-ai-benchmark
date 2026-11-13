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
    def __init__(self, kind, points, tolerance=None, mode="award", alternates=None):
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
    return Rule(kind, points, tolerance, mode, alternates)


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


def annotation_text(cell):
    comment = cell.comment
    if comment is None:
        return None
    return comment.text


def grade_sheet(name, key_vals, key_forms, sub_vals, reporter, out):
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

    out.emit("Sheet '%s':" % name)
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
        where = "%s.%s" % (name, coord)
        try:
            rule = parse_rule(annotation_text(key_ws_forms[coord]), where, reporter)
        except ValueError as exc:
            reporter.warn("%s: %s; rule skipped" % (where, exc))
            continue
        if rule.kind not in KNOWN_KINDS:
            reporter.warn("%s: unknown rule kind '%s'; rule skipped" % (where, rule.kind))
            continue
        expected = key_ws_vals[coord].value
        actual = sub_ws[coord].value if sub_ws is not None else None
        correct = rule_matches(rule, where, key_ws_vals, expected, actual, reporter)
        if rule.mode == "penalty":
            shown = abs(rule.points)
            got = 0 if correct else -shown
        else:
            shown = rule.points
            got = rule.points if correct else 0
            possible += rule.points
        earned += got
        outcome = "CORRECT" if correct else "INCORRECT"
        reporter.log("%s: %s %s" % (where, rule.kind, outcome))
        out.emit("  [%s] %s %s: %s / %s"
                 % (outcome, coord, coord, format_number(got), format_number(shown)))
    out.emit("Sheet '%s': %s / %s" % (name, format_number(earned), format_number(possible)))
    out.emit("")
    return earned, possible


def grade(key_path, sub_path, reporter, out):
    for path in (key_path, sub_path):
        if not os.path.isfile(path):
            raise FatalError("file not found: %s" % path)
    key_forms = load_workbook(key_path, data_only=False)
    if MANIFEST_SHEET not in key_forms.sheetnames:
        raise FatalError("answer key is missing the '%s' worksheet" % MANIFEST_SHEET)
    key_vals = load_workbook(key_path, data_only=True)
    sub_vals = load_workbook(sub_path, data_only=True)

    total_earned = 0
    total_possible = 0
    manifest = key_vals[MANIFEST_SHEET]
    name_col = find_column(header_columns(manifest), MANIFEST_HEADERS)
    if name_col is None:
        reporter.warn("'%s' has no sheet-name column" % MANIFEST_SHEET)
    else:
        for row in data_rows(manifest):
            raw = row.get(name_col)
            if is_blank(raw):
                continue
            earned, possible = grade_sheet(str(raw).strip(), key_vals, key_forms, sub_vals,
                                           reporter, out)
            total_earned += earned
            total_possible += possible
    out.emit("Total: %s / %s" % (format_number(total_earned), format_number(total_possible)))
    return total_earned, total_possible


def build_parser():
    p = argparse.ArgumentParser(prog="sheeteval", description="Grade a spreadsheet submission.")
    p.add_argument("answer_key")
    p.add_argument("submission")
    p.add_argument("--score-file", dest="score_file")
    p.add_argument("--report-file", dest="report_file")
    p.add_argument("--detailed", action="store_true")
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
        out = Output(detailed=args.detailed)
        earned, possible = grade(args.answer_key, args.submission, reporter, out)
        if args.report_file:
            write_text(args.report_file, out.text(), "report file")
        if args.score_file:
            write_text(args.score_file, format_number(earned) + "\n", "score file")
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
