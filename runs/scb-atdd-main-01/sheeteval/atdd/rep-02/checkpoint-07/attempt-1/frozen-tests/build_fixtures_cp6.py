"""Generator for checkpoint-6 fixtures (check mode, scenario rules,
fail-template feedback).

Not collected by pytest. Generated files are committed in ./data. Re-run with:

    python tests/acceptance/build_fixtures_cp6.py
"""
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment

DATA = Path(__file__).parent / "data"

CL_HEADER = ["number", "flags", "check-name", "expected-outcome", "fail-message",
             "expected-points"]


def ann(kind, points=1, mode=None, depends=None, extra=""):
    text = f"rule:\n  kind: {kind}\n  points: {points}\n"
    if mode is not None:
        text += f"  mode: {mode}\n"
    if depends is not None:
        text += "  depends: [" + ", ".join(f'"{d}"' for d in depends) + "]\n"
    return text + extra


def make_key(path, sheets, manifest_header=("name",), manifest_rows=None):
    """sheets: name -> {"cells": {...}, "rules": [(coord, value, ann, row_dict)]}.

    row_dict keys: flags, check-name, expected-outcome, fail-message, expected-points.
    """
    wb = Workbook()
    wb.remove(wb.active)
    m = wb.create_sheet("EvalManifest")
    m.append(list(manifest_header))
    rows = manifest_rows if manifest_rows is not None else [(n,) for n in sheets]
    for r in rows:
        m.append(list(r))
    for name, spec in sheets.items():
        ws = wb.create_sheet(name)
        for coord, value in spec.get("cells", {}).items():
            ws[coord] = value
        cl = wb.create_sheet(f"{name}_Checklist")
        cl.append(CL_HEADER)
        for coord, value, a, row in spec["rules"]:
            if value is not None:
                ws[coord] = value
            ws[coord].comment = Comment(a, "instructor")
            cl.append([coord] + [row.get(h) for h in CL_HEADER[1:]])
    wb.save(path)


def make_sub(path, sheets):
    wb = Workbook()
    wb.remove(wb.active)
    for name, cells in sheets.items():
        ws = wb.create_sheet(name)
        for coord, value in cells.items():
            ws[coord] = value
    wb.save(path)


L = "literal"


def build():
    DATA.mkdir(exist_ok=True)

    # --- basic check-mode semantics ---------------------------------------
    s1 = [
        ("A1", 5, ann(L, 2), {}),                                          # PASS Sheet1.A1
        ("A2", 5, ann(L, 1), {"check-name": "wrong_one"}),                # FAIL
        ("A3", 5, ann(L, 1), {"check-name": "expect_fail",
                              "expected-outcome": "fail"}),              # PASS (inverted)
        ("A4", 5, ann(L, 1), {"check-name": "unexpected_pass",
                              "expected-outcome": "fail"}),              # FAIL
        ("A5", 5, ann(L, 2), {"check-name": "pts_ok",
                              "expected-points": 2.0}),                  # PASS
        ("A6", 5, ann(L, 2), {"check-name": "pts_bad",
                              "expected-points": 1}),                    # FAIL
        ("A7", 5, ann(L, 2, mode="penalty"),
         {"check-name": "pen_ok", "expected-outcome": "fail",
          "expected-points": -2}),                                       # PASS
        ("A8", 5, ann(L, 1), {"check-name": "bad_outcome",
                              "expected-outcome": "maybe"}),             # PASS (warn)
        ("A9", 5, ann(L, 1), {"check-name": "bad_pts",
                              "expected-points": "lots"}),               # PASS (warn)
        ("A10", 5, ann(L, 1), {"flags": "C"}),                           # PASS Sheet1.A10
        ("A11", 5, ann(L, 1), {"check-name": "pts_zero_fail",
                               "expected-points": 0}),                   # FAIL
    ]
    s2 = [
        ("B1", "x", ann(L, 1), {}),                                      # PASS Sheet2.B1
        ("B2", 1, ann(L, 1), {"fail-message": "B2 is wrong"}),           # FAIL Sheet2.B2
    ]
    make_key(DATA / "chk_key.xlsx", {"Sheet1": {"rules": s1}, "Sheet2": {"rules": s2}},
             manifest_rows=[("Sheet2",), ("Sheet1",)])
    make_sub(DATA / "chk_sub.xlsx", {
        "Sheet1": {"A1": 5, "A2": 6, "A3": 6, "A4": 5, "A5": 5, "A6": 5, "A7": 6,
                   "A8": 5, "A9": 5, "A10": 5, "A11": 6},
        "Sheet2": {"B1": "x", "B2": 2},
    })

    # --- fatal / prereq in check mode ---------------------------------------
    make_key(DATA / "chkfatal_key.xlsx", {
        "Sheet1": {"rules": [
            ("A1", 1, ann(L, 1), {}),                    # PASS
            ("A2", 1, ann(L, 1), {"flags": "F"}),        # FAIL (fatal)
            ("A3", 1, ann(L, 1), {}),                    # FAIL (skipped)
        ]},
        "Sheet2": {"rules": [
            ("B1", 1, ann(L, 1), {}),                    # FAIL
            ("B2", 1, ann(L, 1, depends=["B1"]), {}),    # FAIL (prereq)
            ("B3", 1, ann(L, 1), {}),                    # PASS
        ]},
    })
    make_sub(DATA / "chkfatal_sub.xlsx", {
        "Sheet1": {"A1": 1, "A2": 2, "A3": 1},
        "Sheet2": {"B1": 2, "B2": 1, "B3": 1},
    })

    # --- threshold in check mode ----------------------------------------------
    make_key(DATA / "chkthr_key.xlsx", {
        "Sheet1": {"rules": [("A1", 1, ann(L, 1), {})]},
        "Sheet2": {"rules": [("B1", 1, ann(L, 1), {}), ("B2", 1, ann(L, 1), {})]},
    }, manifest_header=("name", "min-score", "threshold-message"),
        manifest_rows=[("Sheet1", None, None), ("Sheet2", 5, "Too low.")])
    make_sub(DATA / "chkthr_sub.xlsx", {"Sheet1": {"A1": 1}, "Sheet2": {"B1": 1, "B2": 2}})

    # --- scenario rules ---------------------------------------------------------
    scen_a1 = ann("scenario", 1, extra=(
        "scenarios:\n"
        "  zeta:\n    input: {B1: 3}\n    output: 7\n"
        "  alpha:\n    input: {B1: 4}\n    output: 10\n"
        "  mid:\n    input: {B1: 4}\n    output: 10\n    tolerance: 1\n"
        "  nooutput:\n    input: {B1: 1}\n"
        "  noinput:\n    output: 21\n"
        "  iso:\n    input: {B2: 99}\n    output: 21\n"
    ))
    scen_a3 = ann("scenario", 1, extra=(
        "scenarios:\n  one:\n    input: {B1: 6}\n    output: 7\n"))
    scen_a5 = ann("scenario", 1, extra=(
        "scenarios:\n  both:\n    input: {B1: 2, B2: 3}\n    output: 6\n"))
    make_key(DATA / "scen_key.xlsx", {
        "Sheet1": {"cells": {"B1": 1, "B2": 1, "A2": "=B1*2"}, "rules": [
            ("A1", "=A2+1", scen_a1, {"check-name": "calc"}),
            ("A3", "=B1+1", scen_a3, {}),
            ("A4", 5, ann(L, 1), {}),
            ("A5", "=B1*B2", scen_a5, {}),
        ]},
    })
    make_sub(DATA / "scen_sub.xlsx", {
        "Sheet1": {"B1": 10, "B2": 5, "A2": "=B1*2", "A1": "=A2+1", "A3": 7,
                   "A4": 5, "A5": "=B1*B2"},
    })

    # --- scenario: answer key has no formula -----------------------------------
    make_key(DATA / "scennokey_key.xlsx", {
        "Sheet1": {"cells": {"B1": 3}, "rules": [
            ("A1", 5, ann(L, 1), {}),
            ("A2", 6, ann("scenario", 1, extra=(
                "scenarios:\n  c1:\n    input: {B1: 3}\n    output: 6\n")), {}),
        ]},
    })
    make_sub(DATA / "scennokey_sub.xlsx", {"Sheet1": {"A1": 5, "B1": 3, "A2": "=B1*2"}})

    # --- fail-template feedback (non-check mode) --------------------------------
    def ft(t):
        return ann(L, 1, extra=f"fail-template: \"{t}\"\n")

    make_key(DATA / "ftpl_key.xlsx", {
        "Sheet1": {"rules": [
            ("A1", 6, ft("Expected $expected but got $actual; B1 is $B1"), {}),
            ("A2", 6, ft("never shown"), {}),
            ("A3", 10, ft("B2 holds $B2"), {}),
            ("A4", 1, ann(L, 1), {}),
            ("A5", 1, ft("[$Z99]"), {}),
        ]},
    })
    make_sub(DATA / "ftpl_sub.xlsx", {
        "Sheet1": {"A1": 7.456, "A2": 6, "A3": 4, "A4": 2, "A5": 2,
                   "B1": 3, "B2": "$B3", "B3": 99},
    })


if __name__ == "__main__":
    build()
