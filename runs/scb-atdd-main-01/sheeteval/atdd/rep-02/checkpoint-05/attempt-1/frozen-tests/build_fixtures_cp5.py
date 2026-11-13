"""Generator for checkpoint-5 fixtures (reference / reference_expr / result /
boolean rule kinds).

Not collected by pytest. Generated files are committed in ./data. Re-run with:

    python tests/acceptance/build_fixtures_cp5.py
"""
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment

DATA = Path(__file__).parent / "data"


def ann(kind, points=1, tolerance=None, mode=None, alternates=None, target=None,
        depends=None):
    text = f"rule:\n  kind: {kind}\n  points: {points}\n"
    if target is not None:
        text += f'  target: "{target}"\n'
    if tolerance is not None:
        text += f"  tolerance: {tolerance}\n"
    if mode is not None:
        text += f"  mode: {mode}\n"
    if depends is not None:
        text += "  depends: [" + ", ".join(f'"{d}"' for d in depends) + "]\n"
    if alternates is not None:
        text += "alternates: [" + ", ".join(f'"{a}"' for a in alternates) + "]\n"
    return text


def make_key(path, sheets, manifest_header=("name",), manifest_rows=None):
    """sheets: name -> {"cells": {coord: value}, "rules": [(coord, value, ann, flags)]}."""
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
        cl.append(["number", "flags"])
        for coord, value, a, flags in spec["rules"]:
            if value is not None:
                ws[coord] = value
            ws[coord].comment = Comment(a, "instructor")
            cl.append([coord, flags])
    wb.save(path)


def make_sub(path, sheets):
    wb = Workbook()
    wb.remove(wb.active)
    for name, cells in sheets.items():
        ws = wb.create_sheet(name)
        for coord, value in cells.items():
            ws[coord] = value
    wb.save(path)


# Answer key inputs deliberately differ from the submission inputs so that
# evaluating the key formula with the *key's* values gives a different answer.
KEY_IN = {"B1": 1, "B2": 2, "B3": 3}
SUB_IN = {"B1": 10, "B2": 20, "B3": 30}


def single(path_key, path_sub, rules, sub_cells, key_cells=None):
    cells = dict(KEY_IN)
    cells.update(key_cells or {})
    make_key(DATA / path_key, {"Sheet1": {"cells": cells, "rules": rules}})
    sub = dict(SUB_IN)
    sub.update(sub_cells)
    make_sub(DATA / path_sub, {"Sheet1": sub})


def build():
    DATA.mkdir(exist_ok=True)
    R = "reference"
    X = "reference_expr"
    B = "boolean"
    T = "result"

    # --- reference -----------------------------------------------------------
    single("ref_key.xlsx", "ref_sub.xlsx", [
        ("A1", "=B1+B2", ann(R, 2), None),                         # 30 == 30 CORRECT
        ("A2", "=B1+B2", ann(R, 3), None),                         # 3 (key values) INCORRECT
        ("A3", "=SUM(B1:B3)", ann(R, 1), None),                    # sub formula -> 60 CORRECT
        ("A4", "=B1*2", ann(R, 1, tolerance=0.5), None),           # 20.4 within 0.5 CORRECT
        ("A5", "=B1*2", ann(R, 1, tolerance=0.1), None),           # 20.4 outside 0.1 INCORRECT
        ("A6", "=B1+B2", ann(R, 1, alternates=["D6"]), None),      # alt D6 -> 10 CORRECT
        ("A7", "=B1+B2", ann(R, 1, alternates=["D6", "D7"]), None),  # alt D7 -> 60 CORRECT
        ("A8", "=B1+B2", ann(R, 1, alternates=["D6"]), None),      # 999 INCORRECT
        ("A9", "=B1+B2", ann(R, 2, mode="penalty"), None),         # 999 -> -2
        ("A10", "=B1+B2", ann(R, 2, mode="penalty"), None),        # 30 -> 0
        ("A11", "=B3-B1", ann(R, 1), None),                        # sub formula =B2 -> 20 CORRECT
    ], {
        "A1": 30, "A2": 3, "A3": "=B1+B2+B3", "A4": 20.4, "A5": 20.4,
        "A6": 10, "A7": 60, "A8": 999, "A9": 999, "A10": 30, "A11": "=B2",
    }, key_cells={"D6": "=B2-B1", "D7": "=B3*2"})

    # --- reference: error conditions (A1 is a passing 1-point control) --------
    ctl = ("A1", 5, ann("literal", 1), None)
    single("referr_noformula_key.xlsx", "referr_noformula_sub.xlsx",
           [ctl, ("A2", 30, ann(R, 4), None)], {"A1": 5, "A2": 30})
    single("referr_noformula_pen_key.xlsx", "referr_noformula_pen_sub.xlsx",
           [ctl, ("A2", 30, ann(R, 4, mode="penalty"), None)], {"A1": 5, "A2": 999})
    single("referr_unsup_key.xlsx", "referr_unsup_sub.xlsx",
           [ctl, ("A2", "=FROBNICATE(B1)", ann(R, 4), None)], {"A1": 5, "A2": 10})
    single("referr_malformed_key.xlsx", "referr_malformed_sub.xlsx",
           [ctl, ("A2", "=B1+*", ann(R, 4), None)], {"A1": 5, "A2": 10})
    single("referr_circ_key.xlsx", "referr_circ_sub.xlsx",
           [ctl, ("A2", "=C1+1", ann(R, 4), None)],
           {"A1": 5, "A2": 6, "C1": "=C2", "C2": "=C1"})
    single("refxerr_noformula_key.xlsx", "refxerr_noformula_sub.xlsx",
           [ctl, ("A2", 30, ann(X, 4), None)], {"A1": 5, "A2": "=B1+B2"})
    single("refxerr_unsup_key.xlsx", "refxerr_unsup_sub.xlsx",
           [ctl, ("A2", "=FROBNICATE(B1)", ann(X, 4), None)], {"A1": 5, "A2": "=B1"})

    # --- reference_expr ------------------------------------------------------
    single("refx_key.xlsx", "refx_sub.xlsx", [
        ("A1", "=B1+B2", ann(X, 2), None),                         # =B2+B1 -> 30 CORRECT
        ("A2", "=B1+B2", ann(X, 1), None),                         # plain 30 INCORRECT
        ("A3", "=B1+B2", ann(X, 1), None),                         # =B1*2 -> 20 INCORRECT
        ("A4", "=B1+B2", ann(X, 1, alternates=["D4"]), None),      # alt =B3-B1 -> 20 CORRECT
        ("A5", "=B1/3", ann(X, 1, tolerance=0.01), None),          # 3.33 vs 3.333 CORRECT
        ("A6", "=B1+B2", ann(X, 2, mode="penalty"), None),         # plain -> -2
        ("A7", "=B1+B2", ann(X, 2, mode="penalty"), None),         # =SUM(B1:B2) -> 0
    ], {
        "A1": "=B2+B1", "A2": 30, "A3": "=B1*2", "A4": "=B1*2",
        "A5": "=ROUND(B1/3,2)", "A6": 30, "A7": "=SUM(B1:B2)",
    }, key_cells={"D4": "=B3-B1"})

    # --- boolean -------------------------------------------------------------
    bool_sub = {
        "A1": True, "A2": False, "A3": 1, "A4": 0, "A5": -2.5,
        "A6": "TRUE", "A7": "Yes", "A8": "no", "A9": "false", "A10": "1",
        "A12": "y", "A13": False, "A14": "yes",
    }
    rules = [(f"A{i}", "x", ann(B, 1), None) for i in range(1, 13)]
    rules += [("A13", "x", ann(B, 2, mode="penalty"), None),
              ("A14", "x", ann(B, 2, mode="penalty"), None)]
    single("bool_key.xlsx", "bool_sub.xlsx", rules, bool_sub)

    # boolean with tolerance / alternates present: they have no effect
    single("boolna_key.xlsx", "boolna_sub.xlsx", [
        ("A1", True, ann(B, 1, tolerance=5), None),                # 0 -> INCORRECT
        ("A2", True, ann(B, 1, alternates=["D2"]), None),          # False -> INCORRECT
        ("A3", 0, ann(B, 1, tolerance=5), None),                   # 3 -> CORRECT
    ], {"A1": 0, "A2": False, "A3": 3}, key_cells={"D2": False})

    # --- result --------------------------------------------------------------
    single("res_key.xlsx", "res_sub.xlsx", [
        ("A1", 0, ann(T, 2, target="D10"), None),                  # 42 CORRECT
        ("A2", 41, ann(T, 1, target="D10"), None),                 # 41 INCORRECT
        ("A3", 0, ann(T, 1, target="D10", tolerance=1), None),     # 41.5 CORRECT
        ("A4", 0, ann(T, 1, target="E1"), None),                   # "abc" CORRECT
        ("A5", 0, ann(T, 1, target="E1"), None),                   # "ABC" INCORRECT
        ("A6", 0, ann(T, 1, target="D10", alternates=["D11"]), None),           # 7 CORRECT
        ("A7", 0, ann(T, 1, target="D10", alternates=["D11", "D12"],
                      tolerance=0.001), None),                     # 3.1416 CORRECT
        ("A8", 0, ann(T, 1, target="D10", alternates=["D11"]), None),           # 8 INCORRECT
        ("A9", 0, ann(T, 2, target="D10", mode="penalty"), None),  # 0 -> -2
        ("A10", 0, ann(T, 2, target="D10", mode="penalty"), None), # 42 -> 0
        ("A11", 0, ann(T, 1, target="D10"), None),                 # "42" text INCORRECT
    ], {
        "A1": 42, "A2": 41, "A3": 41.5, "A4": "abc", "A5": "ABC", "A6": 7,
        "A7": 3.1416, "A8": 8, "A9": 0, "A10": 42, "A11": "42",
    }, key_cells={"D10": 42, "D11": 7, "D12": 3.14159, "E1": "abc"})

    # --- result: error conditions --------------------------------------------
    single("reserr_notarget_key.xlsx", "reserr_notarget_sub.xlsx",
           [ctl, ("A2", 30, ann(T, 4), None)], {"A1": 5, "A2": 30})
    single("reserr_badtarget_key.xlsx", "reserr_badtarget_sub.xlsx",
           [ctl, ("A2", 30, ann(T, 4, target="NOTACELL"), None)], {"A1": 5, "A2": 30})

    # --- interactions: conceal, depends, fatal, thresholds, log --------------
    sheets = {
        "Sheet1": {"cells": dict(KEY_IN, D10=42), "rules": [
            ("A1", "=B1+B2", ann(R, 2), "C"),                          # CORRECT concealed
            ("A2", None, ann(B, 1, depends=["A1"]), None),             # CORRECT
            ("A3", 0, ann(T, 1, target="D10"), None),                  # INCORRECT
            ("A4", None, ann(B, 2, depends=["A3"]), None),             # PREREQ (A3)
            ("A5", "=B1+B2", ann(X, 3), "F"),                          # INCORRECT, fatal
            ("A6", 0, ann(T, 1, target="D10"), None),                  # SKIPPED
            ("A7", None, ann(B, 2), "C"),                              # SKIPPED concealed
        ]},
        "Sheet2": {"cells": {"D10": 42}, "rules": [
            ("B1", None, ann(B, 2), None),                             # CORRECT
            ("B2", 0, ann(T, 3, target="D10"), None),                  # INCORRECT
        ]},
        "Sheet3": {"cells": dict(KEY_IN), "rules": [
            ("C1", "=B1*B2", ann(R, 1), None),                         # CORRECT
        ]},
    }
    manifest = [("Sheet1", None, None), ("Sheet2", 5, "Too low."), ("Sheet3", 1, "Sheet3 low.")]
    make_key(DATA / "mix_key.xlsx", sheets,
             manifest_header=("name", "min-score", "threshold-message"),
             manifest_rows=manifest)
    make_sub(DATA / "mix_sub.xlsx", {
        "Sheet1": dict(SUB_IN, A1=30, A2=True, A3=41, A4=True, A5=30, A6=42, A7=True),
        "Sheet2": {"B1": "yes", "B2": 1},
        "Sheet3": dict(SUB_IN, C1=200),
    })


if __name__ == "__main__":
    build()
