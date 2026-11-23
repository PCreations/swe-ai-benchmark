#!/usr/bin/env python3
"""sheeteval: grade a submission workbook against an answer-key workbook."""
import argparse
import datetime
import os
import re
import sys
import traceback

COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([1-9][0-9]*)$")
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")


class FatalError(Exception):
    pass


class Grader:
    def __init__(self, args):
        self.args = args

    # ---------- messaging ----------
    def warn(self, msg):
        if not self.args.quiet_warnings:
            sys.stderr.write("Warning: %s\n" % msg)

    def log(self, msg):
        if self.args.log:
            sys.stderr.write("LOG %s\n" % msg)

    # ---------- helpers ----------
    @staticmethod
    def find_column(ws, names):
        best = None
        for cell in ws[1] if ws.max_row >= 1 else []:
            v = cell.value
            if isinstance(v, str) and v.strip() in names:
                if best is None or cell.column < best:
                    best = cell.column
        return best

    @staticmethod
    def column_values(ws, col):
        for row in range(2, ws.max_row + 1):
            yield row, ws.cell(row=row, column=col).value

    @staticmethod
    def parse_coord(value):
        if not isinstance(value, str):
            raise ValueError("Invalid cell coordinate: %r" % (value,))
        m = COORD_RE.match(value.strip())
        if not m:
            raise ValueError("Invalid cell coordinate: %r" % (value,))
        col, row = m.group(1).upper(), m.group(2)
        from openpyxl.utils import column_index_from_string
        if column_index_from_string(col) > 16384 or int(row) > 1048576:
            raise ValueError("Invalid cell coordinate: %r" % (value,))
        return col + row

    @staticmethod
    def annotation_text(cell):
        c = cell.comment
        if c is None:
            return None
        text = c.text
        if text is None:
            return None
        # Strip Excel threaded-comment legacy prefix if present.
        if text.startswith("[Threaded comment]"):
            marker = "\nComment:\n"
            idx = text.find(marker)
            if idx != -1:
                text = text[idx + len(marker):]
        return text

    @staticmethod
    def parse_rule(text):
        import yaml
        if text is None or not text.strip():
            return None, "empty annotation"
        try:
            data = yaml.safe_load(text)
        except Exception as e:
            # Some editors prefix comment author ("Author:\n"); retry without it.
            data = None
            lines = text.splitlines()
            if len(lines) > 1:
                try:
                    data = yaml.safe_load("\n".join(lines[1:]))
                except Exception:
                    data = None
            if data is None:
                return None, "unparseable YAML annotation (%s)" % str(e).splitlines()[0]
        if not isinstance(data, dict) or not isinstance(data.get("rule"), dict):
            return None, "annotation has no 'rule' block"
        rule = data["rule"]
        if "kind" not in rule or "points" not in rule:
            return None, "rule block missing 'kind' or 'points'"
        pts = rule["points"]
        if isinstance(pts, bool) or not isinstance(pts, (int, float)):
            return None, "rule 'points' is not a number"
        return rule, None

    @staticmethod
    def values_equal(a, b):
        def cat(v):
            if v is None:
                return "none"
            if isinstance(v, bool):
                return "bool"
            if isinstance(v, (int, float)):
                return "number"
            if isinstance(v, str):
                return "str"
            if isinstance(v, datetime.datetime):
                return "datetime"
            if isinstance(v, datetime.date):
                return "date"
            if isinstance(v, datetime.time):
                return "time"
            if isinstance(v, datetime.timedelta):
                return "timedelta"
            return type(v).__name__
        if cat(a) != cat(b):
            return False
        return a == b

    # ---------- main flow ----------
    def run(self):
        from openpyxl import load_workbook
        key_path, sub_path = self.args.answer_key, self.args.submission
        if not os.path.isfile(key_path):
            raise FatalError("answer-key file not found: %s" % key_path)
        if not os.path.isfile(sub_path):
            raise FatalError("submission file not found: %s" % sub_path)
        key_wb = load_workbook(key_path, data_only=True)
        if "EvalManifest" not in key_wb.sheetnames:
            raise FatalError("answer key has no 'EvalManifest' worksheet")
        sub_wb = load_workbook(sub_path, data_only=True)

        manifest = key_wb["EvalManifest"]
        col = self.find_column(manifest, MANIFEST_HEADERS)
        sheets = []
        if col is not None:
            for _, v in self.column_values(manifest, col):
                if v is None or (isinstance(v, str) and not v.strip()):
                    continue
                sheets.append(str(v).strip() if isinstance(v, str) else str(v))

        total_earned = 0.0
        total_max = 0.0
        for sheet in sheets:
            e, m = self.grade_sheet(key_wb, sub_wb, sheet)
            total_earned += e
            total_max += m
        return total_earned, total_max

    def grade_sheet(self, key_wb, sub_wb, sheet):
        cl_name = "%s_Checklist" % sheet
        if cl_name not in key_wb.sheetnames:
            self.warn("missing checklist sheet '%s'; skipping sheet '%s'" % (cl_name, sheet))
            return 0.0, 0.0
        cl = key_wb[cl_name]
        id_col = self.find_column(cl, CHECKLIST_HEADERS)
        flags_col = None
        for cell in cl[1] if cl.max_row >= 1 else []:
            if isinstance(cell.value, str) and cell.value.strip().lower() == "flags":
                flags_col = cell.column
                break
        if id_col is None:
            self.warn("checklist sheet '%s' has no cell-reference column" % cl_name)
            return 0.0, 0.0

        key_ws = key_wb[sheet] if sheet in key_wb.sheetnames else None
        sub_ws = sub_wb[sheet] if sheet in sub_wb.sheetnames else None
        if key_ws is None:
            self.warn("answer key has no worksheet '%s'" % sheet)
        if sub_ws is None:
            self.warn("submission has no worksheet '%s'" % sheet)

        earned = 0.0
        maximum = 0.0
        for row, raw in self.column_values(cl, id_col):
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                continue
            rule_id = raw.strip() if isinstance(raw, str) else raw
            coord = self.parse_coord(raw)
            flags = cl.cell(row=row, column=flags_col).value if flags_col else None
            if isinstance(flags, str) and flags.strip().lower() == "manual":
                continue
            if key_ws is None:
                self.warn("%s.%s: no annotation; rule skipped" % (sheet, rule_id))
                continue
            key_cell = key_ws[coord]
            rule, err = self.parse_rule(self.annotation_text(key_cell))
            if rule is None:
                self.warn("%s.%s: %s; rule skipped" % (sheet, rule_id, err))
                continue
            kind = rule["kind"]
            if kind != "literal":
                self.warn("%s.%s: unknown rule kind '%s'; rule skipped" % (sheet, rule_id, kind))
                continue
            points = float(rule["points"])
            maximum += points
            if sub_ws is None:
                ok = False
            else:
                ok = self.values_equal(key_cell.value, sub_ws[coord].value)
            if ok:
                earned += points
            self.log("%s.%s: %s %s" % (sheet, rule_id, kind, "CORRECT" if ok else "INCORRECT"))
        return earned, maximum


def fmt(x):
    x = round(float(x), 2)
    if x == int(x):
        return str(int(x))
    s = ("%.2f" % x).rstrip("0").rstrip(".")
    return s


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sheeteval")
    parser.add_argument("answer_key")
    parser.add_argument("submission")
    parser.add_argument("--score-file", dest="score_file")
    parser.add_argument("--debug", "-d", action="store_true")
    parser.add_argument("--log", "-l", action="store_true")
    parser.add_argument("--quiet-warnings", dest="quiet_warnings", action="store_true")
    args = parser.parse_args(argv)
    try:
        earned, maximum = Grader(args).run()
        if args.score_file:
            with open(args.score_file, "w", encoding="utf-8") as f:
                f.write(fmt(earned) + "\n")
        sys.stdout.write("Assignment Score: %s / %s\n" % (fmt(earned), fmt(maximum)))
        return 0
    except FatalError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except Exception as e:
        if args.debug:
            traceback.print_exc(file=sys.stderr)
        else:
            sys.stderr.write("Error: %s\n" % (e or type(e).__name__))
        return 1


if __name__ == "__main__":
    sys.exit(main())
