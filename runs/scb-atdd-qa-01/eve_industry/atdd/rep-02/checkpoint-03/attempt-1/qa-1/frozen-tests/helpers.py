"""Shared helpers for acceptance tests of `python industry.py recipe`."""
import bz2
import csv
import io
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
REAL_SDE = HERE / "sde"
TIMEOUT = 50


def run_cli(*args, sde=REAL_SDE):
    cmd = [sys.executable, str(ROOT / "industry.py"), *args, "--sde", str(sde)]
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )


def parse_block(stdout):
    """Parse the canonical block that must end the output.

    Returns a dict with header fields and a list of (item, qty, buildable)
    rows. Asserts that the block is the last thing in the output.
    """
    lines = stdout.rstrip("\n").split("\n")
    lines = [ln.rstrip("\r") for ln in lines]
    # Locate last ITEM: line
    idx = max(i for i, ln in enumerate(lines) if ln.startswith("ITEM: "))
    block = lines[idx:]
    expected_labels = [
        "ITEM: ",
        "Group: ",
        "Market Group: ",
        "Tech Level: ",
        "Volume: ",
    ]
    for i, label in enumerate(expected_labels):
        assert block[i].startswith(label), (i, block[i], block)
    assert block[5].strip() == "", block
    assert block[6] == "Recipe:", block
    assert block[7].startswith("Activity: "), block
    assert block[8].startswith("Output Quantity: "), block
    assert block[9].startswith("Run Time: "), block
    header = [c.strip() for c in block[10].strip().strip("|").split("|")]
    assert header == ["Item", "Quantity", "Buildable"], block[10]
    sep = [c.strip() for c in block[11].strip().strip("|").split("|")]
    assert len(sep) == 3 and all(re.fullmatch(r":?-+:?", c) for c in sep), block[11]
    rows = []
    for ln in block[12:]:
        assert ln.strip().startswith("|") and ln.strip().endswith("|"), (ln, block)
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        assert len(cells) == 3, ln
        rows.append(tuple(cells))
    return {
        "item": block[0][len("ITEM: "):],
        "group": block[1][len("Group: "):],
        "market": block[2][len("Market Group: "):],
        "tech": block[3][len("Tech Level: "):],
        "volume": block[4][len("Volume: "):],
        "activity": block[7][len("Activity: "):],
        "output_qty": block[8][len("Output Quantity: "):],
        "run_time": block[9][len("Run Time: "):],
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# Synthetic SDE builder
# ---------------------------------------------------------------------------

HEADERS = {
    "invTypes": ["typeID", "groupID", "typeName", "description", "mass", "volume",
                 "capacity", "portionSize", "raceID", "basePrice", "published",
                 "marketGroupID", "iconID", "soundID", "graphicID"],
    "invGroups": ["groupID", "categoryID", "groupName", "iconID", "useBasePrice",
                  "anchored", "anchorable", "fittableNonSingleton", "published"],
    "invCategories": ["categoryID", "categoryName", "iconID", "published"],
    "invMarketGroups": ["marketGroupID", "parentGroupID", "marketGroupName",
                        "description", "iconID", "hasTypes"],
    "invMetaTypes": ["typeID", "parentTypeID", "metaGroupID"],
    "invMetaGroups": ["metaGroupID", "metaGroupName", "description", "iconID"],
    "industryActivity": ["typeID", "activityID", "time"],
    "industryActivityProducts": ["typeID", "activityID", "productTypeID", "quantity"],
    "industryActivityMaterials": ["typeID", "activityID", "materialTypeID", "quantity"],
    "industryActivitySkills": ["typeID", "activityID", "skillID", "level"],
    "industryActivityProbabilities": ["typeID", "activityID", "productTypeID", "probability"],
    "ramActivities": ["activityID", "activityName", "iconNo", "description", "published"],
}


def _write_bz2_csv(path, header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow(r)
    with bz2.open(path, "wb") as fh:
        fh.write(buf.getvalue().encode("utf-8"))


def type_row(tid, gid, name, volume, published=1, market="None"):
    return [tid, gid, name, "", "1.0", volume, "0E-10", 1, "None", "None",
            published, market, "None", "None", "None"]


def build_sde(dest, tables, ship_volumes):
    """tables: dict table-name -> list of rows (header added automatically)."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    base = {
        "invMetaGroups": [
            [1, "Tech I", "", "None"],
            [2, "Tech II", "", "None"],
            [14, "Tech III", "", "None"],
        ],
        "ramActivities": [
            [0, "None", "None", "No activity", 1],
            [1, "Manufacturing", "18_02", "Manufacturing", 1],
            [3, "Researching Time Efficiency", "33_02", "TE", 1],
            [4, "Researching Material Efficiency", "33_02", "ME", 1],
            [5, "Copying", "33_02", "Copying", 1],
            [8, "Invention", "33_02", "Invention", 1],
            [11, "Reactions", "18_02", "Reactions", 1],
        ],
    }
    for name, header in HEADERS.items():
        rows = tables.get(name, base.get(name, []))
        _write_bz2_csv(dest / f"{name}.csv.bz2", header, rows)
    with open(dest / "ship_volumes.yaml", "w", encoding="utf-8") as fh:
        for k, v in ship_volumes.items():
            fh.write(f"{k}: {v}\n")
    return dest
