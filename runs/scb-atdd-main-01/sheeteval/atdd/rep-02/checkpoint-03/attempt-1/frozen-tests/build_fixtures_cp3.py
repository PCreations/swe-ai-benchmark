"""Generator for checkpoint-3 fixtures (expression / computed kinds).

Not collected by pytest. Generated files are committed in ./data. Re-run with:

    python tests/acceptance/build_fixtures_cp3.py
"""
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment

DATA = Path(__file__).parent / "data"


def ann(kind, points=1, tolerance=None, mode=None, alternates=None):
    text = f"rule:\n  kind: {kind}\n  points: {points}\n"
    if tolerance is not None:
        text += f"  tolerance: {tolerance}\n"
    if mode is not None:
        text += f"  mode: {mode}\n"
    if alternates is not None:
        text += "alternates: [" + ", ".join(f'"{a}"' for a in alternates) + "]\n"
    return text


def make_key(path, cells, checklist, extra=None):
    """cells: coord -> (value, annotation_or_None)."""
    wb = Workbook()
    wb.remove(wb.active)
    m = wb.create_sheet("EvalManifest")
    m.append(["name"])
    m.append(["Sheet1"])
    ws = wb.create_sheet("Sheet1")
    for coord, (value, a) in cells.items():
        if value is not None:
            ws[coord] = value
        if a is not None:
            ws[coord].comment = Comment(a, "instructor")
    cl = wb.create_sheet("Sheet1_Checklist")
    cl.append(["number", "flags"])
    for c in checklist:
        cl.append([c, None])
    wb.save(path)


def make_sub(path, cells):
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("Sheet1")
    for coord, value in cells.items():
        ws[coord] = value
    wb.save(path)


BASE = {"B1": 10, "B2": 20, "B3": 30, "B4": "x", "B5": -7.5, "C1": 1, "C2": 2}


def build_expression():
    E = "expression"
    key = {
        "A1": ("=SUM(B1:B3)", ann(E, 2)),
        "A2": ("=B1+B2", ann(E, 3)),
        "A3": ("=B1*2", ann(E, 4)),
        "A4": ("=B1-B2", ann(E, 1, alternates=["D4"])),
        "D4": ("=-B2+B1", None),
        "A5": ("=ROUND(B1/3, 2)", ann(E, 5)),
        "A6": ("=B1+1", ann(E, 1, tolerance=100)),
        "A7": ("=MAX(B1:B3)", ann(E, 2, mode="penalty")),
        "A8": ("=MAX(B1:B3)", ann(E, 2, mode="penalty")),
    }
    sub = dict(BASE)
    sub.update({
        "A1": "=sum( b1:b3 )",     # case + whitespace -> CORRECT
        "A2": "=B2+B1",            # structural difference -> INCORRECT
        "A3": 20,                  # plain value -> INCORRECT, no warning
        "A4": "=-B2+B1",           # matches alternate -> CORRECT
        "A5": "=ROUND(B1/3,2)",    # whitespace only -> CORRECT
        "A6": "=B1+2",             # tolerance irrelevant -> INCORRECT
        "A7": "=MIN(B1:B3)",       # penalty wrong -> -2
        "A8": "=max(B1:B3)",       # penalty right -> 0
    })
    make_key(DATA / "expr_key.xlsx", key, [f"A{i}" for i in range(1, 9)])
    make_sub(DATA / "expr_sub.xlsx", sub)


COMPUTED = [
    # coord, key value, submission formula, extra ann kwargs, expected outcome
    ("A1", 60, "=SUM(B1:B3)", {}, "CORRECT"),
    ("A2", 20, "=AVERAGE(B1:B3)", {}, "CORRECT"),
    ("A3", 10, "=MIN(B1:B3)", {}, "CORRECT"),
    ("A4", 30, "=MAX(B1:B3)", {}, "CORRECT"),
    ("A5", 3, "=COUNT(B1:B4)", {}, "CORRECT"),
    ("A6", 2, '=COUNTIF(B1:B3,">15")', {}, "CORRECT"),
    ("A7", 7.5, "=ABS(B5)", {}, "CORRECT"),
    ("A8", 3.33, "=ROUND(B1/3,2)", {"tolerance": 0.0001}, "CORRECT"),
    ("A9", 3, "=INT(B1/3)", {}, "CORRECT"),
    ("A10", 1, "=MOD(B1,3)", {}, "CORRECT"),
    ("A11", 100, "=IF(B1>5,100,200)", {}, "CORRECT"),
    ("A12", 14, "=2+3*4", {}, "CORRECT"),
    ("A13", 20, "=(2+3)*4", {}, "CORRECT"),
    ("A14", 64, "=2^3^2", {}, "CORRECT"),
    ("A15", 4, "=-2^2", {}, "CORRECT"),
    ("A16", 2, "=(B1>5)+(B2=20)", {}, "CORRECT"),
    ("A17", 2.5, "=B1/4", {}, "CORRECT"),
    ("A18", 61, "=A1+1", {}, "CORRECT"),          # refers to another formula cell
    ("A19", 10, "=B1+0.4", {"tolerance": 0.5}, "CORRECT"),
    ("A20", 10, "=B1+0.6", {"tolerance": 0.5}, "INCORRECT"),
    ("A21", 60, 60, {}, "INCORRECT"),              # plain value, no formula
    ("A22", 60, "=SUM(B1:B2)", {}, "INCORRECT"),
    ("A23", 60, "=sum(b1:B3)", {}, "CORRECT"),
    ("A24", 5, "=B1-3", {"alternates": ["D24"]}, "CORRECT"),
    ("A25", 1, "=B1", {"mode": "penalty", "points": 2}, "INCORRECT"),
    ("A26", 10, "=B1", {"mode": "penalty", "points": 3}, "CORRECT"),
    ("A27", 2, '=COUNTIF(B1:B3,"<>10")', {}, "CORRECT"),
    ("A28", 1, "=COUNTIF(B1:B3,20)", {}, "CORRECT"),
    ("A29", 1, '=IF(B1&"x"="10x",1,0)', {}, "CORRECT"),
    ("A30", 67, "=SUM(B1:B3,5,MAX(1,2))", {}, "CORRECT"),
    ("A31", 33, "=SUM(B1:C2)", {}, "CORRECT"),
    ("A32", 0, "=B1<5", {}, "CORRECT"),
    ("A33", 200, "=IF(B1-10,100,200)", {}, "CORRECT"),
    ("A34", 5, "=10-3-2", {}, "CORRECT"),
    ("A35", 1, "=8/4/2", {}, "CORRECT"),
]


def build_computed():
    key, sub = {}, dict(BASE)
    for coord, val, formula, kw, _ in COMPUTED:
        kw = dict(kw)
        points = kw.pop("points", 1)
        key[coord] = (val, ann("computed", points, **kw))
        sub[coord] = formula
    key["D24"] = (7, None)
    make_key(DATA / "computed_key.xlsx", key, [c[0] for c in COMPUTED])
    make_sub(DATA / "computed_sub.xlsx", sub)


def build_errors():
    for mode, suffix in (("penalty", "penalty"), (None, "award")):
        key = {
            "A1": (1, ann("literal", 1)),
            "A2": (10, ann("computed", 4, mode=mode)),   # unsupported function
            "A3": (10, ann("computed", 4, mode=mode)),   # circular (A3 <-> C3)
            "A4": (10, ann("computed", 4, mode=mode)),   # malformed
            "A5": (10, ann("computed", 4, mode=mode)),   # self reference
            "A6": (10, ann("expression", 4, mode=mode)),  # key has no formula
        }
        sub = dict(BASE)
        sub.update({
            "A1": 1,
            "A2": "=VLookup(B1,B1:B2,1)",
            "A3": "=C3+1",
            "C3": "=A3*2",
            "A4": "=(B1+*2",
            "A5": "=A5+1",
            "A6": "=B1",
        })
        make_key(DATA / f"formerr_{suffix}_key.xlsx", key, ["A1", "A2", "A3", "A4", "A5", "A6"])
        make_sub(DATA / f"formerr_{suffix}_sub.xlsx", sub)

    # one fixture per error, to check that each produces its own warning
    singles = {
        "unsup": ("computed", "=VLookup(B1,B1:B2,1)", {}),
        "circ": ("computed", "=C2+1", {"C2": "=A2*2"}),
        "malformed": ("computed", "=(B1+*2", {}),
        "nokey": ("expression", "=B1", {}),
    }
    for name, (kind, formula, extra) in singles.items():
        key = {"A1": (1, ann("literal", 1)), "A2": (10, ann(kind, 4))}
        sub = {"A1": 1, "B1": 10, "B2": 20, "A2": formula}
        sub.update(extra)
        make_key(DATA / f"ferr_{name}_key.xlsx", key, ["A1", "A2"])
        make_sub(DATA / f"ferr_{name}_sub.xlsx", sub)


def build():
    DATA.mkdir(exist_ok=True)
    build_expression()
    build_computed()
    build_errors()


if __name__ == "__main__":
    build()
