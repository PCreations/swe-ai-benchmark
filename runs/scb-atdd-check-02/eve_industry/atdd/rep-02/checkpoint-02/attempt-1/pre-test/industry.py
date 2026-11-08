#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
from __future__ import annotations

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


# --------------------------------------------------------------------------
# Loading helpers
# --------------------------------------------------------------------------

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
    opener = bz2.open if name.endswith(".bz2") else open
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def read_flat_yaml(path):
    """Parse a flat `key: value` YAML mapping (as used by ship_volumes.yaml)."""
    try:
        import yaml  # type: ignore
    except ImportError:  # pragma: no cover - fallback parser
        yaml = None
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if yaml is not None:
        data = yaml.safe_load(text) or {}
        return {str(k): v for k, v in data.items()}
    result = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip() or ":" not in line:
            continue
        key, _, value = line.rpartition(":")
        key = key.strip().strip("'\"")
        value = value.strip().strip("'\"")
        result[key] = value
    return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = sde_dir

        # Types
        self.types = {}
        self.name_to_ids = {}
        for row in read_csv(sde_dir, "invTypes.csv.bz2"):
            tid = _int(row["typeID"])
            t = {
                "typeID": tid,
                "groupID": _int(row["groupID"]),
                "typeName": row["typeName"],
                "volume": _none(row.get("volume")),
                "published": _int(row.get("published")) == 1,
                "marketGroupID": _int(row.get("marketGroupID")),
            }
            self.types[tid] = t
            if t["published"]:
                self.name_to_ids.setdefault(t["typeName"], []).append(tid)

        self.groups = {}
        for row in read_csv(sde_dir, "invGroups.csv.bz2"):
            self.groups[_int(row["groupID"])] = {
                "categoryID": _int(row["categoryID"]),
                "groupName": row["groupName"],
            }

        self.categories = {}
        for row in read_csv(sde_dir, "invCategories.csv.bz2"):
            self.categories[_int(row["categoryID"])] = row["categoryName"]

        self.market_groups = {}
        for row in read_csv(sde_dir, "invMarketGroups.csv.bz2"):
            self.market_groups[_int(row["marketGroupID"])] = {
                "parent": _int(row.get("parentGroupID")),
                "name": row["marketGroupName"],
            }

        self.meta_groups = {}
        for row in read_csv(sde_dir, "invMetaGroups.csv.bz2"):
            self.meta_groups[_int(row["metaGroupID"])] = row["metaGroupName"]

        self.meta_types = {}
        for row in read_csv(sde_dir, "invMetaTypes.csv.bz2"):
            self.meta_types[_int(row["typeID"])] = _int(row.get("metaGroupID"))

        self.activity_names = {}
        for row in read_csv(sde_dir, "ramActivities.csv.bz2"):
            self.activity_names[_int(row["activityID"])] = row["activityName"]

        # Industry
        self.activity_time = {}
        for row in read_csv(sde_dir, "industryActivity.csv.bz2"):
            key = (_int(row["typeID"]), _int(row["activityID"]))
            self.activity_time[key] = _int(row["time"]) or 0

        # (blueprintID, activityID) -> list of (productID, qty)
        self.products = {}
        # productID -> list of (blueprintID, activityID)
        self.producers = {}
        for row in read_csv(sde_dir, "industryActivityProducts.csv.bz2"):
            bp = _int(row["typeID"])
            act = _int(row["activityID"])
            prod = _int(row["productTypeID"])
            qty = _int(row["quantity"]) or 0
            self.products.setdefault((bp, act), []).append((prod, qty))
            self.producers.setdefault(prod, []).append((bp, act))

        self.materials = {}
        for row in read_csv(sde_dir, "industryActivityMaterials.csv.bz2"):
            key = (_int(row["typeID"]), _int(row["activityID"]))
            self.materials.setdefault(key, []).append(
                (_int(row["materialTypeID"]), _int(row["quantity"]) or 0)
            )

        vol_path = os.path.join(sde_dir, "ship_volumes.yaml")
        self.ship_volumes = read_flat_yaml(vol_path) if os.path.exists(vol_path) else {}

    # ---------------------------------------------------------------- lookups
    def is_published(self, type_id):
        t = self.types.get(type_id)
        return bool(t and t["published"])

    def build_recipes_for(self, product_id):
        """Return sorted list of (blueprintID, activityID) that build product."""
        out = []
        for bp, act in self.producers.get(product_id, []):
            if act in BUILD_ACTIVITIES and self.is_published(bp):
                out.append((bp, act))
        return sorted(set(out), key=lambda x: (BUILD_ACTIVITIES.index(x[1]), x[0]))

    def is_buildable(self, type_id):
        return bool(self.build_recipes_for(type_id))

    def blueprint_recipe(self, bp_id):
        """Return (activityID, productID, qty) for a blueprint, or None."""
        for act in BUILD_ACTIVITIES:
            prods = self.products.get((bp_id, act))
            if prods:
                prods = sorted(prods, key=lambda p: (not self.is_published(p[0]), p[0]))
                prod, qty = prods[0]
                return act, prod, qty
        return None

    def resolve(self, name):
        """Resolve a product or blueprint name to (blueprintID, activityID, productID, qty)."""
        ids = sorted(self.name_to_ids.get(name, []))
        if not ids:
            raise LookupError(f"Unknown item: {name!r}")
        # Prefer interpreting as a blueprint if it is one.
        for tid in ids:
            rec = self.blueprint_recipe(tid)
            if rec is not None:
                act, prod, qty = rec
                return tid, act, prod, qty
        for tid in ids:
            recipes = self.build_recipes_for(tid)
            if recipes:
                bp, act = recipes[0]
                qty = 0
                for prod, q in self.products.get((bp, act), []):
                    if prod == tid:
                        qty = q
                        break
                return bp, act, tid, qty
        raise LookupError(f"No manufacturing or reaction recipe for: {name!r}")

    def category_and_group(self, type_id):
        group = self.groups.get(self.types[type_id]["groupID"], {})
        category = self.categories.get(group.get("categoryID"), "")
        return category, group.get("groupName", "")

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
        meta = self.meta_types.get(type_id)
        name = self.meta_groups.get(meta, "") if meta is not None else ""
        if "Tech III" in name:
            return "Tech III"
        if "Tech II" in name:
            return "Tech II"
        return "Tech I"

    def volume(self, type_id):
        category, group = self.category_and_group(type_id)
        if category == "Ship" and group in self.ship_volumes:
            try:
                return "%.2f" % float(self.ship_volumes[group])
            except (TypeError, ValueError):
                pass
        return format_decimal(self.types[type_id]["volume"])


def format_decimal(value):
    if value is None:
        return "0"
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    if d == 0:
        return "0"
    text = format(d.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def render_table(rows):
    headers = ["Item", "Quantity", "Buildable"]
    widths = [len(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = []
    lines.append("| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)) + " |")
    seps = [":" + "-" * widths[0] + ":",
            ":" + "-" * widths[1] + ":",
            "-" * (widths[2] + 1) + ":"]
    lines.append("|" + "|".join(seps) + "|")
    for r in rows:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return lines


def recipe_report(sde, name):
    bp, act, prod, qty = sde.resolve(name)
    t = sde.types[prod]
    category, group = sde.category_and_group(prod)
    seconds = sde.activity_time.get((bp, act), 0)
    minutes = math.ceil(seconds / 60)

    mats = []
    for mid, mqty in sde.materials.get((bp, act), []):
        mtype = sde.types.get(mid)
        mname = mtype["typeName"] if mtype else str(mid)
        mats.append((mname, mqty, "Yes" if sde.is_buildable(mid) else "No"))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))
    rows = [[n, str(q), b] for n, q, b in mats]

    activity = sde.activity_names.get(act) or ("Reactions" if act == REACTIONS else "Manufacturing")

    lines = [
        f"ITEM: {t['typeName']} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {sde.volume(prod)}",
        "",
        "Recipe:",
        f"Activity: {activity}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    lines.extend(render_table(rows))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command")
    p_recipe = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p_recipe.add_argument("name", help="Exact product or blueprint typeName")
    p_recipe.add_argument("--sde", required=True, help="Path to the SDE directory")

    args = parser.parse_args(argv)
    if args.command != "recipe":
        parser.print_help()
        return 2

    try:
        sde = SDE(args.sde)
        print(recipe_report(sde, args.name))
    except (LookupError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
