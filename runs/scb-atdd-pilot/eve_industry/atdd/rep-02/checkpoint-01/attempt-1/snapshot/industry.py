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
SHIP_CATEGORY = "Ship"


def read_csv(sde, name):
    path = os.path.join(sde, name)
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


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
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(text) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        data = {}
        for line in text.splitlines():
            line = line.split("#", 1)[0].rstrip()
            if not line or ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            key = key.strip().strip("'\"")
            data[key] = float(val.strip())
        return data


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            if to_int(row["published"]) != 1:
                continue
            tid = int(row["typeID"])
            self.types[tid] = row
            self.name_to_id.setdefault(row["typeName"], tid)
        self.groups = {int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {
            int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")
        }
        self.market_groups = {
            int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_groups = {
            int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(path, "invMetaGroups.csv.bz2")
        }
        self.meta_types = {
            int(r["typeID"]): to_int(r["metaGroupID"])
            for r in read_csv(path, "invMetaTypes.csv.bz2")
        }
        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(int(r["typeID"]), int(r["activityID"]))] = to_int(r["time"]) or 0
        # blueprint -> (activity, product, qty); product -> [(bp, activity)]
        self.bp_products = {}
        self.product_bps = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod = int(r["typeID"]), int(r["productTypeID"])
            if bp not in self.types or prod not in self.types:
                continue
            qty = to_int(r["quantity"]) or 0
            self.bp_products.setdefault(bp, []).append((act, prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))
        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), to_int(r["quantity"]) or 0)
            )
        self.ship_volumes = load_ship_volumes(path)

    # --- lookups -------------------------------------------------------
    def resolve(self, name):
        """Return (blueprint_id, activity, product_id, qty) for a name."""
        tid = self.name_to_id.get(name)
        if tid is None:
            raise LookupError(f"Unknown item: {name!r}")
        if tid in self.bp_products:
            act, prod, qty = sorted(self.bp_products[tid])[0]
            return tid, act, prod, qty
        if tid in self.product_bps:
            bp, act = sorted(self.product_bps[tid], key=lambda x: (x[1], x[0]))[0]
            for a, p, q in self.bp_products[bp]:
                if a == act and p == tid:
                    return bp, act, tid, q
        raise LookupError(f"No manufacturing or reaction recipe for {name!r}")

    def group_line(self, tid):
        group = self.groups[int(self.types[tid]["groupID"])]
        cat = self.categories[int(group["categoryID"])]
        return cat["categoryName"], group["groupName"]

    def market_path(self, tid):
        mg = to_int(self.types[tid]["marketGroupID"])
        names = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            names.append(row["marketGroupName"])
            mg = to_int(row["parentGroupID"])
        if not names:
            return "None"
        return " > ".join(reversed(names))

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg) if mg is not None else None
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, tid):
        cat, group = self.group_line(tid)
        if cat == SHIP_CATEGORY and group in self.ship_volumes:
            return Decimal(str(self.ship_volumes[group]))
        try:
            return Decimal(self.types[tid]["volume"])
        except (InvalidOperation, TypeError):
            return Decimal(0)

    def buildable(self, tid):
        return tid in self.product_bps


def format_volume(vol):
    """Format with at least two decimals, keeping extra significant ones."""
    text = format(vol.normalize(), "f") if vol != 0 else "0"
    if "." in text:
        whole, frac = text.split(".")
        frac = frac.rstrip("0")
    else:
        whole, frac = text, ""
    frac = frac.ljust(2, "0")
    return f"{whole}.{frac}"


def render_table(rows):
    headers = ("Item", "Quantity", "Buildable")
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h)
              for i, h in enumerate(headers)]
    def line(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"
    sep = "|" + "|".join(
        [":" + "-" * widths[0] + ":", ":" + "-" * widths[1] + ":", "-" * (widths[2] + 1) + ":"]
    ) + "|"
    return [line(headers), sep] + [line(r) for r in rows]


def recipe_report(sde, name):
    bp, act, prod, qty = sde.resolve(name)
    cat, group = sde.group_line(prod)
    seconds = sde.activity_time.get((bp, act), 0)
    mats = []
    for mid, mqty in sde.materials.get((bp, act), []):
        mtype = sde.types.get(mid)
        mname = mtype["typeName"] if mtype else str(mid)
        mats.append((mname, str(mqty), "Yes" if sde.buildable(mid) else "No"))
    mats.sort(key=lambda r: (r[0].lower(), r[0]))
    lines = [
        f"ITEM: {sde.types[prod]['typeName']} ({prod})",
        f"Group: {cat} > {group}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {format_volume(sde.volume(prod))}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {math.ceil(seconds / 60)}",
    ]
    lines.extend(render_table(mats))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    rp = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    rp.add_argument("name", help="Exact typeName of a product or blueprint")
    rp.add_argument("--sde", required=True, help="Path to the SDE directory")
    args = parser.parse_args(argv)

    if args.command == "recipe":
        try:
            sde = SDE(args.sde)
            print(recipe_report(sde, args.name))
        except (LookupError, FileNotFoundError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
