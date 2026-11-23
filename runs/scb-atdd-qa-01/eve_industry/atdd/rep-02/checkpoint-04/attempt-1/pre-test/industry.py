#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export."""
import argparse
import bz2
import csv
import io
import math
import os
import sys
from decimal import Decimal, InvalidOperation

MANUFACTURING = 1
REACTIONS = 11
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (REVERSE_ENGINEERING, INVENTION)
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {"Tech I", "Tech II", "Tech III"}


def read_csv(sde, name):
    path = os.path.join(sde, name)
    with bz2.open(path, "rb") as fh:
        text = fh.read().decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def optional_csv(sde, name):
    if not os.path.exists(os.path.join(sde, name)):
        return []
    return read_csv(sde, name)


def read_simple_yaml(path):
    """Parse a flat `key: value` YAML mapping (the ship volume file)."""
    result = {}
    if not os.path.exists(path):
        return result
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip() or ":" not in line:
                continue
            key, _, value = line.rpartition(":")
            key = key.strip().strip("'\"")
            value = value.strip().strip("'\"")
            try:
                result[key] = float(value)
            except ValueError:
                continue
    return result


def to_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            tid = to_int(row["typeID"])
            if tid is None:
                continue
            row["published"] = row.get("published", "0").strip() == "1"
            self.types[tid] = row
            if row["published"]:
                self.name_to_id.setdefault(row["typeName"], tid)
        self.groups = {to_int(r["groupID"]): r
                       for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {to_int(r["categoryID"]): r
                           for r in read_csv(path, "invCategories.csv.bz2")}
        self.market_groups = {to_int(r["marketGroupID"]): r
                              for r in read_csv(path, "invMarketGroups.csv.bz2")}
        meta_group_names = {to_int(r["metaGroupID"]): r["metaGroupName"]
                            for r in read_csv(path, "invMetaGroups.csv.bz2")}
        self.meta = {}
        for r in read_csv(path, "invMetaTypes.csv.bz2"):
            self.meta[to_int(r["typeID"])] = meta_group_names.get(
                to_int(r["metaGroupID"]))

        self.activity_time = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.activity_time[(to_int(r["typeID"]), to_int(r["activityID"]))] = \
                to_int(r["time"], 0)

        # blueprint -> list of (activity, product, qty); product -> blueprints
        self.bp_products = {}
        self.product_bps = {}
        # invented blueprint -> list of (source blueprint/relic, activity, runs)
        self.invention_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = to_int(r["activityID"])
            if act in INVENTION_ACTIVITIES:
                src = to_int(r["typeID"])
                out = to_int(r["productTypeID"])
                if self.is_published(src) and self.is_published(out):
                    self.invention_sources.setdefault(out, []).append(
                        (src, act, to_int(r["quantity"], 1)))
                continue
            if act not in BUILD_ACTIVITIES:
                continue
            bp = to_int(r["typeID"])
            prod = to_int(r["productTypeID"])
            qty = to_int(r["quantity"], 1)
            if not (self.is_published(bp) and self.is_published(prod)):
                continue
            self.bp_products.setdefault(bp, []).append((act, prod, qty))
            self.product_bps.setdefault(prod, []).append((act, bp, qty))

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            key = (to_int(r["typeID"]), to_int(r["activityID"]))
            self.materials.setdefault(key, []).append(
                (to_int(r["materialTypeID"]), to_int(r["quantity"], 0)))

        self.probabilities = {}
        for r in optional_csv(path, "industryActivityProbabilities.csv.bz2"):
            key = (to_int(r["typeID"]), to_int(r["activityID"]),
                   to_int(r["productTypeID"]))
            try:
                self.probabilities[key] = float(r["probability"])
            except (TypeError, ValueError):
                continue

        self.skills = {}
        for r in optional_csv(path, "industryActivitySkills.csv.bz2"):
            key = (to_int(r["typeID"]), to_int(r["activityID"]))
            self.skills.setdefault(key, []).append(to_int(r["skillID"]))

        self.ship_volumes = read_simple_yaml(os.path.join(path, "ship_volumes.yaml"))

    def is_published(self, tid):
        t = self.types.get(tid)
        return bool(t and t["published"])

    def is_buildable(self, tid):
        return tid in self.product_bps

    def group_of(self, tid):
        return self.groups.get(to_int(self.types[tid]["groupID"]), {})

    def category_of(self, tid):
        return self.categories.get(to_int(self.group_of(tid).get("categoryID")), {})

    def market_path(self, tid):
        mg = to_int(self.types[tid].get("marketGroupID"))
        names = []
        seen = set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            names.append(row["marketGroupName"])
            mg = to_int(row.get("parentGroupID"))
        if not names:
            return "None"
        return " > ".join(reversed(names))

    def tech_level(self, tid):
        name = self.meta.get(tid)
        return name if name in TECH_LEVELS else "Tech I"

    def volume_str(self, tid):
        if self.category_of(tid).get("categoryName") == "Ship":
            gname = self.group_of(tid).get("groupName")
            if gname in self.ship_volumes:
                return f"{self.ship_volumes[gname]:.2f}"
        raw = self.types[tid].get("volume", "0")
        try:
            d = Decimal(raw)
        except InvalidOperation:
            return raw
        text = format(d, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity, qty) or None."""
        tid = self.name_to_id.get(name)
        if tid is None:
            return None
        if tid in self.bp_products:
            act, prod, qty = sorted(self.bp_products[tid])[0]
            return prod, tid, act, qty
        if tid in self.product_bps:
            act, bp, qty = sorted(self.product_bps[tid])[0]
            return tid, bp, act, qty
        return None


MAX_ME = 10


def material_amount(per_run, me, runs=1):
    """ceil(max(1, per_run * (1 - ME/100) * runs)) using exact arithmetic."""
    return max(1, -(-(per_run * (100 - me) * runs) // 100))


def format_recipe(sde, product, bp, activity, qty, me=0, te=0,
                  show_waste=False):
    group = sde.group_of(product)
    cat = sde.category_of(product)
    seconds = sde.activity_time.get((bp, activity), 0)
    if activity != MANUFACTURING:
        me = 0  # ME applies to manufacturing only; TE applies to all jobs
    # seconds * (1 - TE/100), then rounded up to whole minutes
    minutes = -(-(seconds * (100 - te)) // 6000)
    rows = []
    for mat, mqty in sde.materials.get((bp, activity), []):
        mname = sde.types.get(mat, {}).get("typeName", str(mat))
        amount = material_amount(mqty, me)
        if activity == MANUFACTURING:
            waste = amount - material_amount(mqty, MAX_ME)
        else:
            waste = 0
        rows.append((mname, amount, waste,
                     "Yes" if sde.is_buildable(mat) else "No"))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))
    lines = [
        f"ITEM: {sde.types[product]['typeName']} ({product})",
        f"Group: {cat.get('categoryName', '')} > {group.get('groupName', '')}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {sde.volume_str(product)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[activity]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    if show_waste:
        lines += ["| Item | Quantity | Waste | Buildable |",
                  "|:-:|:---:|:---:|---:|"]
        for mname, amount, waste, buildable in rows:
            lines.append(f"| {mname} | {amount} | {waste} | {buildable} |")
    else:
        lines += ["| Item | Quantity | Buildable |", "|:-:|:---:|---:|"]
        for mname, amount, _waste, buildable in rows:
            lines.append(f"| {mname} | {amount} | {buildable} |")
    return "\n".join(lines)


def cmd_recipe(args):
    if not os.path.isdir(args.sde):
        print(f"Error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"Error: no buildable item or blueprint named '{args.name}'",
              file=sys.stderr)
        return 1
    print(format_recipe(sde, *resolved, me=args.material_efficiency,
                        te=args.time_efficiency, show_waste=args.display_waste))
    return 0


# name -> (probability multiplier %, runs, ME, TE); listed in output order
DECRYPTORS = [
    ("None", 0, 0, 0, 0),
    ("Accelerant Decryptor", 20, 1, 2, 10),
    ("Attainment Decryptor", 80, 4, -1, 4),
    ("Augmentation Decryptor", -40, 9, -2, 2),
    ("Optimized Attainment Decryptor", 90, 2, 1, -2),
    ("Optimized Augmentation Decryptor", -10, 7, 2, 0),
    ("Parity Decryptor", 50, 3, 1, -2),
    ("Process Decryptor", 10, 0, 3, 6),
    ("Symmetry Decryptor", 0, 2, 1, 8),
]
# relic quality prefix -> (sort rank, base chance, base runs)
RELIC_QUALITIES = {
    "Intact": (0, 0.26, 20),
    "Malfunctioning": (1, 0.21, 10),
    "Wrecked": (2, 0.14, 3),
}
BASE_ME = 2
BASE_TE = 4


def name_key(name):
    return (name.lower(), name)


def type_name(sde, tid):
    return sde.types.get(tid, {}).get("typeName", str(tid))


def relic_quality(name):
    first = name.split(" ", 1)[0]
    return first if first in RELIC_QUALITIES else None


def format_probability(p):
    p = min(1.0, max(0.0, p))
    # Plain float formatting, matching the reference examples exactly.
    return f"{p * 100:.2f}"


def chance(base, skill_ids, sde, level, multiplier):
    # Each science skill contributes level/30 and the encryption skill
    # level/40; terms are accumulated one by one (this order reproduces the
    # reference two-decimal values exactly).
    factor = 1.0
    encryption = 0
    for sid in skill_ids:
        if "Encryption Methods" in type_name(sde, sid):
            encryption += 1
        else:
            factor += level / 30
    for _ in range(encryption):
        factor += level / 40
    return base * factor * (1 + multiplier / 100)


def format_invention(sde, product, bp, level):
    sources = sorted(sde.invention_sources[bp], key=lambda s: (s[1] != INVENTION, s[0]))
    tech = sde.tech_level(product)
    is_t3 = tech == "Tech III" or (tech != "Tech II" and all(
        s[1] == REVERSE_ENGINEERING for s in sources))
    tech = "Tech III" if is_t3 else "Tech II"
    if is_t3:
        relics = [s for s in sources if relic_quality(type_name(sde, s[0]))] or sources
        relics.sort(key=lambda s: (
            RELIC_QUALITIES.get(relic_quality(type_name(sde, s[0])), (9,))[0],
            name_key(type_name(sde, s[0])), s[0]))
        ref = relics[0]
    else:
        ref = sources[0]
    src, act, _ = ref

    mats = sde.materials.get((src, act), [])
    datacores = sorted({type_name(sde, m) for m, _ in mats}, key=name_key)
    per_run = mats[0][1] if mats else 0
    skill_ids = sde.skills.get((src, act), [])
    skills = sorted({type_name(sde, s) for s in skill_ids}, key=name_key)
    minutes = math.ceil(sde.activity_time.get((src, act), 0) / 60)

    group = sde.group_of(product)
    cat = sde.category_of(product)
    lines = [
        f"ITEM: {sde.types[product]['typeName']} ({product})",
        f"Group: {cat.get('categoryName', '')} > {group.get('groupName', '')}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {type_name(sde, src)} ({src})")
    lines += [
        f"Datacores: {', '.join(datacores)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skills)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]

    def cells(base, runs):
        out = []
        for name, mult, druns, dme, dte in DECRYPTORS:
            prob = format_probability(chance(base, skill_ids, sde, level, mult))
            out.append((name, prob, str(runs + druns), str(BASE_ME + dme),
                        str(BASE_TE + dte)))
        return out

    if is_t3:
        lines.append("| Invented From                | Decryptor                       "
                     "| Probability | Runs | ME | TE |")
        lines.append("|------------------------------|---------------------------------"
                     "|-------------|------|----|----|")
        for rsrc, ract, rruns in relics:
            rname = type_name(sde, rsrc)
            quality = RELIC_QUALITIES.get(relic_quality(rname))
            if quality:
                base, runs = quality[1], quality[2]
            else:
                base = sde.probabilities.get((rsrc, ract, bp), 0.0)
                runs = rruns
            for row in cells(base, runs):
                lines.append(f"| {rname:<28} | {row[0]:<32}| {row[1]:<11} "
                             f"| {row[2]:<4} | {row[3]:<2} | {row[4]:<2} |")
    else:
        lines.append("| Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|---------------------------------|-------------|------|----|----|")
        base = sde.probabilities.get((src, act, bp), 0.0)
        for row in cells(base, ref[2]):
            lines.append(f"| {row[0]:<32}| {row[1]:<11} | {row[2]:<4} "
                         f"| {row[3]:<2} | {row[4]:<2} |")
    return "\n".join(lines)


def cmd_invention(args):
    if not os.path.isdir(args.sde):
        print(f"Error: SDE directory not found: {args.sde}", file=sys.stderr)
        return 2
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"Error: no item or blueprint named '{args.name}'", file=sys.stderr)
        return 1
    product, bp = resolved[0], resolved[1]
    if bp not in sde.invention_sources:
        # the product may be built from several blueprints; find an invented one
        for _act, other_bp, _qty in sorted(sde.product_bps.get(product, [])):
            if other_bp in sde.invention_sources:
                bp = other_bp
                break
        else:
            print(f"Error: '{args.name}' cannot be invented or reverse engineered",
                  file=sys.stderr)
            return 1
    print(format_invention(sde, product, bp, args.skill))
    return 0


def skill_level(value):
    try:
        level = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid skill level: {value}")
    if not 1 <= level <= 5:
        raise argparse.ArgumentTypeError("skill level must be between 1 and 5")
    return level


def material_efficiency(value):
    try:
        me = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid material efficiency: {value}")
    if not 0 <= me <= 10:
        raise argparse.ArgumentTypeError(
            "material efficiency must be an integer between 0 and 10")
    return me


def time_efficiency(value):
    try:
        te = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid time efficiency: {value}")
    if not 0 <= te <= 20 or te % 2:
        raise argparse.ArgumentTypeError(
            "time efficiency must be an even integer between 0 and 20")
    return te


def main(argv=None):
    parser = argparse.ArgumentParser(description="EVE Online industry planner")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact typeName of a product or blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--material-efficiency", "-me", type=material_efficiency,
                   default=0, help="Material efficiency (0-10)")
    p.add_argument("--time-efficiency", "-te", type=time_efficiency,
                   default=0, help="Time efficiency (even, 0-20)")
    p.add_argument("--display-waste", "-waste", action="store_true",
                   help="Show material waste compared to ME 10")
    p.set_defaults(func=cmd_recipe)
    p = sub.add_parser("invention",
                       help="Plan invention / reverse engineering for a product")
    p.add_argument("name", help="Exact typeName of a product or blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--skill", type=skill_level, default=5,
                   help="Level (1-5) used for all relevant skills")
    p.set_defaults(func=cmd_invention)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
