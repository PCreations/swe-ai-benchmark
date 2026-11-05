#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import io
import math
import os
import sys
from decimal import Decimal, InvalidOperation

MANUFACTURING = 1
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
SHIP_CATEGORY = "Ship"


class SDEError(Exception):
    pass


def _none(value):
    return None if value in (None, "", "None") else value


def _int(value):
    value = _none(value)
    return None if value is None else int(float(value))


def read_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    if not os.path.exists(path):
        raise SDEError("missing SDE file: %s" % path)
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


def load_ship_volumes(sde_dir):
    path = os.path.join(sde_dir, "ship_volumes.yaml")
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(text) or {}
        return {str(k): str(v) for k, v in data.items()}
    except ImportError:
        result = {}
        for line in io.StringIO(text):
            line = line.split("#", 1)[0].rstrip()
            if ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            result[key.strip().strip("'\"")] = val.strip().strip("'\"")
        return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = sde_dir
        self.types = {}
        self.names = {}
        for row in read_csv(sde_dir, "invTypes.csv.bz2"):
            if _int(row["published"]) != 1:
                continue
            tid = int(row["typeID"])
            self.types[tid] = row
            self.names.setdefault(row["typeName"], tid)

        self.groups = {int(r["groupID"]): r for r in read_csv(sde_dir, "invGroups.csv.bz2")}
        self.categories = {
            int(r["categoryID"]): r for r in read_csv(sde_dir, "invCategories.csv.bz2")
        }
        self.market_groups = {
            int(r["marketGroupID"]): r for r in read_csv(sde_dir, "invMarketGroups.csv.bz2")
        }
        meta_groups = {
            int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(sde_dir, "invMetaGroups.csv.bz2")
        }
        self.meta = {}
        for r in read_csv(sde_dir, "invMetaTypes.csv.bz2"):
            mg = _int(r["metaGroupID"])
            if mg is not None:
                self.meta[int(r["typeID"])] = meta_groups.get(mg)

        self.activity_time = {}
        for r in read_csv(sde_dir, "industryActivity.csv.bz2"):
            self.activity_time[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        # (blueprintID, activityID) -> (productID, qty); productID -> [(bp, act)]
        self.bp_products = {}
        self.product_sources = {}
        for r in read_csv(sde_dir, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod = int(r["typeID"]), int(r["productTypeID"])
            if bp not in self.types or prod not in self.types:
                continue
            self.bp_products.setdefault((bp, act), (prod, int(r["quantity"])))
            self.product_sources.setdefault(prod, []).append((bp, act))

        self.materials = {}
        for r in read_csv(sde_dir, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), int(r["quantity"]))
            )

        self.ship_volumes = load_ship_volumes(sde_dir)

    # ----- lookups -------------------------------------------------------
    def group_of(self, tid):
        return self.groups.get(int(self.types[tid]["groupID"]))

    def category_of(self, tid):
        g = self.group_of(tid)
        return self.categories.get(int(g["categoryID"])) if g else None

    def market_path(self, tid):
        mg = _int(self.types[tid]["marketGroupID"])
        path, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            path.append(row["marketGroupName"])
            mg = _int(row["parentGroupID"])
        return " > ".join(reversed(path)) if path else "None"

    def tech_level(self, tid):
        name = self.meta.get(tid)
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, tid):
        cat = self.category_of(tid)
        group = self.group_of(tid)
        if cat and cat["categoryName"] == SHIP_CATEGORY and group:
            vol = self.ship_volumes.get(group["groupName"])
            if vol is not None:
                return format_volume(vol, min_decimals=2)
        return format_volume(self.types[tid]["volume"])

    def is_buildable(self, tid):
        return tid in self.product_sources

    def resolve(self, name):
        """Return (productID, blueprintID, activityID) for a product or blueprint name."""
        tid = self.names.get(name)
        if tid is None:
            raise SDEError("unknown item: %r" % name)
        for act in BUILD_ACTIVITIES:
            if (tid, act) in self.bp_products:
                return self.bp_products[(tid, act)][0], tid, act
        sources = self.product_sources.get(tid)
        if not sources:
            raise SDEError("no manufacturing or reaction recipe for %r" % name)
        bp, act = sorted(sources, key=lambda s: (BUILD_ACTIVITIES.index(s[1]), s[0]))[0]
        return tid, bp, act


def format_volume(raw, min_decimals=0):
    try:
        d = Decimal(str(raw))
    except InvalidOperation:
        d = Decimal(0)
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    decimals = len(text.split(".")[1]) if "." in text else 0
    if decimals < min_decimals:
        text = format(d, ".%df" % min_decimals)
    return text


def render_table(rows):
    headers = ("Item", "Quantity", "Buildable")
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(headers)]
    lines = ["| " + " | ".join(h.ljust(w) for h, w in zip(headers, widths)) + " |"]
    lines.append("|:" + "-" * (widths[0]) + ":|:" + "-" * widths[1] + ":|" + "-" * (widths[2] + 1) + ":|")
    for r in rows:
        lines.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    return lines


def recipe_block(sde, name):
    product, bp, act = sde.resolve(name)
    prow = sde.types[product]
    group = sde.group_of(product)
    cat = sde.category_of(product)
    _, out_qty = sde.bp_products[(bp, act)]
    seconds = sde.activity_time.get((bp, act), 0)
    minutes = math.ceil(seconds / 60)

    mats = {}
    for mid, qty in sde.materials.get((bp, act), []):
        mats[mid] = mats.get(mid, 0) + qty
    rows = []
    for mid, qty in mats.items():
        mname = sde.types[mid]["typeName"] if mid in sde.types else str(mid)
        rows.append((mname, str(qty), "Yes" if sde.is_buildable(mid) else "No"))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        "ITEM: %s (%d)" % (prow["typeName"], product),
        "Group: %s > %s"
        % (cat["categoryName"] if cat else "None", group["groupName"] if group else "None"),
        "Market Group: %s" % sde.market_path(product),
        "Tech Level: %s" % sde.tech_level(product),
        "Volume: %s" % sde.volume(product),
        "",
        "Recipe:",
        "Activity: %s" % ACTIVITY_NAMES[act],
        "Output Quantity: %d" % out_qty,
        "Run Time: %d" % minutes,
    ]
    lines.extend(render_table(rows))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    rp = sub.add_parser("recipe", help="show the recipe for a product or blueprint")
    rp.add_argument("name", help="exact product or blueprint typeName")
    rp.add_argument("--sde", required=True, help="path to the SDE directory")
    args = parser.parse_args(argv)

    try:
        sde = SDE(args.sde)
        if args.command == "recipe":
            print(recipe_block(sde, args.name))
    except SDEError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
