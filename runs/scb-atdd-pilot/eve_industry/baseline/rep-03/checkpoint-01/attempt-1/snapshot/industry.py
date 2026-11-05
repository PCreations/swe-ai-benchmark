#!/usr/bin/env python3
"""EVE Online industry helper: recipe reports from the Static Data Export."""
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

csv.field_size_limit(sys.maxsize)


def read_csv(sde, name):
    path = os.path.join(sde, name)
    if os.path.exists(path):
        fh = bz2.open(path, "rt", encoding="utf-8", newline="")
    else:
        plain = path[:-4] if path.endswith(".bz2") else path
        if not os.path.exists(plain):
            raise FileNotFoundError(path)
        fh = open(plain, "r", encoding="utf-8", newline="")
    with fh:
        for row in csv.DictReader(fh):
            yield row


def to_int(v):
    if v is None or v == "" or v == "None":
        return None
    try:
        return int(v)
    except ValueError:
        return int(float(v))


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # optional

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): Decimal(str(v)) for k, v in data.items()}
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


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_ids = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            tid = int(r["typeID"])
            t = {
                "typeID": tid,
                "groupID": to_int(r["groupID"]),
                "name": r["typeName"],
                "volume": r["volume"],
                "published": r["published"].strip() in ("1", "True", "true"),
                "marketGroupID": to_int(r["marketGroupID"]),
            }
            self.types[tid] = t
            self.name_to_ids.setdefault(t["name"], []).append(tid)

        self.groups = {}
        for r in read_csv(path, "invGroups.csv.bz2"):
            self.groups[int(r["groupID"])] = (int(r["categoryID"]), r["groupName"])
        self.categories = {}
        for r in read_csv(path, "invCategories.csv.bz2"):
            self.categories[int(r["categoryID"])] = r["categoryName"]
        self.market_groups = {}
        for r in read_csv(path, "invMarketGroups.csv.bz2"):
            self.market_groups[int(r["marketGroupID"])] = (
                to_int(r["parentGroupID"]),
                r["marketGroupName"],
            )
        self.meta_groups = {}
        for r in read_csv(path, "invMetaGroups.csv.bz2"):
            self.meta_groups[int(r["metaGroupID"])] = r["metaGroupName"]
        self.meta_types = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta_types[int(r["typeID"])] = to_int(r["metaGroupID"])

        # blueprint -> {activity: [(product, qty)]}
        self.products = {}
        # product -> [(blueprint, activity)]
        self.producers = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            self.products.setdefault(bp, {}).setdefault(act, []).append((prod, qty))
            self.producers.setdefault(prod, []).append((bp, act))

        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            act = int(r["activityID"])
            if act in BUILD_ACTIVITIES:
                self.times[(int(r["typeID"]), act)] = int(r["time"])

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act in BUILD_ACTIVITIES:
                self.materials.setdefault((int(r["typeID"]), act), []).append(
                    (int(r["materialTypeID"]), int(r["quantity"]))
                )

        self.ship_volumes = load_ship_volumes(path)

    # ---- helpers -------------------------------------------------------
    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def find_type(self, name):
        ids = self.name_to_ids.get(name, [])
        pub = [i for i in ids if self.is_published(i)]
        return sorted(pub)[0] if pub else None

    def producers_of(self, product):
        """Published blueprints producing `product`, sorted deterministically."""
        cands = [
            (bp, act)
            for bp, act in self.producers.get(product, [])
            if self.is_published(bp)
        ]
        cands.sort(key=lambda x: (x[1] != MANUFACTURING, x[0]))
        return cands

    def is_buildable(self, tid):
        return bool(self.producers_of(tid))

    def resolve(self, name):
        """Return (blueprintID, activityID, productID, quantity) or raise."""
        tid = self.find_type(name)
        if tid is None:
            raise LookupError("Unknown or unpublished item: %r" % name)
        if tid in self.products:
            acts = self.products[tid]
            act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
            prods = sorted(acts[act], key=lambda x: (not self.is_published(x[0]), x[0]))
            prod, qty = prods[0]
            return tid, act, prod, qty
        cands = self.producers_of(tid)
        if not cands:
            raise LookupError("No recipe found for %r" % name)
        bp, act = cands[0]
        qty = next(q for p, q in self.products[bp][act] if p == tid)
        return bp, act, tid, qty

    def category_group(self, tid):
        gid = self.types[tid]["groupID"]
        cat_id, gname = self.groups.get(gid, (None, "Unknown"))
        return self.categories.get(cat_id, "Unknown"), gname

    def market_path(self, tid):
        mg = self.types[tid]["marketGroupID"]
        if mg is None or mg not in self.market_groups:
            return "None"
        parts, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            parent, name = self.market_groups[mg]
            parts.append(name)
            mg = parent
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mg = self.meta_types.get(tid)
        name = self.meta_groups.get(mg, "") if mg is not None else ""
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        if name == "Structure Tech II":
            return "Tech II"
        return "Tech I"

    def volume_str(self, tid):
        cat, gname = self.category_group(tid)
        if cat == "Ship" and gname in self.ship_volumes:
            return "%.2f" % self.ship_volumes[gname]
        try:
            v = Decimal(self.types[tid]["volume"])
        except (InvalidOperation, TypeError):
            v = Decimal(0)
        s = format(v.normalize(), "f")
        if "." not in s:
            s += ".00"
        else:
            whole, frac = s.split(".")
            if len(frac) < 2:
                s = whole + "." + frac.ljust(2, "0")
        return s


def cmd_recipe(args):
    sde = SDE(args.sde)
    try:
        bp, act, prod, qty = sde.resolve(args.name)
    except LookupError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    item = sde.types[prod]
    cat, gname = sde.category_group(prod)
    seconds = sde.times.get((bp, act), 0)
    minutes = math.ceil(seconds / 60)
    rows = []
    for mid, mqty in sde.materials.get((bp, act), []):
        mname = sde.types[mid]["name"] if mid in sde.types else str(mid)
        rows.append((mname, mqty, "Yes" if sde.is_buildable(mid) else "No"))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    out = [
        "ITEM: %s (%d)" % (item["name"], prod),
        "Group: %s > %s" % (cat, gname),
        "Market Group: %s" % sde.market_path(prod),
        "Tech Level: %s" % sde.tech_level(prod),
        "Volume: %s" % sde.volume_str(prod),
        "",
        "Recipe:",
        "Activity: %s" % ACTIVITY_NAMES[act],
        "Output Quantity: %d" % qty,
        "Run Time: %d" % minutes,
        "| Item | Quantity | Buildable |",
        "|:-:|:---:|---:|",
    ]
    for name, q, b in rows:
        out.append("| %s | %d | %s |" % (name, q, b))
    print("\n".join(out))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    args = parser.parse_args(argv)
    if args.command != "recipe":
        parser.print_help()
        return 2
    args.name = " ".join(args.name)
    return cmd_recipe(args)


if __name__ == "__main__":
    sys.exit(main())
