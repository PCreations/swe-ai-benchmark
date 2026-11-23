#!/usr/bin/env python3
"""EVE Online industry planner CLI built on the Static Data Export (SDE)."""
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
TECH_LEVELS = {"1": "Tech I", "2": "Tech II", "14": "Tech III"}


def read_csv(sde, name):
    path = os.path.join(sde, name)
    opener = bz2.open if name.endswith(".bz2") else open
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def none(v):
    return v is None or v == "" or v == "None"


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # type: ignore

        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        for k, v in data.items():
            result[str(k)] = Decimal(str(v))
        return result
    except ImportError:
        pass
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            key = key.strip().strip("'\"")
            val = val.strip().strip("'\"")
            try:
                result[key] = Decimal(val)
            except InvalidOperation:
                continue
    return result


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            if r.get("published") != "1":
                continue
            tid = int(r["typeID"])
            self.types[tid] = r
            self.name_to_id.setdefault(r["typeName"], tid)
        self.groups = {int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {
            int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")
        }
        self.market_groups = {
            int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_types = {
            int(r["typeID"]): r for r in read_csv(path, "invMetaTypes.csv.bz2")
        }

        # blueprint -> activity -> (product, qty)
        self.bp_products = {}
        # product -> list of (blueprint, activity)
        self.product_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in ACTIVITY_NAMES:
                continue
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            if bp not in self.types or prod not in self.types:
                continue
            self.bp_products.setdefault(bp, {})[act] = (prod, qty)
            self.product_sources.setdefault(prod, []).append((bp, act))

        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.times[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            key = (int(r["typeID"]), int(r["activityID"]))
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), int(r["quantity"]))
            )

        self.ship_volumes = load_ship_volumes(path)

    def name(self, tid):
        t = self.types.get(tid)
        return t["typeName"] if t is not None else str(tid)

    def group_and_category(self, tid):
        t = self.types[tid]
        g = self.groups.get(int(t["groupID"]))
        if g is None:
            return "Unknown", "Unknown"
        c = self.categories.get(int(g["categoryID"]))
        return (c["categoryName"] if c else "Unknown"), g["groupName"]

    def market_path(self, tid):
        mg = self.types[tid].get("marketGroupID")
        if none(mg):
            return "None"
        parts = []
        cur = int(mg)
        seen = set()
        while cur in self.market_groups and cur not in seen:
            seen.add(cur)
            row = self.market_groups[cur]
            parts.append(row["marketGroupName"])
            parent = row.get("parentGroupID")
            if none(parent):
                break
            cur = int(parent)
        if not parts:
            return "None"
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mt = self.meta_types.get(tid)
        if mt is None:
            return "Tech I"
        return TECH_LEVELS.get(mt.get("metaGroupID"), "Tech I")

    def volume(self, tid):
        category, group = self.group_and_category(tid)
        if category == "Ship" and group in self.ship_volumes:
            return format_volume(self.ship_volumes[group])
        try:
            return format_volume(Decimal(self.types[tid]["volume"]))
        except (InvalidOperation, TypeError):
            return "0.00"

    def is_buildable(self, tid):
        return tid in self.product_sources

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity_id) for a product/blueprint name."""
        tid = self.name_to_id.get(name)
        if tid is None:
            return None
        if tid in self.bp_products:
            acts = self.bp_products[tid]
            act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
            return acts[act][0], tid, act
        sources = self.product_sources.get(tid)
        if not sources:
            return tid, None, None
        sources = sorted(sources, key=lambda s: (0 if s[1] == MANUFACTURING else 1, s[0]))
        bp, act = sources[0]
        return tid, bp, act


def format_volume(d):
    d = Decimal(d)
    s = format(d.normalize(), "f") if d != 0 else "0"
    whole, _, frac = s.partition(".")
    frac = frac.rstrip("0").ljust(2, "0")
    return f"{whole}.{frac}"


def render_table(rows):
    headers = ["Item", "Quantity", "Buildable"]
    widths = [len(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))

    def line(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    sep = "|:" + "-" * widths[0] + ":|:" + "-" * widths[1] + ":|" + "-" * (widths[2] + 1) + ":|"
    return [line(headers), sep] + [line(r) for r in rows]


def cmd_recipe(args):
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"Error: unknown item '{args.name}'", file=sys.stderr)
        return 1
    product, bp, act = resolved
    if bp is None:
        print(f"Error: '{args.name}' has no manufacturing or reaction recipe", file=sys.stderr)
        return 1

    category, group = sde.group_and_category(product)
    qty = sde.bp_products[bp][act][1]
    minutes = math.ceil(sde.times.get((bp, act), 0) / 60)

    mats = {}
    for mid, mq in sde.materials.get((bp, act), []):
        mats[mid] = mats.get(mid, 0) + mq
    rows = [
        [sde.name(mid), str(mq), "Yes" if sde.is_buildable(mid) else "No"]
        for mid, mq in mats.items()
    ]
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {sde.volume(product)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    lines.extend(render_table(rows))
    print("\n".join(lines))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint typeName")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    args = parser.parse_args(argv)
    if args.command != "recipe":
        parser.print_help()
        return 2
    args.name = " ".join(args.name)
    return cmd_recipe(args)


if __name__ == "__main__":
    sys.exit(main())
