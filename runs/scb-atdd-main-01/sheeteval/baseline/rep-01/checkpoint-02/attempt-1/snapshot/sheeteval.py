#!/usr/bin/env python3
"""sheeteval: grade a submission workbook against an annotated answer key."""
import argparse
import os
import re
import sys
import traceback

MANIFEST_SHEET = "EvalManifest"
CHECKLIST_SUFFIX = "_Checklist"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_ID_HEADERS = ("number", "cell-id", "id")
SUPPORTED_KINDS = ("literal",)

_COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")
_MAX_COL = 16384
_MAX_ROW = 1048576


class FatalError(Exception):
    """Expected fatal error with a user-facing message."""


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


def format_number(value):
    value = float(value)
    rounded = round(value, 2)
    if rounded == int(rounded):
        return str(int(rounded))
    text = ("%.2f" % rounded).rstrip("0").rstrip(".")
    if text in ("-0", ""):
        text = "0"
    return text


def parse_coordinate(raw):
    """Validate an A1 reference; return normalized coordinate string."""
    if raw is None or isinstance(raw, bool) or not isinstance(raw, str):
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    text = raw.strip()
    m = _COORD_RE.match(text)
    if not m:
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    col_letters = m.group(1).upper()
    row = int(m.group(2))
    col = 0
    for ch in col_letters:
        col = col * 26 + (ord(ch) - ord("A") + 1)
    if row < 1 or row > _MAX_ROW or col < 1 or col > _MAX_COL:
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    return "%s%d" % (col_letters, row)


def find_header_column(ws, candidates, case_sensitive=True):
    """Return 1-based column index of the leftmost header matching candidates."""
    if ws.max_row < 1:
        return None
    for row in ws.iter_rows(min_row=1, max_row=1):
        for cell in row:
            val = cell.value
            if not isinstance(val, str):
                continue
            v = val.strip()
            if case_sensitive:
                if v in candidates:
                    return cell.column
            else:
                if v.lower() in [c.lower() for c in candidates]:
                    return cell.column
    return None


def column_values(ws, col_idx):
    """Yield (row_number, value) for rows 2..max_row in a given column."""
    for r in range(2, ws.max_row + 1):
        yield r, ws.cell(row=r, column=col_idx).value


def is_blank(value):
    return value is None or (isinstance(value, str) and value.strip() == "")


def parse_annotation(text):
    """Return a dict describing the rule, or None if unusable."""
    import yaml

    if text is None or not str(text).strip():
        return None
    text = str(text)
    candidates = [text]
    # Excel notes often begin with an "Author:" line; try without it too.
    lines = text.splitlines()
    if len(lines) > 1:
        candidates.append("\n".join(lines[1:]))
    for cand in candidates:
        try:
            data = yaml.safe_load(cand)
        except Exception:
            continue
        rule = _extract_rule(data)
        if rule is not None:
            return rule
    return None


def _to_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    if value != value:  # NaN
        return None
    return value


def _extract_rule(data):
    if not isinstance(data, dict):
        return None
    rule = data.get("rule")
    if not isinstance(rule, dict):
        return None
    if "kind" not in rule or "points" not in rule:
        return None
    kind = rule.get("kind")
    if kind is None or isinstance(kind, (dict, list)):
        return None
    points = _to_number(rule.get("points"))
    if points is None:
        return None
    alternates = data.get("alternates")
    if alternates is None and "alternates" in rule:
        alternates = rule.get("alternates")
    return {
        "kind": str(kind),
        "points": points,
        "has_tolerance": "tolerance" in rule and rule.get("tolerance") is not None,
        "tolerance": rule.get("tolerance"),
        "has_mode": "mode" in rule and rule.get("mode") is not None,
        "mode": rule.get("mode"),
        "alternates": alternates,
    }


def _type_category(value):
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return type(value).__name__


def literal_match(expected, actual, tolerance=None):
    if _type_category(expected) != _type_category(actual):
        return False
    if tolerance is not None and _type_category(expected) == "number":
        return abs(float(expected) - float(actual)) <= tolerance
    return expected == actual


def get_sheet(wb, name):
    if name in wb.sheetnames:
        return wb[name]
    return None


def load_workbook(path, data_only):
    import openpyxl

    try:
        return openpyxl.load_workbook(path, data_only=data_only)
    except FileNotFoundError:
        raise FatalError("File not found: %s" % path)
    except Exception as exc:
        raise FatalError("Unable to read workbook %s: %s" % (path, exc))


class Reporter:
    """Collects report lines; optionally streams them to stdout."""

    def __init__(self, stream=False):
        self.stream = stream
        self.lines = []

    def emit(self, line):
        self.lines.append(line)
        if self.stream:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def text(self):
        return "".join(line + "\n" for line in self.lines)


def _resolve_tolerance(ctx, rule_id, parsed):
    if not parsed["has_tolerance"]:
        return None
    tol = _to_number(parsed["tolerance"])
    if tol is None:
        ctx.warn("Rule %s: invalid tolerance %r; ignoring tolerance"
                 % (rule_id, parsed["tolerance"]))
        return None
    if tol < 0:
        ctx.warn("Rule %s: negative tolerance %s; ignoring tolerance"
                 % (rule_id, format_number(tol)))
        return None
    return tol


def _resolve_mode(ctx, rule_id, parsed):
    if not parsed["has_mode"]:
        return "award"
    mode = parsed["mode"]
    if isinstance(mode, str) and mode.strip().lower() in ("award", "penalty"):
        return mode.strip().lower()
    ctx.warn("Rule %s: unrecognized mode %r; defaulting to 'award'"
             % (rule_id, mode))
    return "award"


def _alternate_list(ctx, rule_id, alternates):
    if alternates is None:
        return []
    if isinstance(alternates, (list, tuple)):
        return list(alternates)
    if isinstance(alternates, str):
        return [alternates]
    ctx.warn("Rule %s: 'alternates' is not a list; ignoring" % rule_id)
    return []


def _match_alternates(ctx, rule_id, key_ws, alternates, sub_value, tolerance):
    for alt in _alternate_list(ctx, rule_id, alternates):
        try:
            alt_coord = parse_coordinate(alt)
        except ValueError:
            ctx.warn("Rule %s: alternate cell reference %r could not be "
                     "found or resolved; skipping alternate" % (rule_id, alt))
            continue
        if key_ws is None:
            ctx.warn("Rule %s: alternate cell reference '%s' could not be "
                     "found or resolved (answer key sheet missing); "
                     "skipping alternate" % (rule_id, alt_coord))
            continue
        if literal_match(key_ws[alt_coord].value, sub_value, tolerance):
            return True
    return False


def grade_sheet(ctx, key_wb, sub_wb, sheet_name, reporter):
    """Return (earned, max) or None if the sheet could not be graded."""
    checklist_name = sheet_name + CHECKLIST_SUFFIX
    checklist = get_sheet(key_wb, checklist_name)
    if checklist is None:
        ctx.warn("Missing checklist sheet '%s'; skipping sheet '%s'"
                 % (checklist_name, sheet_name))
        return None

    id_col = find_header_column(checklist, CHECKLIST_ID_HEADERS)
    if id_col is None:
        id_col = find_header_column(checklist, CHECKLIST_ID_HEADERS,
                                    case_sensitive=False)
    if id_col is None:
        ctx.warn("Checklist sheet '%s' has no cell-reference column; "
                 "skipping sheet '%s'" % (checklist_name, sheet_name))
        return None
    flags_col = find_header_column(checklist, ("flags",))
    if flags_col is None:
        flags_col = find_header_column(checklist, ("flags",),
                                       case_sensitive=False)

    key_ws = get_sheet(key_wb, sheet_name)
    sub_ws = get_sheet(sub_wb, sheet_name)
    if key_ws is None:
        ctx.warn("Answer key has no sheet '%s'" % sheet_name)
    if sub_ws is None:
        ctx.warn("Submission has no sheet '%s'" % sheet_name)

    reporter.emit("Sheet '%s':" % sheet_name)
    earned = 0
    max_score = 0
    for row_num, raw_id in column_values(checklist, id_col):
        if is_blank(raw_id):
            continue
        coord = parse_coordinate(raw_id)
        rule_id = "%s.%s" % (sheet_name, coord)

        flags = None
        if flags_col is not None:
            flags = checklist.cell(row=row_num, column=flags_col).value
        if isinstance(flags, str) and flags.strip().lower() == "manual":
            continue

        comment_text = None
        key_value = None
        if key_ws is not None:
            key_cell = key_ws[coord]
            key_value = key_cell.value
            if key_cell.comment is not None:
                comment_text = key_cell.comment.text
        parsed = parse_annotation(comment_text)
        if parsed is None:
            ctx.warn("Rule %s: missing or invalid annotation; skipping"
                     % rule_id)
            continue
        kind = parsed["kind"]
        points = parsed["points"]
        kind_norm = kind.strip()
        if kind_norm not in SUPPORTED_KINDS:
            ctx.warn("Rule %s: unknown rule kind '%s'; skipping"
                     % (rule_id, kind))
            continue
        tolerance = _resolve_tolerance(ctx, rule_id, parsed)
        mode = _resolve_mode(ctx, rule_id, parsed)

        sub_value = sub_ws[coord].value if sub_ws is not None else None
        correct = literal_match(key_value, sub_value, tolerance)
        if not correct and parsed["alternates"] is not None:
            correct = _match_alternates(ctx, rule_id, key_ws,
                                        parsed["alternates"], sub_value,
                                        tolerance)
        if mode == "penalty":
            possible = abs(points)
            got = 0 if correct else -abs(points)
        else:
            possible = points
            max_score += points
            got = points if correct else 0
        earned += got
        outcome = "CORRECT" if correct else "INCORRECT"
        ctx.log("%s: %s %s" % (rule_id, kind_norm, outcome))
        reporter.emit("  [%s] %s %s: %s / %s"
                      % (outcome, coord, coord, format_number(got),
                         format_number(possible)))
    reporter.emit("Sheet '%s': %s / %s"
                  % (sheet_name, format_number(earned),
                     format_number(max_score)))
    reporter.emit("")
    return earned, max_score


def run(args, ctx):
    for path in (args.answer_key, args.submission):
        if not os.path.isfile(path):
            raise FatalError("File not found: %s" % path)

    key_wb = load_workbook(args.answer_key, data_only=True)
    sub_wb = load_workbook(args.submission, data_only=True)

    manifest = get_sheet(key_wb, MANIFEST_SHEET)
    if manifest is None:
        raise FatalError("Answer key is missing the '%s' worksheet"
                         % MANIFEST_SHEET)
    name_col = find_header_column(manifest, MANIFEST_HEADERS)
    if name_col is None:
        raise FatalError("'%s' worksheet has no sheet-name column "
                         "(expected one of: %s)"
                         % (MANIFEST_SHEET, ", ".join(MANIFEST_HEADERS)))

    reporter = Reporter(stream=args.detailed)
    total_earned = 0
    total_max = 0
    for _, raw_name in column_values(manifest, name_col):
        if is_blank(raw_name):
            continue
        sheet_name = str(raw_name).strip() if isinstance(raw_name, str) \
            else format_number(raw_name) if isinstance(raw_name, (int, float)) \
            else str(raw_name)
        result = grade_sheet(ctx, key_wb, sub_wb, sheet_name, reporter)
        if result is None:
            continue
        earned, mx = result
        total_earned += earned
        total_max += mx

    reporter.emit("Total: %s / %s" % (format_number(total_earned),
                                      format_number(total_max)))

    sys.stdout.write("Assignment Score: %s / %s\n"
                     % (format_number(total_earned), format_number(total_max)))
    sys.stdout.flush()

    errors = []
    if args.report_file:
        try:
            with open(args.report_file, "w", encoding="utf-8",
                      newline="\n") as fh:
                fh.write(reporter.text())
        except OSError as exc:
            errors.append("Unable to write report file %s: %s"
                          % (args.report_file, exc))
    if args.score_file:
        try:
            with open(args.score_file, "w", encoding="utf-8") as fh:
                fh.write(format_number(total_earned) + "\n")
        except OSError as exc:
            errors.append("Unable to write score file %s: %s"
                          % (args.score_file, exc))
    if errors:
        for msg in errors[:-1]:
            sys.stderr.write("Error: %s\n" % msg)
        raise FatalError(errors[-1])
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="sheeteval",
                                description="Grade a spreadsheet submission.")
    p.add_argument("answer_key", metavar="<answer-key>")
    p.add_argument("submission", metavar="<submission>")
    p.add_argument("--score-file", dest="score_file", metavar="<path>")
    p.add_argument("--report-file", dest="report_file", metavar="<path>")
    p.add_argument("--detailed", action="store_true")
    p.add_argument("--debug", "-d", action="store_true")
    p.add_argument("--log", "-l", action="store_true")
    p.add_argument("--quiet-warnings", dest="quiet_warnings",
                   action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    ctx = Context(log=args.log, quiet=args.quiet_warnings)
    try:
        return run(args, ctx)
    except FatalError as exc:
        if args.debug:
            traceback.print_exc(file=sys.stderr)
        sys.stderr.write("Error: %s\n" % exc)
        return 1
    except Exception as exc:
        if args.debug:
            traceback.print_exc(file=sys.stderr)
        else:
            sys.stderr.write("Error: %s\n" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
