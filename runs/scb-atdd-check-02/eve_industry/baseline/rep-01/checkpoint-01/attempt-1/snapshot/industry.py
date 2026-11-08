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
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}


def _none(v):
    if v is None:
        return None
    v = v.strip()
    return None if v in ("", "None") else v


def _int(v):
    v = _none(v)
    if v is None:
        return None
    try:
        return int(v)
    except ValueError:
        return int(float(v))


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if os.path.exists(path):
        f = bz2.open(path, "rt", encoding="utf-8", newline="")
    else:
        plain = path[:-4] if path.endswith(".bz2") else path
        f = open(plain, "r", encoding="utf-8", newline="")
    with f:
        yield from csv.DictReader(f)


def load_yaml_simple(path):
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        data = {}
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].rstrip()
                if not line or ":" not in line:
                    continue
                k, v = line.rsplit(":", 1)
                k = k.strip().strip("'\"")
                v = v.strip()
                try:
                    data[k] = float(v)
                except ValueError:
                    data[k] = v
        return data


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = _int(r["typeID"])
            published = _int(r.get("published")) == 1
            self.types[tid] = {
                "id": tid,
                "name": r["typeName"],
                "groupID": _int(r["groupID"]),
                "volume": _none(r.get("volume")),
                "marketGroupID": _int(r.get("marketGroupID")),
                "published": published,
            }
            if published:
                self.name_to_id.setdefault(r["typeName"], tid)

        self.groups = {}
        for r in read_csv(path, "invGroups.csv.bz2"):
            self.groups[_int(r["groupID"])] = (r["groupName"], _int(r["categoryID"]))
        self.categories = {}
        for r in read_csv(path, "invCategories.csv.bz2"):
            self.categories[_int(r["categoryID"])] = r["categoryName"]
        self.market_groups = {}
        for r in read_csv(path, "invMarketGroups.csv.bz2"):
            self.market_groups[_int(r["marketGroupID"])] = (
                r["marketGroupName"],
                _int(r.get("parentGroupID")),
            )
        self.meta_groups = {}
        for r in read_csv(path, "invMetaGroups.csv.bz2"):
            self.meta_groups[_int(r["metaGroupID"])] = r["metaGroupName"]
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta_types[_int(r["typeID"])] = _int(r.get("metaGroupID"))

        # blueprint -> {activity: (product, qty)}; product -> [(blueprint, activity)]
        self.bp_products = {}
        self.product_bps = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = _int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp = _int(r["typeID"])
            prod = _int(r["productTypeID"])
            qty = _int(r["quantity"])
            self.bp_products.setdefault(bp, {})[act] = (prod, qty)
            self.product_bps.setdefault(prod, []).append((bp, act))
        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            act = _int(r["activityID"])
            if act in BUILD_ACTIVITIES:
                self.times[(_int(r["typeID"]), act)] = _int(r["time"]) or 0
        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = _int(r["activityID"])
            if act in BUILD_ACTIVITIES:
                self.materials.setdefault((_int(r["typeID"]), act), []).append(
                    (_int(r["materialTypeID"]), _int(r["quantity"]))
                )

        vol_path = os.path.join(path, "ship_volumes.yaml")
        self.ship_volumes = load_yaml_simple(vol_path) if os.path.exists(vol_path) else {}

    # --- helpers -----------------------------------------------------------
    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def blueprints_for(self, product_id):
        """Published blueprints that produce the product, ordered by preference."""
        cands = self.product_bps.get(product_id, [])
        pub = [c for c in cands if self.is_published(c[0])]
        cands = pub or cands
        return sorted(cands, key=lambda c: (c[1] != MANUFACTURING, c[0]))

    def is_buildable(self, tid):
        return bool(self.blueprints_for(tid))

    def category_group(self, tid):
        gname, cid = self.groups.get(self.types[tid]["groupID"], ("Unknown", None))
        return self.categories.get(cid, "Unknown"), gname

    def market_path(self, tid):
        mg = self.types[tid]["marketGroupID"]
        parts = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            name, parent = self.market_groups[mg]
            parts.append(name)
            mg = parent
        return " > ".join(reversed(parts)) if parts else "None"

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg, "") if mg is not None else ""
        if "Tech III" in name:
            return "Tech III"
        if "Tech II" in name:
            return "Tech II"
        return "Tech I"

    def volume(self, tid):
        cat, group = self.category_group(tid)
        if cat == "Ship" and group in self.ship_volumes:
            return Decimal(str(self.ship_volumes[group]))
        v = self.types[tid]["volume"]
        try:
            return Decimal(v) if v is not None else Decimal(0)
        except InvalidOperation:
            return Decimal(0)


def format_volume(v):
    """Format with trailing zeros stripped, but at least two decimal places."""
    s = format(v.normalize(), "f")
    if "." in s:
        whole, frac = s.split(".")
    else:
        whole, frac = s, ""
    frac = frac.rstrip("0")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{whole}.{frac}"


def resolve(sde, name):
    tid = sde.name_to_id.get(name)
    if tid is None:
        return None
    # Is it a blueprint?
    if tid in sde.bp_products:
        acts = sde.bp_products[tid]
        act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
        product, _ = acts[act]
        return tid, act, product
    bps = sde.blueprints_for(tid)
    if not bps:
        return None
    bp, act = bps[0]
    return bp, act, tid


def cmd_recipe(args):
    sde = SDE(args.sde)
    res = resolve(sde, args.name)
    if res is None:
        print(f"Error: no buildable product or blueprint named '{args.name}'", file=sys.stderr)
        return 1
    bp, act, product = res
    _, out_qty = sde.bp_products[bp][act]
    cat, group = sde.category_group(product)
    run_time = math.ceil(sde.times.get((bp, act), 0) / 60)

    lines = [
        f"ITEM: {sde.types[product]['name']} ({product})",
        f"Group: {cat} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {format_volume(sde.volume(product))}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {out_qty}",
        f"Run Time: {run_time}",
        "| Item | Quantity | Buildable |",
        "|:-:|:---:|---:|",
    ]
    mats = []
    for mid, qty in sde.materials.get((bp, act), []):
        t = sde.types.get(mid)
        mname = t["name"] if t else str(mid)
        mats.append((mname, qty, "Yes" if sde.is_buildable(mid) else "No"))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))
    for mname, qty, b in mats:
        lines.append(f"| {mname} | {qty} | {b} |")
    print("\n".join(lines))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="industry.py")
    sub = p.add_subparsers(dest="command")
    r = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    r.add_argument("name", nargs="+")
    r.add_argument("--sde", required=True)
    args = p.parse_args(argv)
    if args.command == "recipe":
        args.name = " ".join(args.name)
        return cmd_recipe(args)
    p.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
