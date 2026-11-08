#!/usr/bin/env python3
"""EVE Online industry recipe planner using the Static Data Export (SDE)."""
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
TECH_LEVELS = {1: "Tech I", 2: "Tech II", 14: "Tech III"}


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
    if v is None:
        return default
    v = v.strip()
    if v == "" or v == "None":
        return default
    try:
        return int(v)
    except ValueError:
        try:
            return int(float(v))
        except ValueError:
            return default


def to_decimal(v):
    if v is None:
        return Decimal(0)
    v = v.strip()
    if v in ("", "None"):
        return Decimal(0)
    try:
        return Decimal(v)
    except InvalidOperation:
        return Decimal(0)


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        for k, v in data.items():
            result[str(k)] = Decimal(str(v))
        return result
    except ImportError:
        pass
    with open(path, "r", encoding="utf-8") as fh:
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


def format_volume(vol):
    """At least two decimals; keep more if significant."""
    d = Decimal(vol)
    s = format(d.normalize(), "f") if d != 0 else "0"
    if "." in s:
        intpart, frac = s.split(".")
        frac = frac.rstrip("0")
    else:
        intpart, frac = s, ""
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{intpart}.{frac}"


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_ids = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(r.get("typeID"))
            if tid is None:
                continue
            t = {
                "typeID": tid,
                "groupID": to_int(r.get("groupID")),
                "typeName": r.get("typeName", ""),
                "volume": to_decimal(r.get("volume")),
                "published": to_int(r.get("published"), 0),
                "marketGroupID": to_int(r.get("marketGroupID")),
            }
            self.types[tid] = t
            self.name_to_ids.setdefault(t["typeName"], []).append(tid)

        self.groups = {}
        for r in read_csv(path, "invGroups.csv.bz2"):
            gid = to_int(r.get("groupID"))
            self.groups[gid] = {
                "categoryID": to_int(r.get("categoryID")),
                "groupName": r.get("groupName", ""),
            }
        self.categories = {}
        for r in read_csv(path, "invCategories.csv.bz2"):
            self.categories[to_int(r.get("categoryID"))] = r.get("categoryName", "")
        self.market_groups = {}
        for r in read_csv(path, "invMarketGroups.csv.bz2"):
            self.market_groups[to_int(r.get("marketGroupID"))] = (
                to_int(r.get("parentGroupID")),
                r.get("marketGroupName", ""),
            )
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta_types[to_int(r.get("typeID"))] = to_int(r.get("metaGroupID"))
        self.meta_groups = {}
        for r in read_csv(path, "invMetaGroups.csv.bz2"):
            self.meta_groups[to_int(r.get("metaGroupID"))] = r.get("metaGroupName", "")

        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            key = (to_int(r.get("typeID")), to_int(r.get("activityID")))
            self.activity_time[key] = to_int(r.get("time"), 0)

        # (blueprintID, activityID) -> list of (productID, qty)
        self.products = {}
        # productID -> list of (blueprintID, activityID)
        self.producers = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            bp = to_int(r.get("typeID"))
            act = to_int(r.get("activityID"))
            pid = to_int(r.get("productTypeID"))
            qty = to_int(r.get("quantity"), 0)
            self.products.setdefault((bp, act), []).append((pid, qty))
            if act in (MANUFACTURING, REACTIONS):
                self.producers.setdefault(pid, []).append((bp, act))

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            key = (to_int(r.get("typeID")), to_int(r.get("activityID")))
            self.materials.setdefault(key, []).append(
                (to_int(r.get("materialTypeID")), to_int(r.get("quantity"), 0))
            )

        self.ship_volumes = load_ship_volumes(path)

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"] == 1)

    def find_type(self, name):
        ids = self.name_to_ids.get(name, [])
        published = [i for i in ids if self.is_published(i)]
        return sorted(published)

    def valid_producers(self, pid):
        out = []
        for bp, act in self.producers.get(pid, []):
            if not self.is_published(bp):
                continue
            out.append((bp, act))
        out.sort(key=lambda x: (x[1] != MANUFACTURING, x[0]))
        return out

    def is_buildable(self, tid):
        return bool(self.valid_producers(tid))

    def blueprint_recipe(self, bp):
        for act in (MANUFACTURING, REACTIONS):
            prods = self.products.get((bp, act))
            if prods:
                prods = sorted(prods, key=lambda p: (not self.is_published(p[0]), p[0]))
                return act, prods[0]
        return None

    def resolve(self, name):
        """Return (productID, blueprintID, activityID, quantity) or None."""
        candidates = self.find_type(name)
        # Prefer interpreting as blueprint if it has a recipe.
        for tid in candidates:
            rec = self.blueprint_recipe(tid)
            if rec:
                act, (pid, qty) = rec
                return pid, tid, act, qty
        for tid in candidates:
            prods = self.valid_producers(tid)
            if prods:
                bp, act = prods[0]
                qty = 0
                for p, q in self.products.get((bp, act), []):
                    if p == tid:
                        qty = q
                        break
                return tid, bp, act, qty
        return None

    def market_path(self, mgid):
        parts = []
        seen = set()
        while mgid is not None and mgid in self.market_groups and mgid not in seen:
            seen.add(mgid)
            parent, name = self.market_groups[mgid]
            parts.append(name)
            mgid = parent
        if not parts:
            return "None"
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        if mg in TECH_LEVELS:
            return TECH_LEVELS[mg]
        name = self.meta_groups.get(mg)
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, tid):
        t = self.types[tid]
        group = self.groups.get(t["groupID"], {})
        cat = self.categories.get(group.get("categoryID"), "")
        if cat == "Ship":
            gname = group.get("groupName", "")
            if gname in self.ship_volumes:
                return self.ship_volumes[gname]
        return t["volume"]


def cmd_recipe(args):
    sde = SDE(args.sde)
    name = " ".join(args.name) if isinstance(args.name, list) else args.name
    res = sde.resolve(name)
    if res is None:
        print(f"Error: no recipe found for '{name}'", file=sys.stderr)
        return 1
    pid, bp, act, qty = res
    t = sde.types.get(pid)
    if t is None:
        print(f"Error: unknown product type {pid}", file=sys.stderr)
        return 1
    group = sde.groups.get(t["groupID"], {})
    cat_name = sde.categories.get(group.get("categoryID"), "")
    run_seconds = sde.activity_time.get((bp, act), 0)
    run_minutes = math.ceil(run_seconds / 60)

    mats = []
    for mid, mq in sde.materials.get((bp, act), []):
        mt = sde.types.get(mid)
        mname = mt["typeName"] if mt else str(mid)
        mats.append((mname, mq, "Yes" if sde.is_buildable(mid) else "No"))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))

    lines = [
        f"ITEM: {t['typeName']} ({pid})",
        f"Group: {cat_name} > {group.get('groupName', '')}",
        f"Market Group: {sde.market_path(t['marketGroupID'])}",
        f"Tech Level: {sde.tech_level(pid)}",
        f"Volume: {format_volume(sde.volume(pid))}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {run_minutes}",
        "| Item | Quantity | Buildable |",
        "|:-:|:---:|---:|",
    ]
    for mname, mq, b in mats:
        lines.append(f"| {mname} | {mq} | {b} |")
    print("\n".join(lines))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    args = parser.parse_args(argv)
    if args.command == "recipe":
        return cmd_recipe(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
