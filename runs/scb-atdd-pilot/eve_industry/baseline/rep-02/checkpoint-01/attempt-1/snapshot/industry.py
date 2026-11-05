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


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if os.path.exists(path):
        fh = bz2.open(path, "rt", encoding="utf-8", newline="")
    else:
        plain = path[:-4] if path.endswith(".bz2") else path
        if not os.path.exists(plain):
            return []
        fh = open(plain, "r", encoding="utf-8", newline="")
    with fh:
        return list(csv.DictReader(fh))


def to_int(v, default=None):
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return int(Decimal(v))
        except (TypeError, ValueError, InvalidOperation):
            return default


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
        pass
    result = {}
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            key = key.strip().strip("'\"")
            val = val.strip().strip("'\"")
            if key and val:
                result[key] = val
    return result


def format_volume(value):
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    text = format(d, "f")
    if "." not in text:
        text += ".00"
    intpart, frac = text.split(".")
    frac = frac.rstrip("0")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{intpart}.{frac}"


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_ids = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(r["typeID"])
            if tid is None:
                continue
            r["_id"] = tid
            r["_published"] = to_int(r.get("published"), 0) == 1
            self.types[tid] = r
            self.name_to_ids.setdefault(r["typeName"], []).append(tid)
        self.groups = {to_int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {to_int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")}
        self.market_groups = {
            to_int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_groups = {
            to_int(r["metaGroupID"]): r["metaGroupName"] for r in read_csv(path, "invMetaGroups.csv.bz2")
        }
        self.meta_types = {
            to_int(r["typeID"]): to_int(r["metaGroupID"]) for r in read_csv(path, "invMetaTypes.csv.bz2")
        }
        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(to_int(r["typeID"]), to_int(r["activityID"]))] = to_int(r["time"], 0)
        # blueprint -> activity -> list of (product, qty)
        self.bp_products = {}
        # product -> list of (blueprint, activity)
        self.product_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            bp, act = to_int(r["typeID"]), to_int(r["activityID"])
            prod, qty = to_int(r["productTypeID"]), to_int(r["quantity"], 0)
            if act not in BUILD_ACTIVITIES:
                continue
            self.bp_products.setdefault(bp, {}).setdefault(act, []).append((prod, qty))
            self.product_sources.setdefault(prod, []).append((bp, act))
        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            bp, act = to_int(r["typeID"]), to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (bp, act)
            mats = self.materials.setdefault(key, {})
            mid = to_int(r["materialTypeID"])
            mats[mid] = mats.get(mid, 0) + to_int(r["quantity"], 0)
        self.ship_volumes = load_ship_volumes(path)

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["_published"])

    def find_type(self, name):
        ids = self.name_to_ids.get(name, [])
        pub = [i for i in ids if self.types[i]["_published"]]
        return sorted(pub)[0] if pub else None

    def sources_for(self, product):
        srcs = [
            (bp, act)
            for bp, act in self.product_sources.get(product, [])
            if self.is_published(bp)
        ]
        srcs.sort(key=lambda s: (0 if s[1] == MANUFACTURING else 1, s[0]))
        return srcs

    def is_buildable(self, tid):
        return bool(self.sources_for(tid))

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity_id) or None."""
        tid = self.find_type(name)
        if tid is None:
            return None
        if tid in self.bp_products:
            acts = self.bp_products[tid]
            act = MANUFACTURING if MANUFACTURING in acts else sorted(acts)[0]
            prod = acts[act][0][0]
            return prod, tid, act
        srcs = self.sources_for(tid)
        if not srcs:
            return None
        bp, act = srcs[0]
        return tid, bp, act

    def category_group(self, tid):
        t = self.types[tid]
        g = self.groups.get(to_int(t["groupID"]), {})
        c = self.categories.get(to_int(g.get("categoryID")), {})
        return c.get("categoryName", "Unknown"), g.get("groupName", "Unknown")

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
        name = self.meta_groups.get(self.meta_types.get(tid), "") or ""
        if "Tech III" in name:
            return "Tech III"
        if "Tech II" in name:
            return "Tech II"
        return "Tech I"

    def volume(self, tid):
        t = self.types[tid]
        cat, grp = self.category_group(tid)
        if cat == "Ship" and grp in self.ship_volumes:
            return format_volume(self.ship_volumes[grp])
        return format_volume(t.get("volume", "0"))


def render_table(rows):
    headers = ["Item", "Quantity", "Buildable"]
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)) + " |"]
    lines.append("|" + "|".join(":" + "-" * widths[i] + ":" for i in range(3)) + "|")
    for row in rows:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(row)) + " |")
    return lines


def cmd_recipe(args):
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"Error: no buildable item or blueprint named '{args.name}'", file=sys.stderr)
        return 1
    prod, bp, act = resolved
    if prod not in sde.types:
        print(f"Error: product type {prod} not found", file=sys.stderr)
        return 1
    out_qty = 0
    for p, q in sde.bp_products.get(bp, {}).get(act, []):
        if p == prod:
            out_qty = q
            break
    seconds = sde.activity_time.get((bp, act), 0)
    minutes = math.ceil(seconds / 60)
    cat, grp = sde.category_group(prod)

    mats = sde.materials.get((bp, act), {})
    rows = []
    for mid, qty in mats.items():
        mname = sde.types[mid]["typeName"] if mid in sde.types else str(mid)
        rows.append((mname, str(qty), "Yes" if sde.is_buildable(mid) else "No"))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        f"ITEM: {sde.types[prod]['typeName']} ({prod})",
        f"Group: {cat} > {grp}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {sde.volume(prod)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {out_qty}",
        f"Run Time: {minutes}",
    ]
    lines.extend(render_table(rows))
    print("\n".join(lines))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint typeName")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    args = parser.parse_args(argv)
    if args.command != "recipe":
        parser.print_help()
        return 1
    args.name = " ".join(args.name)
    return cmd_recipe(args)


if __name__ == "__main__":
    sys.exit(main())
