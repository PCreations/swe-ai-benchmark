#!/usr/bin/env python3
"""EVE Online industry helper built on the Static Data Export (SDE)."""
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


def _none(v):
    return None if v in (None, "", "None") else v


def read_csv(sde, name):
    path = os.path.join(sde, name)
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


def load_simple_yaml(path):
    """Load a flat `key: value` mapping (falls back to PyYAML if available)."""
    try:
        import yaml  # type: ignore

        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        pass
    result = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            key, _, value = line.rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            try:
                result[key] = float(value)
            except ValueError:
                result[key] = value
    return result


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            self.types[int(r["typeID"])] = r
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
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            mg = _none(r["metaGroupID"])
            if mg is not None:
                self.meta_types[int(r["typeID"])] = int(mg)

        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        # blueprint -> {activity: (product, qty)}; product -> [(bp, activity)]
        self.bp_products = {}
        self.product_bps = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            self.bp_products.setdefault(bp, {})[act] = (prod, qty)
            self.product_bps.setdefault(prod, []).append((bp, act))

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), int(r["quantity"]))
            )

        vol_path = os.path.join(path, "ship_volumes.yaml")
        self.ship_volumes = load_simple_yaml(vol_path) if os.path.exists(vol_path) else {}

        self.by_name = {}
        for tid, r in self.types.items():
            if self.is_published(tid):
                self.by_name.setdefault(r["typeName"], []).append(tid)

    # ------------------------------------------------------------------
    def is_published(self, tid):
        r = self.types.get(tid)
        return r is not None and str(r.get("published", "0")).strip() in ("1", "True", "true")

    def name(self, tid):
        r = self.types.get(tid)
        return r["typeName"] if r else str(tid)

    def group_and_category(self, tid):
        g = self.groups.get(int(self.types[tid]["groupID"]))
        if g is None:
            return None, None
        c = self.categories.get(int(g["categoryID"]))
        return (c["categoryName"] if c else None), g["groupName"]

    def market_path(self, tid):
        mg = _none(self.types[tid].get("marketGroupID"))
        if mg is None:
            return None
        parts, seen = [], set()
        cur = int(mg)
        while cur is not None and cur in self.market_groups and cur not in seen:
            seen.add(cur)
            row = self.market_groups[cur]
            parts.append(row["marketGroupName"])
            parent = _none(row["parentGroupID"])
            cur = int(parent) if parent is not None else None
        return " > ".join(reversed(parts)) if parts else None

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg) if mg is not None else None
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, tid):
        cat, grp = self.group_and_category(tid)
        if cat == SHIP_CATEGORY and grp in self.ship_volumes:
            return Decimal(str(self.ship_volumes[grp])), True
        try:
            return Decimal(self.types[tid]["volume"]), False
        except (InvalidOperation, TypeError):
            return Decimal(0), False

    def is_buildable(self, tid):
        return any(self.is_published(bp) for bp, _ in self.product_bps.get(tid, ()))

    # ------------------------------------------------------------------
    def _bp_sort_key(self, entry):
        bp, act = entry
        return (0 if self.is_published(bp) else 1, BUILD_ACTIVITIES.index(act), bp)

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity) or None."""
        candidates = sorted(self.by_name.get(name, []))
        # Name is a blueprint/formula
        for tid in candidates:
            acts = self.bp_products.get(tid)
            if acts:
                for act in BUILD_ACTIVITIES:
                    if act in acts:
                        return acts[act][0], tid, act
        # Name is a product
        for tid in candidates:
            bps = self.product_bps.get(tid)
            if bps:
                bp, act = sorted(bps, key=self._bp_sort_key)[0]
                return tid, bp, act
        return None


def format_volume(vol, is_ship):
    if is_ship:
        return f"{vol:.2f}"
    s = format(vol.normalize(), "f")
    if "." not in s:
        s += ".0"
    return s


def render_table(rows):
    header = ("Item", "Quantity", "Buildable")
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i])
              for i in range(3)]
    lines = ["| " + " | ".join(h.ljust(w) for h, w in zip(header, widths)) + " |"]
    lines.append("|" + "|".join(":" + "-" * w + ":" for w in widths) + "|")
    for r in rows:
        lines.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    return lines


def recipe_block(sde, name):
    resolved = sde.resolve(name)
    if resolved is None:
        return None
    product, bp, act = resolved
    _, qty = sde.bp_products[bp][act]
    cat, grp = sde.group_and_category(product)
    market = sde.market_path(product)
    vol, is_ship = sde.volume(product)
    seconds = sde.activity_time.get((bp, act), 0)
    minutes = math.ceil(seconds / 60)

    mats = sde.materials.get((bp, act), [])
    rows = sorted(
        (
            (sde.name(m), str(q), "Yes" if sde.is_buildable(m) else "No")
            for m, q in mats
        ),
        key=lambda r: (r[0].lower(), r[0]),
    )

    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {cat} > {grp}",
        f"Market Group: {market if market is not None else 'None'}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {format_volume(vol, is_ship)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    lines.extend(render_table(rows))
    return "\n".join(lines)


def cmd_recipe(args):
    if not os.path.isdir(args.sde):
        print(f"error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    block = recipe_block(sde, args.name)
    if block is None:
        print(f"error: no buildable item or blueprint named {args.name!r}", file=sys.stderr)
        return 1
    print(block)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact typeName of a product or blueprint")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.set_defaults(func=cmd_recipe)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
