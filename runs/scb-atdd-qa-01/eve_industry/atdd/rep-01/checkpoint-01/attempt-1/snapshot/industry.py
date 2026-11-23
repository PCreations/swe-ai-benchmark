#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import math
import sys
from pathlib import Path

MANUFACTURING = 1
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {"Tech I", "Tech II", "Tech III"}


def _none(value):
    return None if value in (None, "", "None") else value


def read_csv(sde_dir, name):
    path = Path(sde_dir) / f"{name}.csv.bz2"
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def read_simple_yaml(path):
    """Parse a flat `key: value` YAML mapping (as used by ship_volumes.yaml)."""
    result = {}
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip() or line.startswith((" ", "\t")) or ":" not in line:
                continue
            key, _, value = line.rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            if not value:
                continue
            try:
                result[key] = float(value)
            except ValueError:
                result[key] = value
    return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = Path(sde_dir)
        self.types = {}
        self.names = {}
        for row in read_csv(sde_dir, "invTypes"):
            if row.get("published") != "1":
                continue
            tid = int(row["typeID"])
            self.types[tid] = row
            self.names.setdefault(row["typeName"], tid)
        self.groups = {int(r["groupID"]): r for r in read_csv(sde_dir, "invGroups")}
        self.categories = {int(r["categoryID"]): r for r in read_csv(sde_dir, "invCategories")}
        self.market_groups = {int(r["marketGroupID"]): r for r in read_csv(sde_dir, "invMarketGroups")}
        self.meta_groups = {int(r["metaGroupID"]): r["metaGroupName"] for r in read_csv(sde_dir, "invMetaGroups")}
        self.meta_types = {}
        for r in read_csv(sde_dir, "invMetaTypes"):
            mg = _none(r.get("metaGroupID"))
            if mg is not None:
                self.meta_types[int(r["typeID"])] = int(mg)

        self.times = {}
        for r in read_csv(sde_dir, "industryActivity"):
            self.times[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        # blueprint typeID -> (activityID, productTypeID, quantity)
        self.bp_products = {}
        # product typeID -> list of (blueprintID, activityID, quantity)
        self.product_bps = {}
        for r in read_csv(sde_dir, "industryActivityProducts"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            if bp not in self.types or prod not in self.types:
                continue
            self.bp_products.setdefault(bp, (act, prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act, qty))

        self.materials = {}
        for r in read_csv(sde_dir, "industryActivityMaterials"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append((int(r["materialTypeID"]), int(r["quantity"])))

        ship_file = self.dir / "ship_volumes.yaml"
        self.ship_volumes = read_simple_yaml(ship_file) if ship_file.exists() else {}

    # -- lookups -----------------------------------------------------------
    def resolve_recipe(self, name):
        """Return (blueprintID, activityID, productID, quantity) for a name."""
        tid = self.names.get(name)
        if tid is None:
            raise KeyError(f"Unknown item: {name}")
        if tid in self.bp_products:
            act, prod, qty = self.bp_products[tid]
            return tid, act, prod, qty
        options = self.product_bps.get(tid)
        if not options:
            raise KeyError(f"No recipe found for: {name}")
        bp, act, qty = sorted(options, key=lambda o: (o[1], o[0]))[0]
        return bp, act, tid, qty

    def is_buildable(self, type_id):
        return type_id in self.product_bps

    def group_path(self, type_id):
        group = self.groups[int(self.types[type_id]["groupID"])]
        category = self.categories[int(group["categoryID"])]
        return category["categoryName"], group["groupName"]

    def market_path(self, type_id):
        mg = _none(self.types[type_id].get("marketGroupID"))
        parts = []
        seen = set()
        while mg is not None and int(mg) in self.market_groups and int(mg) not in seen:
            seen.add(int(mg))
            row = self.market_groups[int(mg)]
            parts.append(row["marketGroupName"])
            mg = _none(row.get("parentGroupID"))
        return " > ".join(reversed(parts)) if parts else "None"

    def tech_level(self, type_id):
        name = self.meta_groups.get(self.meta_types.get(type_id))
        return name if name in TECH_LEVELS else "Tech I"

    def volume(self, type_id):
        category, group = self.group_path(type_id)
        if category == "Ship" and group in self.ship_volumes:
            return f"{float(self.ship_volumes[group]):.2f}"
        raw = _none(self.types[type_id].get("volume"))
        return str(float(raw)) if raw is not None else "0.0"


def format_table(rows):
    header = ("Item", "Quantity", "Buildable")
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i]) for i in range(3)]
    out = ["| " + " | ".join(h.ljust(w) for h, w in zip(header, widths)) + " |"]
    out.append("|" + "|".join([":" + "-" * widths[0] + ":", ":" + "-" * widths[1] + ":", "-" * (widths[2] + 1) + ":"]) + "|")
    for r in rows:
        out.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    return out


def cmd_recipe(args):
    sde = SDE(args.sde)
    try:
        bp, act, prod, qty = sde.resolve_recipe(" ".join(args.name))
    except KeyError as exc:
        print(f"Error: {exc.args[0]}", file=sys.stderr)
        return 1
    category, group = sde.group_path(prod)
    seconds = sde.times.get((bp, act), 0)
    rows = []
    for mat_id, mat_qty in sde.materials.get((bp, act), []):
        mat = sde.types.get(mat_id)
        mat_name = mat["typeName"] if mat else str(mat_id)
        rows.append((mat_name, str(mat_qty), "Yes" if sde.is_buildable(mat_id) else "No"))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        f"ITEM: {sde.types[prod]['typeName']} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {sde.volume(prod)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {math.ceil(seconds / 60)}",
    ]
    lines.extend(format_table(rows))
    print("\n".join(lines))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command", required=True)
    p_recipe = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p_recipe.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p_recipe.add_argument("--sde", required=True, help="Path to the SDE directory")
    p_recipe.set_defaults(func=cmd_recipe)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
