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
TECH_LEVELS = {1: "Tech I", 2: "Tech II", 14: "Tech III"}


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if os.path.exists(path):
        fh = bz2.open(path, "rt", encoding="utf-8", newline="")
    else:
        plain = path[:-4] if path.endswith(".bz2") else path
        fh = open(plain, "r", encoding="utf-8", newline="")
    with fh:
        return list(csv.DictReader(fh))


def to_int(v, default=None):
    if v is None or v == "" or v == "None":
        return default
    try:
        return int(v)
    except ValueError:
        try:
            return int(float(v))
        except ValueError:
            return default


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    if not os.path.exists(path):
        return {}
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): str(v) for k, v in data.items()}
    except ImportError:
        pass
    out = {}
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            k, v = line.rsplit(":", 1)
            out[k.strip().strip("'\"")] = v.strip().strip("'\"")
    return out


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_ids = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(r["typeID"])
            self.types[tid] = r
            if r.get("published") == "1":
                self.name_to_ids.setdefault(r["typeName"], []).append(tid)
        self.groups = {to_int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {
            to_int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")
        }
        self.market_groups = {
            to_int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_types = {
            to_int(r["typeID"]): to_int(r["metaGroupID"])
            for r in read_csv(path, "invMetaTypes.csv.bz2")
        }
        self.meta_groups = {
            to_int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(path, "invMetaGroups.csv.bz2")
        }
        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.times[(to_int(r["typeID"]), to_int(r["activityID"]))] = to_int(r["time"], 0)
        self.bp_products = {}  # (bp, act) -> [(product, qty)]
        self.product_bps = {}  # product -> [(bp, act)]
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod, qty = to_int(r["typeID"]), to_int(r["productTypeID"]), to_int(r["quantity"], 0)
            self.bp_products.setdefault((bp, act), []).append((prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))
        self.materials = {}  # (bp, act) -> [(mat, qty)]
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = to_int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (to_int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (to_int(r["materialTypeID"]), to_int(r["quantity"], 0))
            )
        self.ship_volumes = load_ship_volumes(path)

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t) and t.get("published") == "1"

    def recipe_for_product(self, prod):
        cands = self.product_bps.get(prod, [])
        if not cands:
            return None
        cands = sorted(cands, key=lambda c: (not self.is_published(c[0]), c[1], c[0]))
        return cands[0]

    def is_buildable(self, tid):
        return any(self.is_published(bp) for bp, _ in self.product_bps.get(tid, []))

    def category_group(self, tid):
        t = self.types[tid]
        g = self.groups.get(to_int(t["groupID"]), {})
        c = self.categories.get(to_int(g.get("categoryID")), {})
        return c.get("categoryName", "None"), g.get("groupName", "None")

    def market_path(self, tid):
        mg = to_int(self.types[tid].get("marketGroupID"))
        parts, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            parts.append(row["marketGroupName"])
            mg = to_int(row.get("parentGroupID"))
        if not parts:
            return "None"
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg)
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return TECH_LEVELS.get(mg, "Tech I")

    def volume(self, tid):
        cat, grp = self.category_group(tid)
        if cat == "Ship" and grp in self.ship_volumes:
            return format_volume(self.ship_volumes[grp])
        return format_volume(self.types[tid].get("volume", "0"))


def format_volume(v):
    try:
        d = Decimal(str(v).strip())
    except InvalidOperation:
        return str(v)
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    whole, _, frac = s.partition(".")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{whole}.{frac}"


def render_table(headers, rows, aligns):
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)) + " |"]
    seps = []
    for i, a in enumerate(aligns):
        w = widths[i] + 2
        if a == "center":
            seps.append(":" + "-" * (w - 2) + ":")
        elif a == "right":
            seps.append("-" * (w - 1) + ":")
        else:
            seps.append("-" * w)
    lines.append("|" + "|".join(seps) + "|")
    for row in rows:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(row)) + " |")
    return lines


def resolve(sde, name):
    """Return (product, blueprint, activity) for a product or blueprint name."""
    ids = sde.name_to_ids.get(name)
    if not ids:
        return None
    for tid in sorted(ids):
        for a in BUILD_ACTIVITIES:
            if (tid, a) in sde.bp_products:
                return sde.bp_products[(tid, a)][0][0], tid, a
    for tid in sorted(ids):
        rec = sde.recipe_for_product(tid)
        if rec:
            return tid, rec[0], rec[1]
    return None


def cmd_recipe(args):
    sde = SDE(args.sde)
    name = args.name
    if name not in sde.name_to_ids:
        print(f"Error: no published item named '{name}'", file=sys.stderr)
        return 1
    res = resolve(sde, name)
    if res is None:
        print(f"Error: '{name}' has no manufacturing or reaction recipe", file=sys.stderr)
        return 1
    product, bp, act = res

    out_qty = 0
    for p, q in sde.bp_products[(bp, act)]:
        if p == product:
            out_qty = q
            break
    run_time = math.ceil(sde.times.get((bp, act), 0) / 60)

    mats = {}
    for m, q in sde.materials.get((bp, act), []):
        mats[m] = mats.get(m, 0) + q
    rows = []
    for m, q in mats.items():
        mname = sde.types[m]["typeName"] if m in sde.types else str(m)
        rows.append((mname, str(q), "Yes" if sde.is_buildable(m) else "No"))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    cat, grp = sde.category_group(product)
    lines = [
        f"ITEM: {sde.types[product]['typeName']} ({product})",
        f"Group: {cat} > {grp}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {sde.volume(product)}",
        "",
        "Recipe:",
        f"Activity: {'Reactions' if act == REACTIONS else 'Manufacturing'}",
        f"Output Quantity: {out_qty}",
        f"Run Time: {run_time}",
    ]
    lines += render_table(["Item", "Quantity", "Buildable"], rows, ["center", "center", "right"])
    print("\n".join(lines))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py")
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
