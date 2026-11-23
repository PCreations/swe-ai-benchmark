#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export."""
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
TECH_LEVELS = {"Tech I", "Tech II", "Tech III"}


def read_csv(sde, name):
    path = os.path.join(sde, name)
    with bz2.open(path, "rb") as fh:
        text = fh.read().decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def read_simple_yaml(path):
    """Parse a flat `key: value` YAML mapping (the ship volume file)."""
    result = {}
    if not os.path.exists(path):
        return result
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            key, _, value = line.rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            try:
                result[key] = float(value)
            except ValueError:
                continue
    return result


def to_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(row["typeID"])
            if tid is None:
                continue
            row["published"] = row.get("published", "0").strip() == "1"
            self.types[tid] = row
            if row["published"]:
                self.name_to_id.setdefault(row["typeName"], tid)
        self.groups = {to_int(r["groupID"]): r
                       for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {to_int(r["categoryID"]): r
                           for r in read_csv(path, "invCategories.csv.bz2")}
        self.market_groups = {to_int(r["marketGroupID"]): r
                              for r in read_csv(path, "invMarketGroups.csv.bz2")}
        meta_group_names = {to_int(r["metaGroupID"]): r["metaGroupName"]
                            for r in read_csv(path, "invMetaGroups.csv.bz2")}
        self.meta = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta[to_int(r["typeID"])] = meta_group_names.get(
                to_int(r["metaGroupID"]))

        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(to_int(r["typeID"]), to_int(r["activityID"]))] = \
                to_int(r["time"], 0)

        # blueprint -> list of (activity, product, qty); product -> blueprints
        self.bp_products = {}
        self.product_bps = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp = to_int(r["typeID"])
            prod = to_int(r["productTypeID"])
            qty = to_int(r["quantity"], 1)
            if not (self.is_published(bp) and self.is_published(prod)):
                continue
            self.bp_products.setdefault(bp, []).append((act, prod, qty))
            self.product_bps.setdefault(prod, []).append((act, bp, qty))

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            key = (to_int(r["typeID"]), to_int(r["activityID"]))
            self.materials.setdefault(key, []).append(
                (to_int(r["materialTypeID"]), to_int(r["quantity"], 0)))

        self.ship_volumes = read_simple_yaml(os.path.join(path, "ship_volumes.yaml"))

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def is_buildable(self, tid):
        return tid in self.product_bps

    def group_of(self, tid):
        return self.groups.get(to_int(self.types[tid]["groupID"]), {})

    def category_of(self, tid):
        return self.categories.get(to_int(self.group_of(tid).get("categoryID")), {})

    def market_path(self, tid):
        mg = to_int(self.types[tid].get("marketGroupID"))
        names = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            names.append(row["marketGroupName"])
            mg = to_int(row.get("parentGroupID"))
        if not names:
            return "None"
        return " > ".join(reversed(names))

    def tech_level(self, tid):
        name = self.meta.get(tid)
        return name if name in TECH_LEVELS else "Tech I"

    def volume_str(self, tid):
        if self.category_of(tid).get("categoryName") == "Ship":
            gname = self.group_of(tid).get("groupName")
            if gname in self.ship_volumes:
                return f"{self.ship_volumes[gname]:.2f}"
        raw = self.types[tid].get("volume", "0")
        try:
            d = Decimal(raw)
        except InvalidOperation:
            return raw
        text = format(d, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity, qty) or None."""
        tid = self.name_to_id.get(name)
        if tid is None:
            return None
        if tid in self.bp_products:
            act, prod, qty = sorted(self.bp_products[tid])[0]
            return prod, tid, act, qty
        if tid in self.product_bps:
            act, bp, qty = sorted(self.product_bps[tid])[0]
            return tid, bp, act, qty
        return None


def format_recipe(sde, product, bp, activity, qty):
    group = sde.group_of(product)
    cat = sde.category_of(product)
    seconds = sde.activity_time.get((bp, activity), 0)
    minutes = math.ceil(seconds / 60)
    rows = []
    for mat, mqty in sde.materials.get((bp, activity), []):
        mname = sde.types.get(mat, {}).get("typeName", str(mat))
        rows.append((mname, mqty, "Yes" if sde.is_buildable(mat) else "No"))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))
    lines = [
        f"ITEM: {sde.types[product]['typeName']} ({product})",
        f"Group: {cat.get('categoryName', '')} > {group.get('groupName', '')}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {sde.volume_str(product)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[activity]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
        "| Item | Quantity | Buildable |",
        "|:-:|:---:|---:|",
    ]
    for mname, mqty, buildable in rows:
        lines.append(f"| {mname} | {mqty} | {buildable} |")
    return "\n".join(lines)


def cmd_recipe(args):
    if not os.path.isdir(args.sde):
        print(f"Error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"Error: no buildable item or blueprint named '{args.name}'",
              file=sys.stderr)
        return 1
    print(format_recipe(sde, *resolved))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact typeName of a product or blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.set_defaults(func=cmd_recipe)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
