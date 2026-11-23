#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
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

TECH_LEVEL_BY_META_GROUP = {
    1: "Tech I",
    2: "Tech II",
    14: "Tech III",
    53: "Tech II",  # Structure Tech II
    54: "Tech I",  # Structure Tech I
}


def _none(value):
    if value is None:
        return None
    value = value.strip()
    if value == "" or value == "None":
        return None
    return value


def _int(value):
    value = _none(value)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return int(float(value))


def read_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    if os.path.exists(path):
        fh = bz2.open(path, "rt", encoding="utf-8", newline="")
    else:
        plain = path[:-4] if path.endswith(".bz2") else path
        if not os.path.exists(plain):
            raise FileNotFoundError(path)
        fh = open(plain, "r", encoding="utf-8", newline="")
    with fh:
        for row in csv.DictReader(fh):
            yield row


def load_simple_yaml_map(path):
    """Parse a flat `key: value` YAML mapping."""
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        pass
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line or line.startswith((" ", "\t")) or ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            key = key.strip().strip("'\"")
            val = val.strip().strip("'\"")
            if not val:
                continue
            try:
                result[key] = float(val)
            except ValueError:
                result[key] = val
    return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = sde_dir
        self.types = {}
        self.name_to_id = {}
        for r in read_csv(sde_dir, "invTypes.csv.bz2"):
            if _int(r.get("published")) != 1:
                continue
            tid = int(r["typeID"])
            self.types[tid] = {
                "typeID": tid,
                "groupID": _int(r.get("groupID")),
                "typeName": r["typeName"],
                "volume": _none(r.get("volume")),
                "marketGroupID": _int(r.get("marketGroupID")),
            }
            self.name_to_id.setdefault(r["typeName"], tid)

        self.groups = {}
        for r in read_csv(sde_dir, "invGroups.csv.bz2"):
            self.groups[int(r["groupID"])] = {
                "name": r["groupName"],
                "categoryID": _int(r.get("categoryID")),
            }
        self.categories = {}
        for r in read_csv(sde_dir, "invCategories.csv.bz2"):
            self.categories[int(r["categoryID"])] = r["categoryName"]
        self.market_groups = {}
        for r in read_csv(sde_dir, "invMarketGroups.csv.bz2"):
            self.market_groups[int(r["marketGroupID"])] = {
                "name": r["marketGroupName"],
                "parent": _int(r.get("parentGroupID")),
            }
        self.meta_types = {}
        for r in read_csv(sde_dir, "invMetaTypes.csv.bz2"):
            self.meta_types[int(r["typeID"])] = _int(r.get("metaGroupID"))
        self.meta_groups = {}
        for r in read_csv(sde_dir, "invMetaGroups.csv.bz2"):
            self.meta_groups[int(r["metaGroupID"])] = r["metaGroupName"]

        # (blueprintID, activityID) -> time in seconds
        self.activity_time = {}
        for r in read_csv(sde_dir, "industryActivity.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in BUILD_ACTIVITIES:
                self.activity_time[(int(r["typeID"]), act)] = _int(r.get("time")) or 0

        # (blueprintID, activityID) -> (productID, qty); productID -> [(bp, act)]
        self.bp_products = {}
        self.product_sources = {}
        for r in read_csv(sde_dir, "industryActivityProducts.csv.bz2"):
            act = _int(r.get("activityID"))
            if act not in BUILD_ACTIVITIES:
                continue
            bp = int(r["typeID"])
            prod = int(r["productTypeID"])
            qty = _int(r.get("quantity")) or 0
            self.bp_products.setdefault((bp, act), (prod, qty))
            self.product_sources.setdefault(prod, []).append((bp, act))

        self.bp_materials = {}
        for r in read_csv(sde_dir, "industryActivityMaterials.csv.bz2"):
            act = _int(r.get("activityID"))
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.bp_materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), _int(r.get("quantity")) or 0)
            )

        self.ship_volumes = load_simple_yaml_map(
            os.path.join(sde_dir, "ship_volumes.yaml")
        )

    # ---- helpers -------------------------------------------------------
    def _source_rank(self, source):
        bp, act = source
        published = bp in self.types
        return (0 if published else 1, 0 if act == MANUFACTURING else 1, bp)

    def find_recipe(self, product_id):
        sources = self.product_sources.get(product_id, [])
        if not sources:
            return None
        return sorted(sources, key=self._source_rank)[0]

    def is_buildable(self, type_id):
        return any(bp in self.types for bp, _ in self.product_sources.get(type_id, []))

    def category_name(self, type_id):
        g = self.groups.get(self.types[type_id]["groupID"])
        if not g:
            return None
        return self.categories.get(g["categoryID"])

    def group_name(self, type_id):
        g = self.groups.get(self.types[type_id]["groupID"])
        return g["name"] if g else None

    def market_path(self, type_id):
        mg = self.types[type_id]["marketGroupID"]
        names = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            names.append(self.market_groups[mg]["name"])
            mg = self.market_groups[mg]["parent"]
        if not names:
            return "None"
        return " > ".join(reversed(names))

    def tech_level(self, type_id):
        mg = self.meta_types.get(type_id)
        if mg in TECH_LEVEL_BY_META_GROUP:
            return TECH_LEVEL_BY_META_GROUP[mg]
        name = self.meta_groups.get(mg)
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, type_id):
        t = self.types[type_id]
        if self.category_name(type_id) == SHIP_CATEGORY_NAME:
            gname = self.group_name(type_id)
            if gname in self.ship_volumes:
                return Decimal(str(self.ship_volumes[gname]))
        try:
            return Decimal(t["volume"]) if t["volume"] is not None else Decimal(0)
        except InvalidOperation:
            return Decimal(0)


def format_volume(value):
    """At least two decimals, more only if significant."""
    s = format(value.normalize() if value != 0 else Decimal(0), "f")
    if "." in s:
        whole, frac = s.split(".", 1)
        frac = frac.rstrip("0")
    else:
        whole, frac = s, ""
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return "{}.{}".format(whole, frac)


def cmd_recipe(args):
    sde = SDE(args.sde)
    name = args.name
    tid = sde.name_to_id.get(name)
    if tid is None:
        print("Error: unknown item '{}'".format(name), file=sys.stderr)
        return 1

    recipe = None
    product_id = tid
    for act in BUILD_ACTIVITIES:
        if (tid, act) in sde.bp_products:
            recipe = (tid, act)
            product_id = sde.bp_products[(tid, act)][0]
            break
    if recipe is None:
        recipe = sde.find_recipe(tid)
    if recipe is None:
        print("Error: no recipe found for '{}'".format(name), file=sys.stderr)
        return 1
    if product_id not in sde.types:
        print("Error: product of '{}' is not published".format(name), file=sys.stderr)
        return 1

    bp, act = recipe
    _, out_qty = sde.bp_products[recipe]
    seconds = sde.activity_time.get(recipe, 0)
    minutes = int(math.ceil(seconds / 60.0))

    mats = []
    for mid, qty in sde.bp_materials.get(recipe, []):
        t = sde.types.get(mid)
        mname = t["typeName"] if t else str(mid)
        mats.append((mname, qty, "Yes" if sde.is_buildable(mid) else "No"))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))

    lines = [
        "ITEM: {} ({})".format(sde.types[product_id]["typeName"], product_id),
        "Group: {} > {}".format(
            sde.category_name(product_id), sde.group_name(product_id)
        ),
        "Market Group: {}".format(sde.market_path(product_id)),
        "Tech Level: {}".format(sde.tech_level(product_id)),
        "Volume: {}".format(format_volume(sde.volume(product_id))),
        "",
        "Recipe:",
        "Activity: {}".format(ACTIVITY_NAMES[act]),
        "Output Quantity: {}".format(out_qty),
        "Run Time: {}".format(minutes),
        "| Item | Quantity | Buildable |",
        "|:-:|:---:|---:|",
    ]
    for mname, qty, buildable in mats:
        lines.append("| {} | {} | {} |".format(mname, qty, buildable))
    print("\n".join(lines))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="EVE Online industry helper")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    args = parser.parse_args(argv)
    if args.command == "recipe":
        return cmd_recipe(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
