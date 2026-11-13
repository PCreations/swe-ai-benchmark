#!/usr/bin/env python3
"""EVE Online industry planning CLI using the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import math
import os
import sys
from decimal import Decimal, InvalidOperation

csv.field_size_limit(sys.maxsize)

MANUFACTURING = 1
REACTIONS = 11
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {"Tech I", "Tech II", "Tech III"}


def none_or(value, conv=int):
    if value is None:
        return None
    value = value.strip()
    if value == "" or value == "None":
        return None
    try:
        return conv(value)
    except (ValueError, InvalidOperation):
        try:
            return conv(float(value))
        except Exception:
            return None


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if not os.path.exists(path):
        alt = path[:-4] if path.endswith(".bz2") else path
        if os.path.exists(alt):
            with open(alt, newline="", encoding="utf-8") as fh:
                yield from csv.DictReader(fh)
            return
        raise FileNotFoundError(path)
    with bz2.open(path, "rt", newline="", encoding="utf-8") as fh:
        yield from csv.DictReader(fh)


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
            try:
                result[str(k)] = Decimal(str(v))
            except InvalidOperation:
                pass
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
                pass
    return result


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = none_or(r["typeID"])
            if tid is None:
                continue
            published = none_or(r.get("published"), int) == 1
            self.types[tid] = {
                "id": tid,
                "name": r["typeName"],
                "group": none_or(r["groupID"]),
                "volume": none_or(r.get("volume"), Decimal),
                "published": published,
                "market": none_or(r.get("marketGroupID")),
            }
            if published:
                self.name_to_id.setdefault(r["typeName"], tid)

        self.groups = {}
        for r in read_csv(path, "invGroups.csv.bz2"):
            self.groups[none_or(r["groupID"])] = (none_or(r["categoryID"]), r["groupName"])
        self.categories = {}
        for r in read_csv(path, "invCategories.csv.bz2"):
            self.categories[none_or(r["categoryID"])] = r["categoryName"]
        self.market_groups = {}
        for r in read_csv(path, "invMarketGroups.csv.bz2"):
            self.market_groups[none_or(r["marketGroupID"])] = (
                none_or(r["parentGroupID"]),
                r["marketGroupName"],
            )
        self.meta_group_names = {}
        for r in read_csv(path, "invMetaGroups.csv.bz2"):
            self.meta_group_names[none_or(r["metaGroupID"])] = r["metaGroupName"]
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta_types[none_or(r["typeID"])] = none_or(r["metaGroupID"])

        self.bp_products = {}
        self.product_bps = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = none_or(r["activityID"])
            if act not in ACTIVITY_NAMES:
                continue
            bp = none_or(r["typeID"])
            prod = none_or(r["productTypeID"])
            qty = none_or(r["quantity"]) or 0
            self.bp_products.setdefault(bp, {})[act] = (prod, qty)
            self.product_bps.setdefault(prod, []).append((bp, act))

        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            act = none_or(r["activityID"])
            if act in ACTIVITY_NAMES:
                self.times[(none_or(r["typeID"]), act)] = none_or(r["time"]) or 0

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = none_or(r["activityID"])
            if act not in ACTIVITY_NAMES:
                continue
            key = (none_or(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (none_or(r["materialTypeID"]), none_or(r["quantity"]) or 0)
            )

        self.ship_volumes = load_ship_volumes(path)

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def blueprints_for(self, product_id):
        cands = [
            (bp, act)
            for bp, act in self.product_bps.get(product_id, [])
            if self.is_published(bp)
        ]
        cands.sort(key=lambda x: (x[1], x[0]))
        return cands

    def is_buildable(self, tid):
        return bool(self.blueprints_for(tid))

    def category_group(self, tid):
        gid = self.types[tid]["group"]
        cat_id, group_name = self.groups.get(gid, (None, ""))
        return self.categories.get(cat_id, ""), group_name

    def market_path(self, tid):
        mg = self.types[tid]["market"]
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
        name = self.meta_group_names.get(self.meta_types.get(tid))
        return name if name in TECH_LEVELS else "Tech I"

    def volume(self, tid):
        cat, group = self.category_group(tid)
        if cat == "Ship" and group in self.ship_volumes:
            return self.ship_volumes[group]
        return self.types[tid]["volume"] or Decimal(0)


def format_volume(vol):
    s = format(Decimal(vol).normalize(), "f")
    if "." in s:
        whole, frac = s.split(".")
        frac = frac.rstrip("0")
    else:
        whole, frac = s, ""
    return f"{whole}.{frac.ljust(2, '0')}"


def resolve(sde, name):
    tid = sde.name_to_id.get(name)
    if tid is None:
        raise SystemExit(f"Error: item '{name}' not found")
    if tid in sde.bp_products:
        acts = sde.bp_products[tid]
        act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
        return acts[act][0], tid, act
    bps = sde.blueprints_for(tid)
    if not bps:
        bps = sorted(sde.product_bps.get(tid, []), key=lambda x: (x[1], x[0]))
    if not bps:
        raise SystemExit(f"Error: no recipe found for '{name}'")
    bp, act = bps[0]
    return tid, bp, act


def cmd_recipe(args):
    sde = SDE(args.sde)
    product, bp, act = resolve(sde, args.name)
    if product not in sde.types:
        raise SystemExit("Error: product type missing from SDE")
    cat, group = sde.category_group(product)
    qty = sde.bp_products[bp][act][1]
    minutes = math.ceil(sde.times.get((bp, act), 0) / 60)

    mats = []
    for mid, mq in sde.materials.get((bp, act), []):
        t = sde.types.get(mid)
        mname = t["name"] if t else str(mid)
        mats.append((mname, mq, "Yes" if sde.is_buildable(mid) else "No"))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))

    lines = [
        f"ITEM: {sde.types[product]['name']} ({product})",
        f"Group: {cat} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {format_volume(sde.volume(product))}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
        "| Item | Quantity | Buildable |",
        "|:-:|:---:|---:|",
    ]
    for mname, mq, b in mats:
        lines.append(f"| {mname} | {mq} | {b} |")
    print("\n".join(lines))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show recipe for a product or blueprint")
    p.add_argument("name", nargs="+")
    p.add_argument("--sde", required=True)
    args = parser.parse_args(argv)
    if args.command == "recipe":
        args.name = " ".join(args.name)
        cmd_recipe(args)
        return 0
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
