#!/usr/bin/env python3
"""EVE Online industry helper: recipe reports from the Static Data Export."""
import argparse
import bz2
import csv
import math
import os
import sys
from decimal import Decimal, InvalidOperation

MANUFACTURING = 1
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
SHIP_CATEGORY_NAME = "Ship"


def read_csv(sde, name):
    path = os.path.join(sde, name)
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


def to_int(value):
    if value is None or value in ("", "None"):
        return None
    try:
        return int(value)
    except ValueError:
        return int(float(value))


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    volumes = {}
    if not os.path.exists(path):
        return volumes
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            key = key.strip().strip("'\"")
            val = val.strip().strip("'\"")
            if not val:
                continue
            try:
                volumes[key] = Decimal(val)
            except InvalidOperation:
                continue
    return volumes


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}  # published only
        self.all_types = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = int(r["typeID"])
            self.all_types[tid] = r
            if r.get("published") == "1":
                self.types[tid] = r
        self.groups = {int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {
            int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")
        }
        self.market_groups = {
            int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_groups = {
            int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(path, "invMetaGroups.csv.bz2")
        }
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            mg = to_int(r.get("metaGroupID"))
            if mg is not None:
                self.meta_types[int(r["typeID"])] = mg

        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(int(r["typeID"]), int(r["activityID"]))] = to_int(r["time"]) or 0

        self.bp_products = {}  # (bpID, activity) -> (productID, qty)
        self.product_bps = {}  # productID -> [(bpID, activity)]
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod = int(r["typeID"]), int(r["productTypeID"])
            if bp not in self.types or prod not in self.types:
                continue
            qty = to_int(r["quantity"]) or 0
            self.bp_products.setdefault((bp, act), (prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))

        self.materials = {}  # (bpID, activity) -> [(matID, qty)]
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), to_int(r["quantity"]) or 0)
            )

        self.ship_volumes = load_ship_volumes(path)

        self.name_index = {}
        for tid in sorted(self.types):
            self.name_index.setdefault(self.types[tid]["typeName"], []).append(tid)

    def recipe_for_product(self, prod):
        cands = self.product_bps.get(prod, [])
        if not cands:
            return None
        return sorted(cands, key=lambda c: (0 if c[1] == MANUFACTURING else 1, c[0]))[0]

    def recipe_for_blueprint(self, bp):
        for act in BUILD_ACTIVITIES:
            if (bp, act) in self.bp_products:
                return (bp, act)
        return None

    def is_buildable(self, tid):
        return tid in self.product_bps

    def resolve(self, name):
        ids = self.name_index.get(name)
        if not ids:
            return None
        for tid in ids:
            rec = self.recipe_for_blueprint(tid)
            if rec:
                return self.bp_products[rec][0], rec
        for tid in ids:
            rec = self.recipe_for_product(tid)
            if rec:
                return tid, rec
        return ids[0], None

    def type_name(self, tid):
        r = self.all_types.get(tid)
        return r["typeName"] if r else str(tid)

    def group_line(self, tid):
        g = self.groups.get(to_int(self.all_types[tid]["groupID"]))
        if not g:
            return "Unknown > Unknown"
        c = self.categories.get(to_int(g["categoryID"]))
        cname = c["categoryName"] if c else "Unknown"
        return f"{cname} > {g['groupName']}"

    def market_path(self, tid):
        mg = to_int(self.all_types[tid].get("marketGroupID"))
        parts, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            parts.append(row["marketGroupName"])
            mg = to_int(row.get("parentGroupID"))
        return " > ".join(reversed(parts)) if parts else "None"

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg) if mg is not None else None
        return name if name in ("Tech I", "Tech II", "Tech III") else "Tech I"

    def is_ship(self, tid):
        g = self.groups.get(to_int(self.all_types[tid]["groupID"]))
        if not g:
            return False
        c = self.categories.get(to_int(g["categoryID"]))
        return bool(c and c["categoryName"] == SHIP_CATEGORY_NAME)

    def volume(self, tid):
        r = self.all_types[tid]
        if self.is_ship(tid):
            g = self.groups.get(to_int(r["groupID"]))
            if g and g["groupName"] in self.ship_volumes:
                return self.ship_volumes[g["groupName"]]
        try:
            return Decimal(r["volume"])
        except (InvalidOperation, TypeError):
            return Decimal(0)


def format_volume(v):
    """Trailing zeros stripped, but at least two decimals (15000.00, 0.025, 0.01)."""
    s = format(Decimal(v), "f")
    if "." in s:
        s = s.rstrip("0")
    whole, _, frac = s.partition(".")
    return f"{whole}.{frac.ljust(2, '0')}"


def cmd_recipe(args):
    sde = SDE(args.sde)
    res = sde.resolve(args.name)
    if res is None:
        print(f"Error: unknown item '{args.name}'", file=sys.stderr)
        return 1
    prod, rec = res
    if rec is None:
        print(f"Error: no manufacturing or reaction recipe for '{args.name}'", file=sys.stderr)
        return 1
    _, act = rec
    _, out_qty = sde.bp_products[rec]
    minutes = math.ceil(sde.activity_time.get(rec, 0) / 60)

    lines = [
        f"ITEM: {sde.type_name(prod)} ({prod})",
        f"Group: {sde.group_line(prod)}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {format_volume(sde.volume(prod))}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {out_qty}",
        f"Run Time: {minutes}",
        "| Item | Quantity | Buildable |",
        "|:-:|:---:|---:|",
    ]
    mats = sorted(
        ((sde.type_name(m), q, m) for m, q in sde.materials.get(rec, [])),
        key=lambda x: (x[0].lower(), x[0], x[2]),
    )
    for name, qty, mid in mats:
        lines.append(f"| {name} | {qty} | {'Yes' if sde.is_buildable(mid) else 'No'} |")
    print("\n".join(lines))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", nargs="+")
    p.add_argument("--sde", required=True)
    args = parser.parse_args(argv)
    if args.command == "recipe":
        args.name = " ".join(args.name)
        return cmd_recipe(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
