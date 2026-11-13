#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import io
import math
import os
import sys

MANUFACTURING = 1
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = ("Tech I", "Tech II", "Tech III")
SHIP_CATEGORY = "Ship"


def _none(value):
    if value is None:
        return None
    value = value.strip()
    return None if value in ("", "None") else value


def _int(value):
    value = _none(value)
    return None if value is None else int(float(value))


def read_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    if not os.path.exists(path) and name.endswith(".bz2"):
        plain = path[:-4]
        if os.path.exists(plain):
            path = plain
    if path.endswith(".bz2"):
        with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def read_simple_yaml(path):
    """Parse a flat `key: value` YAML mapping (no external dependency)."""
    result = {}
    if not os.path.exists(path):
        return result
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip()
            if line.lstrip().startswith("#"):
                continue
            if not line.strip() or line.startswith((" ", "\t")):
                continue
            if ":" not in line:
                continue
            key, _, value = line.rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            try:
                result[key] = float(value)
            except ValueError:
                continue
    return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = sde_dir
        self.types = {}
        for row in read_csv(sde_dir, "invTypes.csv.bz2"):
            tid = int(row["typeID"])
            self.types[tid] = {
                "id": tid,
                "name": row["typeName"],
                "group": _int(row.get("groupID")),
                "volume": row.get("volume"),
                "published": _int(row.get("published")) == 1,
                "market": _int(row.get("marketGroupID")),
            }
        self.groups = {}
        for row in read_csv(sde_dir, "invGroups.csv.bz2"):
            self.groups[int(row["groupID"])] = (row["groupName"], _int(row.get("categoryID")))
        self.categories = {
            int(r["categoryID"]): r["categoryName"]
            for r in read_csv(sde_dir, "invCategories.csv.bz2")
        }
        self.market_groups = {}
        for row in read_csv(sde_dir, "invMarketGroups.csv.bz2"):
            self.market_groups[int(row["marketGroupID"])] = (
                row["marketGroupName"],
                _int(row.get("parentGroupID")),
            )
        meta_groups = {
            int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(sde_dir, "invMetaGroups.csv.bz2")
        }
        self.meta = {}
        for row in read_csv(sde_dir, "invMetaTypes.csv.bz2"):
            mg = _int(row.get("metaGroupID"))
            if mg is not None:
                self.meta[int(row["typeID"])] = meta_groups.get(mg)

        self.times = {}
        for row in read_csv(sde_dir, "industryActivity.csv.bz2"):
            self.times[(int(row["typeID"]), int(row["activityID"]))] = _int(row["time"]) or 0

        # blueprint -> {activity: (product, qty)} ; product -> [(blueprint, activity)]
        self.bp_products = {}
        self.product_bps = {}
        for row in read_csv(sde_dir, "industryActivityProducts.csv.bz2"):
            act = int(row["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod = int(row["typeID"]), int(row["productTypeID"])
            qty = _int(row["quantity"]) or 0
            self.bp_products.setdefault(bp, {}).setdefault(act, (prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))

        self.materials = {}
        for row in read_csv(sde_dir, "industryActivityMaterials.csv.bz2"):
            act = int(row["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(row["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(row["materialTypeID"]), _int(row["quantity"]) or 0)
            )

        self.ship_volumes = read_simple_yaml(os.path.join(sde_dir, "ship_volumes.yaml"))

    # -- helpers ---------------------------------------------------------
    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def find_by_name(self, name):
        matches = sorted(t["id"] for t in self.types.values() if t["name"] == name and t["published"])
        return matches

    def blueprints_for(self, product):
        """Published blueprints producing `product`, sorted deterministically."""
        found = [
            (bp, act)
            for bp, act in self.product_bps.get(product, [])
            if self.is_published(bp)
        ]
        return sorted(set(found), key=lambda x: (x[1], x[0]))

    def is_buildable(self, tid):
        return bool(self.blueprints_for(tid))

    def group_info(self, tid):
        t = self.types[tid]
        gname, cat = self.groups.get(t["group"], ("Unknown", None))
        return self.categories.get(cat, "Unknown"), gname

    def market_path(self, tid):
        mg = self.types[tid]["market"]
        path, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            name, parent = self.market_groups[mg]
            path.append(name)
            mg = parent
        return " > ".join(reversed(path)) if path else "None"

    def tech_level(self, tid):
        level = self.meta.get(tid)
        return level if level in TECH_LEVELS else "Tech I"

    def volume(self, tid):
        category, group = self.group_info(tid)
        if category == SHIP_CATEGORY and group in self.ship_volumes:
            return "%.2f" % self.ship_volumes[group]
        raw = _none(self.types[tid]["volume"]) or "0"
        value = float(raw)
        text = ("%.10f" % value).rstrip("0")
        if text.endswith("."):
            text += "0"
        return text

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity) for a product or blueprint name."""
        ids = self.find_by_name(name)
        if not ids:
            raise LookupError("No published item named %r" % name)
        # Prefer interpreting the name as a blueprint if it is one.
        for tid in ids:
            acts = self.bp_products.get(tid)
            if acts:
                act = min(acts)
                prod = acts[act][0]
                return prod, tid, act
        for tid in ids:
            bps = self.blueprints_for(tid)
            if bps:
                bp, act = bps[0]
                return tid, bp, act
        raise LookupError("No manufacturing or reaction recipe for %r" % name)


def format_table(rows):
    header = ("Item", "Quantity", "Buildable")
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i]) for i in range(3)]
    lines = ["| " + " | ".join(header[i].ljust(widths[i]) for i in range(3)) + " |"]
    lines.append("|" + "|".join(":" + "-" * widths[i] + ":" for i in range(3)) + "|")
    for r in rows:
        lines.append("| " + " | ".join(r[i].ljust(widths[i]) for i in range(3)) + " |")
    return lines


def cmd_recipe(args):
    sde = SDE(args.sde)
    try:
        product, bp, act = sde.resolve(args.name)
    except LookupError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1
    if product not in sde.types:
        print("Error: product %d not found in invTypes" % product, file=sys.stderr)
        return 1
    category, group = sde.group_info(product)
    qty = sde.bp_products[bp][act][1]
    seconds = sde.times.get((bp, act), 0)
    minutes = int(math.ceil(seconds / 60.0))

    rows = []
    for mat, mqty in sde.materials.get((bp, act), []):
        mname = sde.types[mat]["name"] if mat in sde.types else str(mat)
        rows.append((mname, str(mqty), "Yes" if sde.is_buildable(mat) else "No"))
    rows.sort(key=lambda r: (r[0].lower(), r[0], int(r[1])))

    out = [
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
    ]
    out.extend(format_table(rows))
    sys.stdout.write("\n".join(out) + "\n")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact typeName of a product or blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    args = parser.parse_args(argv)
    if args.command == "recipe":
        return cmd_recipe(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
