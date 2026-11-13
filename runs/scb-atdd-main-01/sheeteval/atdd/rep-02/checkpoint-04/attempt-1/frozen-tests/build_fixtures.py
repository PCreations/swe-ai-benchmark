"""Generator for the .xlsx fixtures used by the acceptance tests.

Not collected by pytest. The generated files are committed in ./data so the
tests themselves do not need openpyxl. Re-run with:

    python tests/acceptance/build_fixtures.py
"""
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment

DATA = Path(__file__).parent / "data"


def rule(kind, points):
    return f"rule:\n  kind: {kind}\n  points: {points}\n"


def make_key(path, manifest, sheets, manifest_header=("name",), checklist_headers=None):
    """manifest: list of rows (tuples) below header.
    sheets: dict name -> {"cells": {coord: (value, annotation_or_None)},
                          "checklist": [row tuples] or None (omit checklist),
                          "checklist_header": tuple}
    """
    wb = Workbook()
    wb.remove(wb.active)
    if manifest is not None:
        ws = wb.create_sheet("EvalManifest")
        ws.append(list(manifest_header))
        for row in manifest:
            ws.append(list(row))
    for name, spec in sheets.items():
        ws = wb.create_sheet(name)
        for coord, (value, ann) in spec.get("cells", {}).items():
            if value is not None:
                ws[coord] = value
            if ann is not None:
                ws[coord].comment = Comment(ann, "instructor")
        if spec.get("checklist") is not None:
            cl = wb.create_sheet(f"{name}_Checklist")
            cl.append(list(spec.get("checklist_header", ("number", "flags"))))
            for row in spec["checklist"]:
                cl.append(list(row))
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

    # --- basic: three literal rules, points 5, 3, 2.5 -------------------
    make_key(
        DATA / "basic_key.xlsx",
        [("Sheet1",)],
        {
            "Sheet1": {
                "cells": {
                    "A1": (10, rule("literal", 5)),
                    "A2": ("hello", rule("literal", 3)),
                    "A3": (2.5, rule("literal", 2.5)),
                },
                "checklist": [("A1", None), ("A2", None), ("A3", None)],
            }
        },
    )
    make_sub(DATA / "basic_sub_all.xlsx", {"Sheet1": {"A1": 10, "A2": "hello", "A3": 2.5}})
    make_sub(DATA / "basic_sub_partial.xlsx", {"Sheet1": {"A1": 10, "A2": "hello", "A3": 9}})
    make_sub(DATA / "basic_sub_none.xlsx", {"Sheet1": {"A1": 11, "A2": "Hello", "A3": 2.4}})

    # --- type sensitivity -------------------------------------------------
    make_key(
        DATA / "type_key.xlsx",
        [("Sheet1",)],
        {
            "Sheet1": {
                "cells": {"A1": (1, rule("literal", 4)), "B1": ("1", rule("literal", 6))},
                "checklist": [("A1",), ("B1",)],
                "checklist_header": ("number",),
            }
        },
    )
    make_sub(DATA / "type_sub_swapped.xlsx", {"Sheet1": {"A1": "1", "B1": 1}})
    make_sub(DATA / "type_sub_same.xlsx", {"Sheet1": {"A1": 1, "B1": "1"}})

    # --- manual flags (case-insensitive) ---------------------------------
    make_key(
        DATA / "manual_key.xlsx",
        [("Sheet1",)],
        {
            "Sheet1": {
                "cells": {
                    "A1": (1, rule("literal", 2)),
                    "A2": (2, rule("literal", 7)),
                    "A3": (3, rule("literal", 11)),
                },
                "checklist": [("A1", None), ("A2", "manual"), ("A3", "MANUAL")],
            }
        },
    )
    make_sub(DATA / "manual_sub.xlsx", {"Sheet1": {"A1": 1, "A2": 2, "A3": 3}})

    # --- bad annotations / unknown kinds ---------------------------------
    make_key(
        DATA / "annot_key.xlsx",
        [("Sheet1",)],
        {
            "Sheet1": {
                "cells": {
                    "A1": (1, rule("literal", 2)),        # ok
                    "A2": (2, None),                       # no annotation
                    "A3": (3, "rule: [unclosed\n  : :"),    # invalid YAML
                    "A4": (4, "rule:\n  kind: literal\n"),  # missing points
                    "A5": (5, "rule:\n  points: 3\n"),      # missing kind
                    "A6": (6, "something: else\n"),         # no rule block
                    "A7": (7, rule("regex", 13)),           # unknown kind
                    "A8": (8, rule("literal", 4)),          # ok
                },
                "checklist": [(c, None) for c in
                              ["A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8"]],
            }
        },
    )
    make_sub(DATA / "annot_sub.xlsx",
             {"Sheet1": {f"A{i}": i for i in range(1, 9)}})

    # unknown kind only (for targeted warning tests)
    make_key(
        DATA / "unknown_key.xlsx",
        [("Sheet1",)],
        {
            "Sheet1": {
                "cells": {"A1": (1, rule("literal", 2)), "A2": (2, rule("fuzzy", 5))},
                "checklist": [("A1", None), ("A2", None)],
            }
        },
    )
    make_sub(DATA / "unknown_sub.xlsx", {"Sheet1": {"A1": 1, "A2": 2}})

    # --- multi-sheet, ordering, missing checklist, header variants -------
    # Manifest header row has extra cols; 'tab' is leftmost match vs 'sheet'.
    make_key(
        DATA / "multi_key.xlsx",
        [("ignored", "Beta", "Zeta"), ("x", "Missing", "Zeta"), ("y", "Alpha", "Zeta")],
        {
            "Alpha": {
                "cells": {
                    "B2": ("a", rule("literal", 1)),
                    "A1": ("b", rule("literal", 2)),
                },
                # extra column first, then cell-id, then id (leftmost wins)
                "checklist": [("note", "B2", "ZZ1"), ("note", "A1", "ZZ1")],
                "checklist_header": ("comment", "cell-id", "id"),
            },
            "Beta": {
                "cells": {
                    "C3": (3, rule("literal", 0.25)),
                    "A1": (4, rule("literal", 2.5)),
                },
                "checklist": [("C3",), ("A1",), ("C3",)],  # duplicate C3
                "checklist_header": ("id",),
            },
            "Missing": {"cells": {"A1": (1, rule("literal", 100))}, "checklist": None},
            "Zeta": {"cells": {"A1": (1, rule("literal", 50))},
                     "checklist": [("A1",)], "checklist_header": ("id",)},
        },
        manifest_header=("info", "tab", "sheet"),
    )
    make_sub(
        DATA / "multi_sub.xlsx",
        {
            "Alpha": {"B2": "a", "A1": "wrong"},
            "Beta": {"C3": 3, "A1": 4},
            "Missing": {"A1": 1},
            "Zeta": {"A1": 1},
        },
    )

    # --- missing EvalManifest -------------------------------------------
    make_key(
        DATA / "nomanifest_key.xlsx",
        None,
        {"Sheet1": {"cells": {"A1": (1, rule("literal", 1))}, "checklist": [("A1", None)]}},
    )

    # --- invalid coordinate ---------------------------------------------
    make_key(
        DATA / "badcoord_key.xlsx",
        [("Sheet1",)],
        {
            "Sheet1": {
                "cells": {"A1": (1, rule("literal", 1))},
                "checklist": [("A1", None), ("NOT_A_CELL!", None)],
            }
        },
    )
    make_sub(DATA / "badcoord_sub.xlsx", {"Sheet1": {"A1": 1}})

    # --- fractional rendering (2.75) ------------------------------------
    make_key(
        DATA / "frac_key.xlsx",
        [("Sheet1",)],
        {
            "Sheet1": {
                "cells": {"A1": (1, rule("literal", 2.75)), "A2": (2, rule("literal", 1.5))},
                "checklist": [("A1", None), ("A2", None)],
            }
        },
    )
    make_sub(DATA / "frac_sub.xlsx", {"Sheet1": {"A1": 1, "A2": 0}})

    # --- empty manifest (zero sheets) -----------------------------------
    make_key(DATA / "empty_manifest_key.xlsx", [], {})
    make_sub(DATA / "empty_sub.xlsx", {"Sheet1": {"A1": 1}})
    build_cp2()


def ann(kind="literal", points=1, tolerance=None, mode=None, alternates=None):
    text = f"rule:\n  kind: {kind}\n  points: {points}\n"
    if tolerance is not None:
        text += f"  tolerance: {tolerance}\n"
    if mode is not None:
        text += f"  mode: {mode}\n"
    if alternates is not None:
        text += "alternates: [" + ", ".join(f'"{a}"' for a in alternates) + "]\n"
    return text


def build_cp2():
    # --- tolerance ------------------------------------------------------
    make_key(
        DATA / "tol_key.xlsx",
        [("Sheet1",)],
        {
            "Sheet1": {
                "cells": {
                    "A1": (10, ann(points=2, tolerance=0.5)),    # sub 10.5 boundary -> ok
                    "A2": (10, ann(points=3, tolerance=0.5)),    # sub 10.75 -> wrong
                    "A3": (10, ann(points=1)),                   # sub 10.0001 -> wrong (exact)
                    "A4": ("abc", ann(points=5, tolerance=1)),   # sub "abc" -> ok
                    "A5": (7.25, ann(points=4, tolerance=0)),    # sub 7.25 -> ok
                    "A6": (100, ann(points=6, tolerance=2.5)),   # sub 98 -> ok
                },
                "checklist": [(c, None) for c in ["A1", "A2", "A3", "A4", "A5", "A6"]],
            }
        },
    )
    make_sub(DATA / "tol_sub.xlsx", {"Sheet1": {
        "A1": 10.5, "A2": 10.75, "A3": 10.0001, "A4": "abc", "A5": 7.25, "A6": 98}})

    make_key(
        DATA / "negtol_key.xlsx",
        [("Sheet1",)],
        {"Sheet1": {"cells": {"A1": (3, ann(points=4, tolerance=-1)),
                              "A2": (3, ann(points=2))},
                    "checklist": [("A1", None), ("A2", None)]}},
    )
    make_sub(DATA / "negtol_sub.xlsx", {"Sheet1": {"A1": 3.5, "A2": 3}})

    # --- alternates -----------------------------------------------------
    make_key(
        DATA / "alt_key.xlsx",
        [("Sheet1",)],
        {
            "Sheet1": {
                "cells": {
                    "A1": (10, ann(points=2, alternates=["D1", "E1"])),
                    "D1": (20, None), "E1": (30, None),
                    "A2": (10, ann(points=3, tolerance=0.5, alternates=["D2"])),
                    "D2": (20, None),
                    "A3": (10, ann(points=4, alternates=["D3"])),
                    "D3": (20, None),
                    "A4": ("x", ann(points=5, alternates=["NOT!!", "E4"])),
                    "E4": ("y", None),
                    "A5": (5, ann(points=1, alternates=["D5"])),
                    "D5": (6, None),
                },
                "checklist": [(c, None) for c in ["A1", "A2", "A3", "A4", "A5"]],
            }
        },
    )
    make_sub(DATA / "alt_sub.xlsx", {"Sheet1": {
        "A1": 30, "A2": 20.5, "A3": 15, "A4": "y", "A5": 5,
        # values in the submission's alternate cells must not matter
        "D3": 15}})

    # --- penalty --------------------------------------------------------
    make_key(
        DATA / "penalty_key.xlsx",
        [("Sheet1",)],
        {
            "Sheet1": {
                "cells": {
                    "A1": (1, ann(points=2, mode="penalty")),
                    "A2": (2, ann(points=-3, mode="penalty")),
                    "A3": (3, ann(points=4, mode="penalty")),
                    "A4": (4, ann(points=5, mode="award")),
                    "A5": (5, ann(points=1)),
                },
                "checklist": [(c, None) for c in ["A1", "A2", "A3", "A4", "A5"]],
            }
        },
    )
    make_sub(DATA / "penalty_sub_right.xlsx", {"Sheet1": {"A1": 1, "A2": 2, "A3": 3, "A4": 4, "A5": 5}})
    make_sub(DATA / "penalty_sub_wrong.xlsx", {"Sheet1": {"A1": 0, "A2": 0, "A3": 0, "A4": 0, "A5": 0}})
    make_sub(DATA / "penalty_sub_mixed.xlsx", {"Sheet1": {"A1": 0, "A2": 2, "A3": 3, "A4": 4, "A5": 0}})

    make_key(
        DATA / "badmode_key.xlsx",
        [("Sheet1",)],
        {"Sheet1": {"cells": {"A1": (1, ann(points=2, mode="bonus")),
                              "A2": (2, ann(points=3, mode="bonus"))},
                    "checklist": [("A1", None), ("A2", None)]}},
    )
    make_sub(DATA / "badmode_sub.xlsx", {"Sheet1": {"A1": 1, "A2": 0}})

    # --- report ---------------------------------------------------------
    make_key(
        DATA / "report_key.xlsx",
        [("Two",), ("One",)],
        {
            "One": {
                "cells": {
                    "A1": (10, ann(points=5)),
                    "A2": ("x", ann(points=2, mode="penalty")),
                    "A3": (3, ann(points=7)),          # manual
                    "A4": (4, None),                   # no annotation
                    "A5": (5, ann(kind="regex", points=9)),  # unknown kind
                    "A6": (6, ann(points=1, mode="penalty")),
                },
                "checklist": [("A1", None), ("A2", None), ("A3", "manual"),
                              ("A4", None), ("A5", None), ("A6", None)],
            },
            "Two": {
                "cells": {
                    "B1": (2.5, ann(points=2.75)),
                    "B2": (1, ann(points=1.5, tolerance=0.25)),
                },
                "checklist": [("B1", None), ("B2", None)],
            },
        },
    )
    make_sub(DATA / "report_sub.xlsx", {
        "One": {"A1": 10, "A2": "y", "A3": 0, "A4": 0, "A5": 0, "A6": 6},
        "Two": {"B1": 2, "B2": 1.25},
    })


if __name__ == "__main__":
    build()

