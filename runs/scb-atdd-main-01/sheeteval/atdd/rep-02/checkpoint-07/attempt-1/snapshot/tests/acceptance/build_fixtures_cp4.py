"""Generator for checkpoint-4 fixtures (prerequisites, flags, thresholds).

Not collected by pytest. Generated files are committed in ./data. Re-run with:

    python tests/acceptance/build_fixtures_cp4.py
"""
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment

DATA = Path(__file__).parent / "data"


def ann(points=1, kind="literal", mode=None, depends=None):
    text = f"rule:\n  kind: {kind}\n  points: {points}\n"
    if mode is not None:
        text += f"  mode: {mode}\n"
    if depends is not None:
        text += "  depends: [" + ", ".join(f'"{d}"' for d in depends) + "]\n"
    return text


def make_key(path, sheets, manifest_header=("name",), manifest_rows=None):
    """sheets: name -> list of (coord, key_value, annotation, flags)."""
    wb = Workbook()
    wb.remove(wb.active)
    m = wb.create_sheet("EvalManifest")
    m.append(list(manifest_header))
    rows = manifest_rows if manifest_rows is not None else [(n,) for n in sheets]
    for r in rows:
        m.append(list(r))
    for name, rules in sheets.items():
        ws = wb.create_sheet(name)
        cl = wb.create_sheet(f"{name}_Checklist")
        cl.append(["number", "flags"])
        for coord, value, a, flags in rules:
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


def build():
    DATA.mkdir(exist_ok=True)

    # --- prerequisite gating ------------------------------------------------
    rules = [
        ("A1", 1, ann(2), None),                              # correct
        ("A2", 2, ann(3), None),                              # incorrect
        ("A3", 3, ann(4, depends=["A1"]), None),              # dep met -> correct
        ("A4", 4, ann(5, depends=["A2"]), None),              # PREREQ (A2)
        ("A5", 5, ann(1, depends=["A4"]), None),              # dep gated -> PREREQ (A4)
        ("A6", 6, ann(2, depends=["A7"]), None),              # dep later -> PREREQ (A7)
        ("A7", 7, ann(1), None),                              # correct
        ("A8", 8, ann(1, depends=["A1", "A2"]), None),        # PREREQ (A2)
        ("A9", 9, ann(2, mode="penalty"), None),              # penalty pass, 0 / 2
        ("A10", 10, ann(1, depends=["A9"]), None),            # dep met -> correct
        ("A11", 11, ann(2, mode="penalty"), None),            # penalty fail, -2 / 2
        ("A12", 12, ann(1, depends=["A11"]), None),           # PREREQ (A11)
        ("A14", 14, ann(1, depends=["Z99"]), None),           # dep has no rule -> PREREQ
    ]
    make_key(DATA / "prereq_key.xlsx", {"Sheet1": rules})
    sub = {c: v for c, v, _, _ in rules}
    sub["A2"] = 999
    sub["A11"] = 999
    make_sub(DATA / "prereq_sub.xlsx", {"Sheet1": sub})

    # --- dependency on a cell of another sheet -----------------------------
    rules = [
        ("A1", 1, ann(1), None),
        ("A2", 2, ann(2, depends=["Other!A1"]), None),
    ]
    make_key(DATA / "depother_key.xlsx", {"Sheet1": rules, "Other": [("A1", 1, ann(1), None)]})
    make_sub(DATA / "depother_sub.xlsx", {"Sheet1": {"A1": 1, "A2": 2}, "Other": {"A1": 1}})

    # --- fatal flag ---------------------------------------------------------
    rules = [
        ("A1", 1, ann(2), None),          # correct
        ("A2", 2, ann(3), "f"),           # fatal, incorrect -> halt
        ("A3", 3, ann(4), None),          # skipped
        ("A4", 4, ann(1), "C"),           # skipped, concealed
    ]
    make_key(DATA / "fatal_key.xlsx", {"Sheet1": rules, "Sheet2": [("B1", 5, ann(2), None)]})
    make_sub(DATA / "fatal_sub.xlsx", {"Sheet1": {"A1": 1, "A2": 999, "A3": 3, "A4": 4},
                                       "Sheet2": {"B1": 5}})
    make_sub(DATA / "fatal_sub_pass.xlsx", {"Sheet1": {"A1": 1, "A2": 2, "A3": 3, "A4": 4},
                                            "Sheet2": {"B1": 5}})

    # --- penalty-mode rules that are gated / skipped: abs(points) in max ----
    rules = [
        ("A1", 1, ann(2), None),                                  # incorrect
        ("A2", 2, ann(3, mode="penalty", depends=["A1"]), None),  # PREREQ, 0 / 3
        ("A3", 3, ann(1), "F"),                                   # fatal incorrect
        ("A4", 4, ann(4, mode="penalty"), None),                  # SKIPPED, 0 / 4
    ]
    make_key(DATA / "penmax_key.xlsx", {"Sheet1": rules})
    make_sub(DATA / "penmax_sub.xlsx", {"Sheet1": {"A1": 0, "A2": 2, "A3": 0, "A4": 0}})

    # --- concealed flag -----------------------------------------------------
    rules = [
        ("A1", 1, ann(2), "C"),                     # correct, concealed
        ("A2", 2, ann(3), "c"),                     # incorrect, concealed
        ("A3", 3, ann(1, depends=["A2"]), "C"),     # PREREQ, concealed, requires A2
        ("A4", 4, ann(1), None),                    # plain correct
        ("A5", 5, ann(1), "CF"),                    # incorrect, fatal + concealed
        ("A6", 6, ann(2), None),                    # skipped
        ("A7", 7, ann(1), "c"),                     # skipped, concealed
    ]
    make_key(DATA / "conceal_key.xlsx", {"Sheet1": rules})
    make_sub(DATA / "conceal_sub.xlsx",
             {"Sheet1": {"A1": 1, "A2": 0, "A3": 3, "A4": 4, "A5": 0, "A6": 6, "A7": 7}})

    # --- FC order variant + unrecognized flag chars -------------------------
    rules = [
        ("A1", 1, ann(1), "fc"),          # correct, concealed, fatal not triggered
        ("A2", 2, ann(2), "FX"),          # unrecognized X: warn, fatal still applies
        ("A3", 3, ann(4), None),          # skipped
    ]
    make_key(DATA / "flagx_key.xlsx", {"Sheet1": rules})
    make_sub(DATA / "flagx_sub.xlsx", {"Sheet1": {"A1": 1, "A2": 0, "A3": 3}})

    # --- thresholds -----------------------------------------------------------
    sheets = {
        "S1": [("A1", 1, ann(2), None), ("A2", 2, ann(3), None)],     # 2 < 5 -> zero
        "S2": [("A1", 1, ann(3), None)],                              # 3 == 3 -> keep
        "S3": [("A1", 1, ann(2), None), ("A2", 2, ann(2), None)],     # 2 < 4 -> default msg
        "S4": [("A1", 1, ann(1), None)],                              # no threshold
        "S5": [("A1", 1, ann(1), None)],                              # non-numeric threshold
        "S6": [("A1", 1, ann(1), None), ("A2", 2, ann(3, mode="penalty"), None)],  # -2 < 0
    }
    manifest = [
        ("S1", 5, "Need at least 5 points."),
        ("S2", 3, "S2 failed."),
        ("S3", 4, None),
        ("S4", None, "Unused message."),
        ("S5", "abc", "Bad threshold."),
        ("S6", 0, "Penalties too high."),
    ]
    make_key(DATA / "thresh_key.xlsx", sheets,
             manifest_header=("name", "min-score", "threshold-message"),
             manifest_rows=manifest)
    make_sub(DATA / "thresh_sub.xlsx", {
        "S1": {"A1": 1, "A2": 0},
        "S2": {"A1": 1},
        "S3": {"A1": 1, "A2": 0},
        "S4": {"A1": 0},
        "S5": {"A1": 1},
        "S6": {"A1": 1, "A2": 0},
    })

    # --- fatal + threshold, and manual rule ignored in threshold -------------
    sheets = {
        "T1": [("A1", 1, ann(2), None), ("A2", 2, ann(1), "F"), ("A3", 3, ann(5), None)],
        "T2": [("A1", 1, ann(3), None), ("A2", 2, ann(1), "F"), ("A3", 3, ann(5), None)],
        "T3": [("A1", 1, ann(2), None), ("A2", 2, ann(10), "M")],
    }
    manifest = [("T1", 3, "T1 below minimum."), ("T2", 3, "T2 below minimum."),
                ("T3", 2, "T3 below minimum.")]
    make_key(DATA / "thrfatal_key.xlsx", sheets,
             manifest_header=("name", "min-score", "threshold-message"),
             manifest_rows=manifest)
    make_sub(DATA / "thrfatal_sub.xlsx", {
        "T1": {"A1": 1, "A2": 0, "A3": 3},
        "T2": {"A1": 1, "A2": 0, "A3": 3},
        "T3": {"A1": 1, "A2": 0},
    })


if __name__ == "__main__":
    build()
