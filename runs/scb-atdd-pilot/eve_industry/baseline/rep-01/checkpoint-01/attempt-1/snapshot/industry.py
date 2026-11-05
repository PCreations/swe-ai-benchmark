#!/usr/bin/env python3
"""EVE Online industry planning CLI based on the Static Data Export (SDE)."""

import argparse
import bz2
import csv
import math
import os
import sys
from decimal import Decimal, InvalidOperation

MANUFACTURING = 1
REACTIONS = 11
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}

csv.field_size_limit(sys.maxsize)


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if os.path.exists(path):
        fh = bz2.open(path, "rt", encoding="utf-8", newline="")
    else:
        plain = path[:-4] if path.endswith(".bz2") else path
        fh = open(plain, "r", encoding="utf-8", newline="")
    with fh:
        for row in csv.DictReader(fh):
            yield row


def to_int(value):
    if value is None or value in ("", "None"):
        return None
    try:
        return int(value)
    except ValueError:
        return int(float(value))


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    if not os.path.exists(path):
        return {}
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        result = {}
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.split("#", 1)[0].rstrip()
                if not line.strip() or ":" not in line:
                    continue
                key, _, val = line.rpartition(":")
                key = key.strip().strip("'\"")
                val = val.strip().strip("'\"")
                try:
                    result[key] = float(val)
                except ValueError:
                    continue
        return result


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(row["typeID"])
            published = to_int(row.get("published")) == 1
            self.types[tid] = {
                "id": tid,
                "name": row["typeName"],
                "groupID": to_int(row["groupID"]),
                "volume": row.get("volume"),
                "marketGroupID": to_int(row.get("marketGroupID")),
                "published": published,
            }
            if published:
                self.name_to_id.setdefault(row["typeName"], tid)

        self.groups = {}
        for row in read_csv(path, "invGroups.csv.bz2"):
            self.groups[to_int(row["groupID"])] = (
                to_int(row["categoryID"]),
                row["groupName"],
            )
        self.categories = {}
        for row in read_csv(path, "invCategories.csv.bz2"):
            self.categories[to_int(row["categoryID"])] = row["categoryName"]
        self.market_groups = {}
        for row in read_csv(path, "invMarketGroups.csv.bz2"):
            self.market_groups[to_int(row["marketGroupID"])] = (
                to_int(row["parentGroupID"]),
                row["marketGroupName"],
            )
        self.meta_groups = {}
        for row in read_csv(path, "invMetaGroups.csv.bz2"):
            self.meta_groups[to_int(row["metaGroupID"])] = row["metaGroupName"]
        self.meta_types = {}
        for row in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta_types[to_int(row["typeID"])] = to_int(row["metaGroupID"])

        # blueprint -> {activity: [(product, qty)]}
        self.bp_products = {}
        # product -> [(blueprint, activity, qty)]
        self.product_sources = {}
        for row in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(row["activityID"])
            if act not in ACTIVITY_NAMES:
                continue
            bp = to_int(row["typeID"])
            prod = to_int(row["productTypeID"])
            qty = to_int(row["quantity"]) or 0
            self.bp_products.setdefault(bp, {}).setdefault(act, []).append((prod, qty))
            self.product_sources.setdefault(prod, []).append((bp, act, qty))

        self.activity_time = {}
        for row in read_csv(path, "industryActivity.csv.bz2"):
            act = to_int(row["activityID"])
            if act in ACTIVITY_NAMES:
                self.activity_time[(to_int(row["typeID"]), act)] = to_int(row["time"]) or 0

        self.materials = {}
        for row in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = to_int(row["activityID"])
            if act not in ACTIVITY_NAMES:
                continue
            key = (to_int(row["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (to_int(row["materialTypeID"]), to_int(row["quantity"]) or 0)
            )

        self.ship_volumes = load_ship_volumes(path)

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def sources_for(self, product_id):
        """Blueprint sources for a product, published blueprints first."""
        srcs = self.product_sources.get(product_id, [])
        pub = [s for s in srcs if self.is_published(s[0])]
        chosen = pub or srcs
        return sorted(chosen, key=lambda s: (s[1] != MANUFACTURING, s[0]))

    def is_buildable(self, tid):
        return any(self.is_published(bp) for bp, _, _ in self.product_sources.get(tid, []))

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity, output_qty)."""
        tid = self.name_to_id.get(name)
        if tid is None:
            raise LookupError("Unknown item: %r" % name)
        if tid in self.bp_products:
            acts = self.bp_products[tid]
            act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
            prod, qty = acts[act][0]
            return prod, tid, act, qty
        srcs = self.sources_for(tid)
        if not srcs:
            raise LookupError("No recipe found for: %r" % name)
        bp, act, qty = srcs[0]
        return tid, bp, act, qty

    def group_line(self, tid):
        cat_id, group_name = self.groups.get(self.types[tid]["groupID"], (None, "Unknown"))
        return self.categories.get(cat_id, "Unknown"), group_name

    def market_path(self, tid):
        mg = self.types[tid]["marketGroupID"]
        parts = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            parent, name = self.market_groups[mg]
            parts.append(name)
            mg = parent
        if not parts:
            return "None"
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg) if mg is not None else None
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, tid):
        category, group = self.group_line(tid)
        if category == "Ship" and group in self.ship_volumes:
            return "%.2f" % float(self.ship_volumes[group])
        return format_volume(self.types[tid]["volume"])


def format_volume(raw):
    try:
        d = Decimal(str(raw))
    except (InvalidOperation, TypeError):
        return "0.0"
    s = format(d.normalize(), "f")
    if "." not in s:
        s += ".0"
    return s


def cmd_recipe(args):
    sde = SDE(args.sde)
    try:
        product, bp, act, qty = sde.resolve(args.name)
    except LookupError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1

    category, group = sde.group_line(product)
    seconds = sde.activity_time.get((bp, act), 0)
    minutes = int(math.ceil(seconds / 60.0))

    mats = []
    for mid, mqty in sde.materials.get((bp, act), []):
        mname = sde.types[mid]["name"] if mid in sde.types else str(mid)
        mats.append((mname, mqty, "Yes" if sde.is_buildable(mid) else "No"))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))

    lines = [
        "ITEM: %s (%d)" % (sde.types[product]["name"], product),
        "Group: %s > %s" % (category, group),
        "Market Group: %s" % sde.market_path(product),
        "Tech Level: %s" % sde.tech_level(product),
        "Volume: %s" % sde.volume(product),
        "",
        "Recipe:",
        "Activity: %s" % ACTIVITY_NAMES[act],
        "Output Quantity: %d" % qty,
        "Run Time: %d" % minutes,
        "| Item | Quantity | Buildable |",
        "|:-:|:---:|---:|",
    ]
    for mname, mqty, buildable in mats:
        lines.append("| %s | %d | %s |" % (mname, mqty, buildable))
    print("\n".join(lines))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    args = parser.parse_args(argv)
    if args.command != "recipe":
        parser.print_help()
        return 2
    args.name = " ".join(args.name)
    return cmd_recipe(args)


if __name__ == "__main__":
    sys.exit(main())
