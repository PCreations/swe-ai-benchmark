#!/usr/bin/env python3
"""sheeteval: grade a submission workbook against an answer-key workbook."""
import argparse
import datetime
import os
import re
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import formula_engine as fe  # noqa: E402

COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([1-9][0-9]*)$")
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_HEADERS = ("number", "cell-id", "id")


class FatalError(Exception):
    pass


class Grader:
    def __init__(self, args):
        self.args = args
        self.report_lines = []
        self._sections = 0
        self.check_mode = bool(getattr(args, "check_mode", False))
        self.check_total = 0
        self.check_passed = 0
        self._ea = [None, None]
        self.html_sections = []
        self._hcur = ("", "")

    # ---------- report ----------
    def cemit(self, line):
        """Check-mode output line (report always, stdout only with --detailed)."""
        if not self.check_mode:
            return
        self.report_lines.append(line)
        if getattr(self.args, "detailed", False):
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def emit(self, line):
        if self.check_mode:
            return
        self.report_lines.append(line)
        if getattr(self.args, "detailed", False):
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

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
    def find_header(ws, name):
        for cell in ws[1] if ws.max_row >= 1 else []:
            v = cell.value
            if isinstance(v, str) and v.strip().lower() == name:
                return cell.column
        return None

    def parse_threshold(self, sheet, raw):
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return None
        val = None
        if isinstance(raw, bool):
            val = None
        elif isinstance(raw, (int, float)):
            val = float(raw)
        else:
            try:
                val = float(str(raw).strip())
            except ValueError:
                val = None
        if val is None or val != val:
            self.warn("sheet '%s': non-numeric min-score %r; threshold ignored" % (sheet, raw))
            return None
        return val

    def parse_flags(self, sheet, rule_id, raw):
        """Return a set of recognized flag letters (subset of {'F','C','M'})."""
        if raw is None:
            return set()
        s = str(raw).strip()
        if not s:
            return set()
        if s.lower() == "manual":
            return {"M"}
        found = set()
        bad = []
        for ch in s.upper():
            if ch in "FCM":
                found.add(ch)
            elif ch.isspace() or ch in ",;|+":
                continue
            else:
                bad.append(ch)
        if bad:
            self.warn("%s.%s: unrecognized flag character(s) %r in flags %r; ignored"
                      % (sheet, rule_id, "".join(bad), s))
        return found

    def parse_depends(self, sheet, rule_id, deps, sheet_coords=None):
        """Return list of (display, coord-or-None)."""
        if deps is None:
            return []
        if isinstance(deps, str):
            deps = [d for d in re.split(r"[,\s;]+", deps) if d]
        elif not isinstance(deps, (list, tuple)):
            deps = [deps]
        out = []
        for d in deps:
            text = str(d).strip() if d is not None else str(d)
            ref = text
            if "!" in ref:
                qual, _, rest = ref.rpartition("!")
                qual = qual.strip()
                if len(qual) >= 2 and qual[0] == qual[-1] == "'":
                    qual = qual[1:-1].replace("''", "'")
                ref = rest if qual == sheet else None
            try:
                coord = self.parse_coord(ref.replace("$", "")) if ref is not None else None
            except ValueError:
                coord = None
            if coord is None or (sheet_coords is not None and coord not in sheet_coords):
                self.warn("%s.%s: dependency %r references a cell not on current sheet; "
                          "treated as unmet"
                          % (sheet, rule_id, d))
                out.append((coord or text, None))
            else:
                out.append((coord, coord))
        return out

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
        rule = dict(rule)
        if "alternates" in data:
            rule["alternates"] = data["alternates"]
        for extra in ("scenarios", "fail-template"):
            if extra in data:
                rule[extra] = data[extra]
        return rule, None

    @staticmethod
    def is_number(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    @classmethod
    def compare(cls, expected, actual, tolerance):
        if tolerance is not None and cls.is_number(expected) and cls.is_number(actual):
            try:
                return abs(float(expected) - float(actual)) <= tolerance
            except (OverflowError, ValueError):
                return False
        return cls.values_equal(expected, actual)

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
        self._paths = (key_path, sub_path)
        self._formula_wbs = None
        self._evaluators = {}

        manifest = key_wb["EvalManifest"]
        col = self.find_column(manifest, MANIFEST_HEADERS)
        min_col = self.find_header(manifest, "min-score")
        msg_col = self.find_header(manifest, "threshold-message")
        sheets = []
        if col is not None:
            for row, v in self.column_values(manifest, col):
                if v is None or (isinstance(v, str) and not v.strip()):
                    continue
                name = str(v).strip() if isinstance(v, str) else str(v)
                threshold = None
                if min_col is not None:
                    raw = manifest.cell(row=row, column=min_col).value
                    threshold = self.parse_threshold(name, raw)
                message = None
                if msg_col is not None:
                    m = manifest.cell(row=row, column=msg_col).value
                    if m is not None and str(m).strip():
                        message = str(m).strip()
                if threshold is not None and message is None:
                    message = "Minimum score not met."
                sheets.append((name, threshold, message))

        total_earned = 0.0
        total_max = 0.0
        for sheet, threshold, message in sheets:
            e, m = self.grade_sheet(key_wb, sub_wb, sheet, threshold, message)
            total_earned += e
            total_max += m
        if self.check_mode:
            self.check_summary = "Total: %d / %d passed" % (self.check_passed, self.check_total)
            self.report_lines.append(self.check_summary)
            return total_earned, total_max
        if self._sections:
            self.emit("")
        self.emit("Total: %s / %s" % (fmt(total_earned), fmt(total_max)))
        return total_earned, total_max

    def rule_options(self, sheet, rule_id, rule):
        tol = rule.get("tolerance")
        if tol is not None:
            raw_tol = tol
            if isinstance(tol, bool):
                tol = None
            elif not isinstance(tol, (int, float)):
                try:
                    tol = float(str(tol).strip())
                except ValueError:
                    tol = None
            if tol is None or tol != tol:
                self.warn("%s.%s: invalid tolerance %r; tolerance ignored" % (sheet, rule_id, raw_tol))
                tol = None
            elif tol < 0:
                self.warn("%s.%s: negative tolerance %r; tolerance ignored" % (sheet, rule_id, raw_tol))
                tol = None
            else:
                tol = float(tol)
        mode = rule.get("mode")
        if mode is None:
            mode = "award"
        else:
            m = mode.strip().lower() if isinstance(mode, str) else None
            if m in ("award", "penalty"):
                mode = m
            else:
                self.warn("%s.%s: unrecognized mode %r; defaulting to 'award'" % (sheet, rule_id, mode))
                mode = "award"
        return tol, mode

    def check_alternates(self, sheet, rule_id, alternates, key_ws, actual, tol):
        if alternates is None:
            return False
        if not isinstance(alternates, (list, tuple)):
            alternates = [alternates]
        for alt in alternates:
            try:
                ref = self.parse_coord(alt)
                expected = key_ws[ref].value
            except Exception:
                self.warn("%s.%s: alternate cell reference %r could not be found or resolved; "
                          "alternate skipped" % (sheet, rule_id, alt))
                continue
            if self.compare(expected, actual, tol):
                return True
        return False

    # ---------- formula kinds ----------
    def formula_workbooks(self):
        if self._formula_wbs is None:
            from openpyxl import load_workbook
            self._formula_wbs = (load_workbook(self._paths[0], data_only=False),
                                 load_workbook(self._paths[1], data_only=False))
        return self._formula_wbs

    def evaluator(self, which):
        ev = self._evaluators.get(which)
        if ev is None:
            key_f, sub_f = self.formula_workbooks()
            ev = fe.Evaluator(key_f if which == "key" else sub_f)
            self._evaluators[which] = ev
        return ev

    def formula_at(self, which, sheet, coord):
        key_f, sub_f = self.formula_workbooks()
        wb = key_f if which == "key" else sub_f
        if sheet not in wb.sheetnames:
            return None
        return fe.formula_text(wb[sheet][coord].value)

    def formula_warning(self, sheet, rule_id, coord, err):
        loc = "%s!%s" % (sheet, coord)
        if isinstance(err, fe.UnsupportedFunction):
            where = err.cell or loc
            self.warn("%s.%s: unsupported function '%s' in formula at cell %s; rule scores 0"
                      % (sheet, rule_id, err.name, where))
        elif isinstance(err, fe.CircularReference):
            self.warn("%s.%s: circular reference detected while evaluating cell %s (via %s); "
                      "rule scores 0" % (sheet, rule_id, loc, err.cell))
        else:
            self.warn("%s.%s: malformed formula at cell %s (%s); rule scores 0"
                      % (sheet, rule_id, loc, err))

    def expected_computed(self, sheet, key_ws, coord):
        """Expected value for a computed rule: cached key value, else evaluated key formula."""
        val = key_ws[coord].value
        if val is None:
            f = self.formula_at("key", sheet, coord)
            if f is not None:
                val = self.evaluator("key").evaluate_cell(sheet, coord)
        return val

    def grade_formula_rule(self, sheet, rule_id, kind, coord, rule, key_ws, sub_ws, tol):
        """Return True/False for a graded outcome, or None for an error (scores 0)."""
        alternates = rule.get("alternates") if "alternates" in rule else None
        if alternates is not None and not isinstance(alternates, (list, tuple)):
            alternates = [alternates]
        alt_coords = []
        for alt in alternates or []:
            try:
                alt_coords.append(self.parse_coord(alt))
            except Exception:
                alt_coords.append(None)
                self.warn("%s.%s: alternate cell reference %r could not be found or resolved; "
                          "alternate skipped" % (sheet, rule_id, alt))
        if kind == "expression":
            expected = self.formula_at("key", sheet, coord)
            if expected is None:
                self.warn("%s.%s: answer key cell %s has no formula for 'expression' rule; "
                          "rule scores 0" % (sheet, rule_id, coord))
                return None
            if sub_ws is None:
                return False
            actual = self.formula_at("sub", sheet, coord)
            self._ea = [expected, actual]
            if actual is None:
                return False
            norm = fe.normalize(actual)
            if fe.normalize(expected) == norm:
                return True
            for ac in alt_coords:
                if ac is None:
                    continue
                alt_f = self.formula_at("key", sheet, ac)
                if alt_f is None:
                    self.warn("%s.%s: alternate cell %s has no formula; alternate skipped"
                              % (sheet, rule_id, ac))
                    continue
                if fe.normalize(alt_f) == norm:
                    return True
            return False
        # computed
        if sub_ws is None:
            return False
        actual_f = self.formula_at("sub", sheet, coord)
        if actual_f is None:
            return False
        try:
            actual = self.evaluator("sub").evaluate_formula(actual_f, sheet, coord)
        except fe.FormulaError as e:
            self.formula_warning(sheet, rule_id, coord, e)
            return None
        except RecursionError:
            self.formula_warning(sheet, rule_id, coord,
                                 fe.CircularReference("%s!%s" % (sheet, coord)))
            return None
        if isinstance(actual, fe.XLError):
            return False
        try:
            expected = self.expected_computed(sheet, key_ws, coord)
        except (fe.FormulaError, RecursionError) as e:
            self.warn("%s.%s: answer key formula at cell %s could not be evaluated (%s); "
                      "rule scores 0" % (sheet, rule_id, coord, e))
            return None
        self._ea = [expected, actual]
        if self.compare_computed(expected, actual, tol):
            return True
        for ac in alt_coords:
            if ac is None:
                continue
            try:
                exp = self.expected_computed(sheet, key_ws, ac)
            except (fe.FormulaError, RecursionError):
                self.warn("%s.%s: alternate cell %s could not be evaluated; alternate skipped"
                          % (sheet, rule_id, ac))
                continue
            if self.compare_computed(exp, actual, tol):
                return True
        return False

    # ---------- cross-reference kinds ----------
    def parse_alternates(self, sheet, rule_id, rule):
        alternates = rule.get("alternates") if "alternates" in rule else None
        if alternates is not None and not isinstance(alternates, (list, tuple)):
            alternates = [alternates]
        out = []
        for alt in alternates or []:
            try:
                out.append(self.parse_coord(alt))
            except Exception:
                self.warn("%s.%s: alternate cell reference %r could not be found or resolved; "
                          "alternate skipped" % (sheet, rule_id, alt))
        return out

    @staticmethod
    def cell_exists(ws, coord):
        from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
        col, row = coordinate_from_string(coord)
        return row <= ws.max_row and column_index_from_string(col) <= ws.max_column

    def submission_value(self, sheet, sub_ws, coord):
        """Displayed value of a submission cell; evaluated if it is an uncached formula."""
        val = sub_ws[coord].value
        if val is None and self.formula_at("sub", sheet, coord) is not None:
            val = self.evaluator("sub").evaluate_cell(sheet, coord)
        return val

    @staticmethod
    def is_truthy(v):
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return v != 0
        if isinstance(v, str):
            return v.strip().lower() in ("true", "yes")
        return False

    def eval_or_warn(self, fn, sheet, rule_id, coord):
        """Run fn(); on evaluation failure emit a warning and return (False, None)."""
        try:
            return True, fn()
        except fe.FormulaError as e:
            self.formula_warning(sheet, rule_id, coord, e)
        except RecursionError:
            self.formula_warning(sheet, rule_id, coord,
                                 fe.CircularReference("%s!%s" % (sheet, coord)))
        return False, None

    def grade_cross_rule(self, sheet, rule_id, kind, coord, rule, key_ws, sub_ws, tol):
        """Return True/False for a graded outcome, or None for an error (scores 0)."""
        if kind == "boolean":
            if sub_ws is None:
                return False
            try:
                val = self.submission_value(sheet, sub_ws, coord)
            except (fe.FormulaError, RecursionError):
                return False
            self._ea[1] = val
            return self.is_truthy(val)

        if kind == "result":
            target = rule.get("target")
            try:
                tcoord = self.parse_coord(str(target).strip())
                if not self.cell_exists(key_ws, tcoord):
                    raise ValueError(target)
            except Exception:
                self.warn("%s.%s: target cell %r does not exist in the answer key; "
                          "rule scores 0" % (sheet, rule_id, target))
                return None
            alt_coords = self.parse_alternates(sheet, rule_id, rule)
            if sub_ws is None:
                return False
            try:
                actual = self.submission_value(sheet, sub_ws, coord)
            except (fe.FormulaError, RecursionError):
                return False
            self._ea[1] = actual
            if isinstance(actual, fe.XLError):
                return False
            for i, tc in enumerate([tcoord] + alt_coords):
                if i > 0 and not self.cell_exists(key_ws, tc):
                    self.warn("%s.%s: alternate cell reference %r could not be found or "
                              "resolved; alternate skipped" % (sheet, rule_id, tc))
                    continue
                try:
                    expected = self.expected_computed(sheet, key_ws, tc)
                except (fe.FormulaError, RecursionError) as e:
                    self.warn("%s.%s: answer key cell %s could not be evaluated (%s); "
                              "skipped" % (sheet, rule_id, tc, e))
                    continue
                if i == 0:
                    self._ea[0] = expected
                if isinstance(expected, fe.XLError):
                    continue
                if self.compare(expected, actual, tol):
                    return True
            return False

        # reference / reference_expr
        key_formula = self.formula_at("key", sheet, coord)
        if key_formula is None:
            self.warn("%s.%s: answer key cell %s has no formula for '%s' rule; "
                      "rule scores 0" % (sheet, rule_id, coord, kind))
            return None
        alt_coords = self.parse_alternates(sheet, rule_id, rule)
        if sub_ws is None:
            return False
        sub_formula = self.formula_at("sub", sheet, coord)
        if kind == "reference_expr" and sub_formula is None:
            return False
        ev = self.evaluator("sub")
        if sub_formula is not None:
            ok, actual = self.eval_or_warn(lambda: ev.evaluate_cell(sheet, coord),
                                           sheet, rule_id, coord)
            if not ok:
                return None
        else:
            actual = sub_ws[coord].value
        if isinstance(actual, fe.XLError):
            return False
        ok, expected = self.eval_or_warn(lambda: ev.evaluate_formula(key_formula, sheet, coord),
                                         sheet, rule_id, coord)
        if not ok:
            return None
        self._ea = [expected, actual]
        if not isinstance(expected, fe.XLError) and self.compare_computed(expected, actual, tol):
            return True
        for ac in alt_coords:
            alt_f = self.formula_at("key", sheet, ac)
            if alt_f is None:
                self.warn("%s.%s: alternate cell %s has no formula; alternate skipped"
                          % (sheet, rule_id, ac))
                continue
            ok, exp = self.eval_or_warn(lambda: ev.evaluate_formula(alt_f, sheet, coord),
                                        sheet, rule_id, ac)
            if not ok:
                continue
            if not isinstance(exp, fe.XLError) and self.compare_computed(exp, actual, tol):
                return True
        return False

    @classmethod
    def compare_computed(cls, expected, actual, tol):
        """Compare a computed result; comparison results are truthy numerics (TRUE==1, FALSE==0)."""
        def num(v):
            return (1 if v else 0) if isinstance(v, bool) else v
        if isinstance(expected, bool) != isinstance(actual, bool) and \
                cls.is_number(num(expected)) and cls.is_number(num(actual)):
            return cls.compare(num(expected), num(actual), tol)
        return cls.compare(expected, actual, tol)

    # ---------- scenario kind ----------
    def parse_tolerance_value(self, sheet, rule_id, raw, what="tolerance"):
        if raw is None:
            return None
        val = None
        if not isinstance(raw, bool):
            if isinstance(raw, (int, float)):
                val = float(raw)
            else:
                try:
                    val = float(str(raw).strip())
                except ValueError:
                    val = None
        if val is None or val != val or val < 0:
            self.warn("%s.%s: invalid %s %r; ignored" % (sheet, rule_id, what, raw))
            return None
        return val

    def parse_override_ref(self, sheet, ref):
        text = str(ref).strip()
        target_sheet = sheet
        if "!" in text:
            qual, _, text = text.rpartition("!")
            qual = qual.strip()
            if len(qual) >= 2 and qual[0] == qual[-1] == "'":
                qual = qual[1:-1].replace("''", "'")
            target_sheet = qual
        coord = self.parse_coord(text.replace("$", ""))
        from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
        col, row = coordinate_from_string(coord)
        return (target_sheet, column_index_from_string(col), row)

    def scenario_cases(self, sheet, rule_id, rule):
        """Return list of valid (name, input, output, tolerance-raw, template)."""
        scen = rule.get("scenarios")
        cases = []
        if isinstance(scen, dict):
            items = list(scen.items())
        elif isinstance(scen, list):
            items = []
            for i, c in enumerate(scen):
                if isinstance(c, dict) and len(c) == 1 and isinstance(list(c.values())[0], dict) \
                        and "input" not in c and "output" not in c:
                    items.append(list(c.items())[0])
                else:
                    name = c.get("name", "case%d" % (i + 1)) if isinstance(c, dict) else \
                        "case%d" % (i + 1)
                    items.append((name, c))
        else:
            self.warn("%s.%s: 'scenario' rule has no valid 'scenarios' mapping; rule scores 0"
                      % (sheet, rule_id))
            return cases
        for name, case in items:
            if not isinstance(case, dict) or "input" not in case or "output" not in case:
                self.warn("%s.%s: scenario case '%s' missing input/output; case skipped"
                          % (sheet, rule_id, name))
                continue
            cases.append((str(name), case.get("input"), case.get("output"),
                          case.get("tolerance"), case.get("fail-template")))
        if not cases:
            self.warn("%s.%s: no valid scenario cases; rule scores 0" % (sheet, rule_id))
        return cases

    def grade_scenario(self, sheet, rule_id, coord, rule, sub_ws, tol, cases):
        """Return list of (ok, expected, actual) per case, or None if the rule errors."""
        if self.formula_at("key", sheet, coord) is None:
            self.warn("%s.%s: answer key cell %s has no formula for 'scenario' rule; "
                      "rule scores 0" % (sheet, rule_id, coord))
            return None
        sub_f = self.formula_at("sub", sheet, coord) if sub_ws is not None else None
        results = []
        for name, inp, out, tol_raw, _tpl in cases:
            if sub_f is None:
                results.append((False, out, None))
                continue
            ctol = tol
            if tol_raw is not None:
                t = self.parse_tolerance_value(sheet, rule_id, tol_raw,
                                               "tolerance for scenario case '%s'" % name)
                if t is not None:
                    ctol = t
            _key_f, sub_wb = self.formula_workbooks()
            ev = fe.Evaluator(sub_wb)
            if isinstance(inp, dict):
                for ref, val in inp.items():
                    try:
                        ev.overrides[self.parse_override_ref(sheet, ref)] = val
                    except Exception:
                        self.warn("%s.%s: scenario case '%s' has invalid input cell %r; ignored"
                                  % (sheet, rule_id, name, ref))
            elif inp is not None:
                self.warn("%s.%s: scenario case '%s' input is not a mapping; ignored"
                          % (sheet, rule_id, name))
            ok, actual = self.eval_or_warn(lambda: ev.evaluate_formula(sub_f, sheet, coord),
                                           sheet, rule_id, coord)
            if not ok or isinstance(actual, fe.XLError):
                results.append((False, out, actual if ok else None))
                continue
            results.append((self.compare_computed(out, actual, ctol), out, actual))
        return results

    # ---------- feedback templates ----------
    PLACEHOLDER_RE = re.compile(
        r"\$(expected|actual|(?:(?:'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_.]*)!)?[A-Za-z]{1,3}[0-9]+)")

    @staticmethod
    def render_value(v):
        if v is None:
            return ""
        if isinstance(v, bool):
            return "TRUE" if v else "FALSE"
        if isinstance(v, (int, float)):
            return fmt(v)
        if isinstance(v, fe.XLError):
            return str(v.code)
        return str(v)

    def render_template(self, sheet, rule_id, template, expected, actual, sub_wb):
        template = str(template)

        def sub(m):
            tok = m.group(1)
            if tok == "expected":
                return self.render_value(expected)
            if tok == "actual":
                return self.render_value(actual)
            try:
                tsheet, col, row = self.parse_override_ref(sheet, tok)
            except Exception:
                return m.group(0)
            ws = sub_wb[tsheet] if tsheet in sub_wb.sheetnames else None
            if ws is None or row > ws.max_row or col > ws.max_column:
                self.warn("%s.%s: placeholder '$%s' not found in submission; "
                          "substituted with empty string" % (sheet, rule_id, tok))
                return ""
            return self.render_value(ws.cell(row=row, column=col).value)
        return self.PLACEHOLDER_RE.sub(sub, template)

    # ---------- check-mode helpers ----------
    def parse_expected_outcome(self, sheet, rule_id, raw):
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return "pass"
        v = str(raw).strip().lower()
        if v in ("pass", "fail"):
            return v
        self.warn("%s.%s: unrecognized expected-outcome %r; defaulting to 'pass'"
                  % (sheet, rule_id, raw))
        return "pass"

    def parse_expected_points(self, sheet, rule_id, raw):
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return None
        val = None
        if not isinstance(raw, bool):
            if isinstance(raw, (int, float)):
                val = float(raw)
            else:
                try:
                    val = float(str(raw).strip())
                except ValueError:
                    val = None
        if val is None or val != val:
            self.warn("%s.%s: non-numeric expected-points %r; expected-points check ignored"
                      % (sheet, rule_id, raw))
            return None
        return val

    def grade_sheet(self, key_wb, sub_wb, sheet, threshold=None, message=None):
        check_mode = self.check_mode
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
        name_col = self.find_header(cl, "check-name")
        eo_col = self.find_header(cl, "expected-outcome")
        fm_col = self.find_header(cl, "fail-message")
        ep_col = self.find_header(cl, "expected-points")

        key_ws = key_wb[sheet] if sheet in key_wb.sheetnames else None
        sub_ws = sub_wb[sheet] if sheet in sub_wb.sheetnames else None
        if key_ws is None:
            self.warn("answer key has no worksheet '%s'" % sheet)
        if sub_ws is None:
            self.warn("submission has no worksheet '%s'" % sheet)

        hsec = {"name": sheet, "rows": [], "threshold": None, "subtotal": ""}
        self.html_sections.append(hsec)

        def hrow(cells):
            hsec["rows"].append(("row", list(self._hcur) + [html_escape(c) for c in cells]))

        def hfeedback(text):
            hsec["rows"].append(("feedback", text))

        if not check_mode:
            if self._sections:
                self.emit("")
            self._sections += 1
            self.emit("Sheet '%s':" % sheet)
        deferred = threshold is not None and not check_mode
        rule_lines = []

        def rule_line(line):
            if deferred:
                rule_lines.append(line)
            else:
                self.emit(line)

        checks = []  # (name, passed)
        check_passed = 0

        def add_check(name, base_ok, got, eo, ep, feedback):
            nonlocal check_passed
            passed = base_ok if eo == "pass" else not base_ok
            if ep is not None and float(got) != ep:
                passed = False
            checks.append((name, passed))
            hrow([name, "PASS" if passed else "FAIL",
                  "" if passed or feedback is None else feedback])
            if passed:
                check_passed += 1
            self.cemit("%s: %s" % ("PASS" if passed else "FAIL", name))
            if not passed and feedback is not None:
                self.cemit("    Feedback: %s" % feedback)

        earned = 0.0
        maximum = 0.0
        outcomes = {}  # coord -> True if fully evaluated and CORRECT
        halted = False
        sheet_coords = set()
        for _r, _raw in self.column_values(cl, id_col):
            try:
                sheet_coords.add(self.parse_coord(_raw))
            except ValueError:
                pass
        for row, raw in self.column_values(cl, id_col):
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                continue
            rule_id = raw.strip() if isinstance(raw, str) else raw
            coord = self.parse_coord(raw)
            flags = cl.cell(row=row, column=flags_col).value if flags_col else None
            flagset = self.parse_flags(sheet, rule_id, flags)
            if "M" in flagset:
                continue
            fatal = "F" in flagset
            label = "[concealed]" if "C" in flagset else rule_id
            if "C" in flagset:
                hcell = '[concealed]<span class="hint" style="display:none">%s</span>' \
                    % html_escape(coord)
            else:
                hcell = html_escape(rule_id)
            self._hcur = (html_escape(rule_id), hcell)
            if key_ws is None:
                self.warn("%s.%s: no annotation; rule skipped" % (sheet, rule_id))
                continue
            key_cell = key_ws[coord]
            rule, err = self.parse_rule(self.annotation_text(key_cell))
            if rule is None:
                self.warn("%s.%s: %s; rule skipped" % (sheet, rule_id, err))
                continue
            kind = rule["kind"]
            if kind not in ("literal", "expression", "computed", "reference",
                            "reference_expr", "result", "boolean", "scenario"):
                self.warn("%s.%s: unknown rule kind '%s'; rule skipped" % (sheet, rule_id, kind))
                continue
            if kind == "result" and (rule.get("target") is None or
                                     (isinstance(rule.get("target"), str)
                                      and not rule.get("target").strip())):
                self.warn("%s.%s: 'result' rule has no 'target'; rule skipped" % (sheet, rule_id))
                continue
            points = float(rule["points"])
            template = rule.get("fail-template")
            if template is not None and not isinstance(template, str):
                template = str(template)

            # check-mode metadata
            cname = eo = ep = fmsg = None
            if check_mode:
                if name_col:
                    v = cl.cell(row=row, column=name_col).value
                    if v is not None and str(v).strip():
                        cname = str(v).strip()
                if cname is None:
                    cname = "%s.%s" % (sheet, rule_id)
                eo = self.parse_expected_outcome(
                    sheet, rule_id, cl.cell(row=row, column=eo_col).value if eo_col else None)
                ep = self.parse_expected_points(
                    sheet, rule_id, cl.cell(row=row, column=ep_col).value if ep_col else None)
                if fm_col:
                    v = cl.cell(row=row, column=fm_col).value
                    if v is not None and str(v).strip():
                        fmsg = str(v)
            cases = None
            if kind == "scenario":
                cases = self.scenario_cases(sheet, rule_id, rule)

            def feedback(tpl, expected, actual):
                t = fmsg if fmsg is not None else tpl
                if t is None:
                    return None
                return self.render_template(sheet, rule_id, t, expected, actual, sub_wb)

            def fail_all(note_feedback=True):
                """Emit failing checks for a rule that was not graded (skipped/prereq)."""
                if not check_mode:
                    return
                if cases is not None:
                    for cn, _i, out, _t, ctpl in cases:
                        add_check("%s.%s" % (cname, cn), False, 0.0, eo, ep,
                                  feedback(ctpl if ctpl is not None else template, out, None)
                                  if note_feedback else None)
                else:
                    add_check(cname, False, 0.0, eo, ep,
                              feedback(template, None, None) if note_feedback else None)

            if halted:
                outcomes.pop(coord, None)
                maximum += abs(points)
                self.log("%s.%s: %s SKIPPED" % (sheet, rule_id, kind))
                rule_line("  [SKIPPED] %s %s: %s / %s"
                          % (rule_id, label, fmt(0), fmt(abs(points))))
                if not check_mode:
                    hrow(["SKIPPED", fmt(0), fmt(abs(points))])
                if check_mode:
                    # skipped rules always count as failed checks
                    for n in ([("%s.%s" % (cname, c[0])) for c in cases]
                              if cases is not None else [cname]):
                        checks.append((n, False))
                        hrow([n, "FAIL", ""])
                        self.cemit("FAIL: %s" % n)
                continue
            tol, mode = self.rule_options(sheet, rule_id, rule)
            deps = self.parse_depends(sheet, rule_id, rule.get("depends"),
                                      sheet_coords)
            unmet = None
            for disp, dcoord in deps:
                if dcoord is None or not outcomes.get(dcoord, False):
                    unmet = disp
                    break
            if unmet is not None:
                outcomes.pop(coord, None)
                maximum += abs(points)
                self.log("%s.%s: %s PREREQ (requires %s)" % (sheet, rule_id, kind, unmet))
                rule_line("  [PREREQ] %s %s: %s / %s (requires %s)"
                          % (rule_id, label, fmt(0), fmt(abs(points)), unmet))
                if not check_mode:
                    hrow(["PREREQ", fmt(0), fmt(abs(points))])
                fail_all()
                # A gated rule's outcome is not CORRECT: a fatal flag halts the sheet.
                if fatal:
                    halted = True
                continue

            def case_got(ok):
                if mode == "penalty":
                    return 0.0 if ok else -abs(points)
                return points if ok else 0.0

            self._ea = [key_cell.value, sub_ws[coord].value if sub_ws is not None else None]
            if kind == "scenario":
                results = self.grade_scenario(sheet, rule_id, coord, rule, sub_ws, tol, cases) \
                    if cases else None
                if results is None:
                    results = [(False, c[2], None) for c in cases]
                    ok = None
                else:
                    ok = all(r[0] for r in results)
                first_fail = next((i for i, r in enumerate(results) if not r[0]), None)
                if first_fail is not None:
                    self._ea = [results[first_fail][1], results[first_fail][2]]
                if check_mode:
                    for (cn, _i, _o, _t, ctpl), (cok, cexp, cact) in zip(cases, results):
                        add_check("%s.%s" % (cname, cn), cok, case_got(cok), eo, ep,
                                  feedback(ctpl if ctpl is not None else template, cexp, cact))
            elif kind in ("expression", "computed", "reference", "reference_expr",
                          "result", "boolean"):
                if kind in ("expression", "computed"):
                    grader_fn = self.grade_formula_rule
                else:
                    grader_fn = self.grade_cross_rule
                ok = grader_fn(sheet, rule_id, kind, coord, rule, key_ws, sub_ws, tol)
            elif sub_ws is None:
                ok = False
            else:
                actual = sub_ws[coord].value
                ok = self.compare(key_cell.value, actual, tol)
                if not ok and "alternates" in rule:
                    ok = self.check_alternates(sheet, rule_id, rule.get("alternates"),
                                               key_ws, actual, tol)
            exp_v, act_v = self._ea
            if ok is None:
                possible = abs(points) if mode == "penalty" else points
                if mode != "penalty":
                    maximum += points
                outcomes[coord] = False
                self.log("%s.%s: %s ERROR" % (sheet, rule_id, kind))
                rule_line("  [INCORRECT] %s %s: %s / %s"
                          % (rule_id, label, fmt(0), fmt(possible)))
                if not check_mode:
                    hrow(["INCORRECT", fmt(0), fmt(possible)])
                if template is not None and not check_mode:
                    fb = self.render_template(sheet, rule_id, template, exp_v, act_v, sub_wb)
                    rule_line("    Feedback: %s" % fb)
                    hfeedback(fb)
                if check_mode and kind != "scenario":
                    add_check(cname, False, 0.0, eo, ep, feedback(template, exp_v, act_v))
                if fatal:
                    halted = True
                continue
            got = case_got(ok)
            if mode == "penalty":
                possible = abs(points)
            else:
                possible = points
                maximum += points
            earned += got
            outcome = "CORRECT" if ok else "INCORRECT"
            self.log("%s.%s: %s %s" % (sheet, rule_id, kind, outcome))
            outcomes[coord] = bool(ok)
            rule_line("  [%s] %s %s: %s / %s" % (outcome, rule_id, label, fmt(got), fmt(possible)))
            if not check_mode:
                hrow([outcome, fmt(got), fmt(possible)])
            if not ok and template is not None and not check_mode:
                fb = self.render_template(sheet, rule_id, template, exp_v, act_v, sub_wb)
                rule_line("    Feedback: %s" % fb)
                hfeedback(fb)
            if check_mode and kind != "scenario":
                add_check(cname, bool(ok), got, eo, ep, feedback(template, exp_v, act_v))
            if fatal and not ok:
                halted = True
        if check_mode:
            if threshold is not None and earned < threshold:
                earned = 0.0
                check_passed = 0
                self.cemit(message)
                hsec["threshold"] = message
            self.check_total += len(checks)
            self.check_passed += check_passed
            self.cemit("%s: %d / %d passed" % (sheet, check_passed, len(checks)))
            hsec["subtotal"] = "%s: %d / %d passed" % (sheet, check_passed, len(checks))
            return earned, maximum
        if deferred:
            if earned < threshold:
                earned = 0.0
                self.emit("  %s" % message)
                hsec["threshold"] = message
            else:
                for line in rule_lines:
                    self.emit(line)
        self.emit("Sheet '%s': %s / %s" % (sheet, fmt(earned), fmt(maximum)))
        hsec["subtotal"] = "Sheet '%s': %s / %s" % (sheet, fmt(earned), fmt(maximum))
        return earned, maximum

    def render_html(self, total_text):
        out = ["<!DOCTYPE html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
               "<title>sheeteval report</title>", "</head>", "<body>"]
        if self.check_mode:
            heads = ("Rule ID", "Cell", "Check Name", "Result", "Fail Message")
        else:
            heads = ("Rule ID", "Cell", "Outcome", "Earned", "Possible")
        for sec in self.html_sections:
            out.append('<section class="sheet">')
            out.append("<h2>%s</h2>" % html_escape(sec["name"]))
            if sec["threshold"] is not None:
                out.append('<p class="threshold">%s</p>' % html_escape(sec["threshold"]))
            else:
                out.append("<table>")
                out.append("<tr>%s</tr>" % "".join("<th>%s</th>" % h for h in heads))
                for kind, data in sec["rows"]:
                    if kind == "row":
                        out.append("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in data))
                    else:
                        out.append('<tr class="feedback"><td colspan="5">%s</td></tr>'
                                   % html_escape(data))
                out.append("</table>")
            out.append('<p class="subtotal">%s</p>' % html_escape(sec["subtotal"]))
            out.append("</section>")
        out.append('<p class="total">%s</p>' % html_escape(total_text))
        out += ["</body>", "</html>"]
        return "\n".join(out) + "\n"


def html_escape(s):
    import html
    return html.escape(str(s), quote=False)


def fmt(x):
    x = round(float(x), 2)
    if x == 0:
        return "0"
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
    parser.add_argument("--report-file", dest="report_file")
    parser.add_argument("--detailed", action="store_true")
    parser.add_argument("--quiet-warnings", dest="quiet_warnings", action="store_true")
    parser.add_argument("--check-mode", "-C", dest="check_mode", action="store_true")
    parser.add_argument("--html-file", dest="html_file")
    args = parser.parse_args(argv)
    try:
        grader = Grader(args)
        earned, maximum = grader.run()
        if args.report_file:
            try:
                with open(args.report_file, "w", encoding="utf-8", newline="\n") as f:
                    for line in grader.report_lines:
                        f.write(line + "\n")
            except OSError as e:
                raise FatalError("cannot write report file '%s': %s"
                                 % (args.report_file, e.strerror or e))
        if args.score_file:
            with open(args.score_file, "w", encoding="utf-8") as f:
                if args.check_mode:
                    f.write("%d\n" % grader.check_passed)
                else:
                    f.write(fmt(earned) + "\n")
        if args.html_file:
            if args.check_mode:
                total_text = grader.check_summary
            else:
                total_text = "Total: %s / %s" % (fmt(earned), fmt(maximum))
            try:
                with open(args.html_file, "w", encoding="utf-8", newline="\n") as f:
                    f.write(grader.render_html(total_text))
            except OSError as e:
                raise FatalError("cannot write HTML file '%s': %s"
                                 % (args.html_file, e.strerror or e))
        if args.check_mode:
            sys.stdout.write(grader.check_summary + "\n")
            return 0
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
