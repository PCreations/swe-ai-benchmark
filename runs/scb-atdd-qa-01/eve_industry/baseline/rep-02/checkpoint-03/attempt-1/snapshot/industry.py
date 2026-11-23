#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import math
import os
import sys
from decimal import Decimal, InvalidOperation
from fractions import Fraction

MANUFACTURING = 1
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
SHIP_CATEGORY_NAME = "Ship"

TECH_LEVEL_BY_META_GROUP = {
    1: "Tech I",
    2: "Tech II",
    14: "Tech III",
    53: "Tech II",  # Structure Tech II
    54: "Tech I",  # Structure Tech I
}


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


def load_simple_yaml_map(path):
    """Parse a flat `key: value` YAML mapping."""
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # type: ignore

        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        pass
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].rstrip()
            if not line or line.startswith((" ", "\t")) or ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            key = key.strip().strip("'\"")
            val = val.strip().strip("'\"")
            if not val:
                continue
            try:
                result[key] = float(val)
            except ValueError:
                result[key] = val
    return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = sde_dir
        self.types = {}
        self.name_to_id = {}
        for r in read_csv(sde_dir, "invTypes.csv.bz2"):
            if _int(r.get("published")) != 1:
                continue
            tid = int(r["typeID"])
            self.types[tid] = {
                "typeID": tid,
                "groupID": _int(r.get("groupID")),
                "typeName": r["typeName"],
                "volume": _none(r.get("volume")),
                "marketGroupID": _int(r.get("marketGroupID")),
            }
            self.name_to_id.setdefault(r["typeName"], tid)

        self.groups = {}
        for r in read_csv(sde_dir, "invGroups.csv.bz2"):
            self.groups[int(r["groupID"])] = {
                "name": r["groupName"],
                "categoryID": _int(r.get("categoryID")),
            }
        self.categories = {}
        for r in read_csv(sde_dir, "invCategories.csv.bz2"):
            self.categories[int(r["categoryID"])] = r["categoryName"]
        self.market_groups = {}
        for r in read_csv(sde_dir, "invMarketGroups.csv.bz2"):
            self.market_groups[int(r["marketGroupID"])] = {
                "name": r["marketGroupName"],
                "parent": _int(r.get("parentGroupID")),
            }
        self.meta_types = {}
        for r in read_csv(sde_dir, "invMetaTypes.csv.bz2"):
            self.meta_types[int(r["typeID"])] = _int(r.get("metaGroupID"))
        self.meta_groups = {}
        for r in read_csv(sde_dir, "invMetaGroups.csv.bz2"):
            self.meta_groups[int(r["metaGroupID"])] = r["metaGroupName"]

        # (blueprintID, activityID) -> time in seconds
        self.activity_time = {}
        for r in read_csv(sde_dir, "industryActivity.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in BUILD_ACTIVITIES:
                self.activity_time[(int(r["typeID"]), act)] = _int(r.get("time")) or 0

        # (blueprintID, activityID) -> (productID, qty); productID -> [(bp, act)]
        self.bp_products = {}
        self.product_sources = {}
        for r in read_csv(sde_dir, "industryActivityProducts.csv.bz2"):
            act = _int(r.get("activityID"))
            if act not in BUILD_ACTIVITIES:
                continue
            bp = int(r["typeID"])
            prod = int(r["productTypeID"])
            qty = _int(r.get("quantity")) or 0
            self.bp_products.setdefault((bp, act), (prod, qty))
            self.product_sources.setdefault(prod, []).append((bp, act))

        self.bp_materials = {}
        for r in read_csv(sde_dir, "industryActivityMaterials.csv.bz2"):
            act = _int(r.get("activityID"))
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.bp_materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), _int(r.get("quantity")) or 0)
            )

        self.ship_volumes = load_simple_yaml_map(
            os.path.join(sde_dir, "ship_volumes.yaml")
        )

    # ---- helpers -------------------------------------------------------
    def _source_rank(self, source):
        bp, act = source
        published = bp in self.types
        return (0 if published else 1, 0 if act == MANUFACTURING else 1, bp)

    def find_recipe(self, product_id):
        sources = self.product_sources.get(product_id, [])
        if not sources:
            return None
        return sorted(sources, key=self._source_rank)[0]

    def is_buildable(self, type_id):
        return any(bp in self.types for bp, _ in self.product_sources.get(type_id, []))

    def category_name(self, type_id):
        g = self.groups.get(self.types[type_id]["groupID"])
        if not g:
            return None
        return self.categories.get(g["categoryID"])

    def group_name(self, type_id):
        g = self.groups.get(self.types[type_id]["groupID"])
        return g["name"] if g else None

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
        mg = self.meta_types.get(type_id)
        if mg in TECH_LEVEL_BY_META_GROUP:
            return TECH_LEVEL_BY_META_GROUP[mg]
        name = self.meta_groups.get(mg)
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, type_id):
        t = self.types[type_id]
        if self.category_name(type_id) == SHIP_CATEGORY_NAME:
            gname = self.group_name(type_id)
            if gname in self.ship_volumes:
                return Decimal(str(self.ship_volumes[gname]))
        try:
            return Decimal(t["volume"]) if t["volume"] is not None else Decimal(0)
        except InvalidOperation:
            return Decimal(0)


def format_volume(value):
    """At least two decimals, more only if significant."""
    s = format(value.normalize() if value != 0 else Decimal(0), "f")
    if "." in s:
        whole, frac = s.split(".", 1)
        frac = frac.rstrip("0")
    else:
        whole, frac = s, ""
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return "{}.{}".format(whole, frac)


def material_amount(qty, me, runs=1):
    """ceil(max(1, qty * (1 - ME/100) * runs)) using exact arithmetic."""
    value = Fraction(qty) * (1 - Fraction(me, 100)) * runs
    return int(math.ceil(max(Fraction(1), value)))


def _validate_efficiency(args):
    me = getattr(args, "material_efficiency", 0)
    te = getattr(args, "time_efficiency", 0)
    if me < 0 or me > 10:
        print("Error: --material-efficiency must be an integer in [0,10]",
              file=sys.stderr)
        return False
    if te < 0 or te > 20 or te % 2 != 0:
        print("Error: --time-efficiency must be an even integer in [0,20]",
              file=sys.stderr)
        return False
    return True


def cmd_recipe(args):
    if not _validate_efficiency(args):
        return 1
    me = args.material_efficiency
    te = args.time_efficiency
    sde = SDE(args.sde)
    name = args.name
    tid = sde.name_to_id.get(name)
    if tid is None:
        print("Error: unknown item '{}'".format(name), file=sys.stderr)
        return 1

    recipe = None
    product_id = tid
    for act in BUILD_ACTIVITIES:
        if (tid, act) in sde.bp_products:
            recipe = (tid, act)
            product_id = sde.bp_products[(tid, act)][0]
            break
    if recipe is None:
        recipe = sde.find_recipe(tid)
    if recipe is None:
        print("Error: no recipe found for '{}'".format(name), file=sys.stderr)
        return 1
    if product_id not in sde.types:
        print("Error: product of '{}' is not published".format(name), file=sys.stderr)
        return 1

    bp, act = recipe
    _, out_qty = sde.bp_products[recipe]
    seconds = sde.activity_time.get(recipe, 0)
    if act != MANUFACTURING:
        me = te = 0
    seconds = int(math.ceil(Fraction(seconds) * (1 - Fraction(te, 100))))
    minutes = int(math.ceil(Fraction(seconds, 60)))

    mats = []
    for mid, qty in sde.bp_materials.get(recipe, []):
        t = sde.types.get(mid)
        mname = t["typeName"] if t else str(mid)
        needed = material_amount(qty, me)
        waste = needed - material_amount(qty, 10) if act == MANUFACTURING else 0
        mats.append((mname, needed, "Yes" if sde.is_buildable(mid) else "No", waste))
    mats.sort(key=lambda m: (m[0].lower(), m[0]))

    lines = [
        "ITEM: {} ({})".format(sde.types[product_id]["typeName"], product_id),
        "Group: {} > {}".format(
            sde.category_name(product_id), sde.group_name(product_id)
        ),
        "Market Group: {}".format(sde.market_path(product_id)),
        "Tech Level: {}".format(sde.tech_level(product_id)),
        "Volume: {}".format(format_volume(sde.volume(product_id))),
        "",
        "Recipe:",
        "Activity: {}".format(ACTIVITY_NAMES[act]),
        "Output Quantity: {}".format(out_qty),
        "Run Time: {}".format(minutes),
    ]
    if args.display_waste:
        lines += ["| Item | Quantity | Waste | Buildable |", "|:-:|:---:|:---:|---:|"]
    else:
        lines += ["| Item | Quantity | Buildable |", "|:-:|:---:|---:|"]
    for mname, qty, buildable, waste in mats:
        if args.display_waste:
            lines.append("| {} | {} | {} | {} |".format(mname, qty, waste, buildable))
        else:
            lines.append("| {} | {} | {} |".format(mname, qty, buildable))
    print("\n".join(lines))
    return 0


# ---------------------------------------------------------------------------
# Invention / reverse engineering
# ---------------------------------------------------------------------------
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)

DECRYPTORS = [
    # name, probability multiplier (%), runs, ME, TE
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
RELIC_BASELINES = [
    # quality prefix, base chance, base runs
    ("Intact", 0.26, 20),
    ("Malfunctioning", 0.21, 10),
    ("Wrecked", 0.14, 3),
]
BASE_ME = 2
BASE_TE = 4


def _relic_quality(name):
    for idx, (prefix, chance, runs) in enumerate(RELIC_BASELINES):
        if name.startswith(prefix):
            return idx, chance, runs
    return None


class InventionData:
    def __init__(self, sde):
        d = sde.dir
        self.time = {}
        for r in read_csv(d, "industryActivity.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in INVENTION_ACTIVITIES:
                self.time[(int(r["typeID"]), act)] = _int(r.get("time")) or 0
        # target blueprint -> [(source, act, qty)]
        self.sources = {}
        for r in read_csv(d, "industryActivityProducts.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in INVENTION_ACTIVITIES:
                self.sources.setdefault(int(r["productTypeID"]), []).append(
                    (int(r["typeID"]), act, _int(r.get("quantity")) or 0)
                )
        self.prob = {}
        for r in read_csv(d, "industryActivityProbabilities.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in INVENTION_ACTIVITIES:
                try:
                    pr = float(r.get("probability"))
                except (TypeError, ValueError):
                    continue
                self.prob[(int(r["typeID"]), act, int(r["productTypeID"]))] = pr
        self.materials = {}
        for r in read_csv(d, "industryActivityMaterials.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in INVENTION_ACTIVITIES:
                self.materials.setdefault((int(r["typeID"]), act), []).append(
                    (int(r["materialTypeID"]), _int(r.get("quantity")) or 0)
                )
        self.skills = {}
        for r in read_csv(d, "industryActivitySkills.csv.bz2"):
            act = _int(r.get("activityID"))
            if act in INVENTION_ACTIVITIES:
                self.skills.setdefault((int(r["typeID"]), act), []).append(
                    int(r["skillID"])
                )


def _type_name(sde, tid):
    t = sde.types.get(tid)
    return t["typeName"] if t else str(tid)


def _is_encryption_skill(name):
    return "encryption methods" in name.lower()


def _chance(base, science_levels, encryption_levels, multiplier):
    factor = 1.0
    for lvl in science_levels:
        factor += lvl / 30
    for lvl in encryption_levels:
        factor += lvl / 40
    p = base * factor * (1 + multiplier / 100)
    return min(1.0, max(0.0, p))


def _fmt_pct(p):
    return "{:.2f}".format(p * 100)


def cmd_invention(args):
    if args.skill < 1 or args.skill > 5:
        print("Error: --skill must be between 1 and 5", file=sys.stderr)
        return 1
    sde = SDE(args.sde)
    inv = InventionData(sde)
    tid = sde.name_to_id.get(args.name)
    if tid is None:
        print("Error: unknown item '{}'".format(args.name), file=sys.stderr)
        return 1

    # Resolve to product and the (invented) blueprint that builds it.
    product_id = tid
    target_bp = None
    for act in BUILD_ACTIVITIES:
        if (tid, act) in sde.bp_products:
            product_id = sde.bp_products[(tid, act)][0]
            target_bp = tid
            break
    if target_bp is None or target_bp not in inv.sources:
        candidates = [
            bp for bp, _ in sorted(
                sde.product_sources.get(product_id, []), key=sde._source_rank
            )
        ]
        invented = [bp for bp in candidates if bp in inv.sources]
        if invented:
            target_bp = invented[0]
        elif target_bp is None and candidates:
            target_bp = candidates[0]
    if product_id not in sde.types:
        print("Error: product of '{}' is not published".format(args.name),
              file=sys.stderr)
        return 1
    sources = inv.sources.get(target_bp, []) if target_bp is not None else []
    if not sources:
        print("Error: '{}' cannot be invented".format(args.name), file=sys.stderr)
        return 1

    # Prefer published sources.
    pub = [s for s in sources if s[0] in sde.types]
    if pub:
        sources = pub
    tech = sde.tech_level(product_id)
    relic_sources = [s for s in sources if _relic_quality(_type_name(sde, s[0]))]
    is_t3 = tech == "Tech III" or (
        tech != "Tech II" and relic_sources and len(relic_sources) == len(sources)
    )
    if is_t3:
        tech = "Tech III"
        if relic_sources:
            sources = relic_sources
    elif tech != "Tech II":
        tech = "Tech II"

    def src_key(s):
        name = _type_name(sde, s[0])
        q = _relic_quality(name) if is_t3 else None
        return (q[0] if q else 99, 0 if s[1] == INVENTION else 1,
                name.lower(), s[0])

    sources = sorted(sources, key=src_key)
    primary_bp, primary_act, _ = sources[0]
    key = (primary_bp, primary_act)

    mats = inv.materials.get(key, [])
    datacores = sorted({_type_name(sde, m) for m, _ in mats},
                       key=lambda n: (n.lower(), n))
    qtys = [q for _, q in mats]
    per_run = qtys[0] if qtys else 0
    skill_ids = inv.skills.get(key, [])
    skill_names = sorted({_type_name(sde, s) for s in skill_ids},
                         key=lambda n: (n.lower(), n))
    seconds = inv.time.get(key, 0)
    minutes = int(math.ceil(seconds / 60.0))

    def chance_for(src_key_, base):
        names = [_type_name(sde, s) for s in inv.skills.get(src_key_, [])]
        sci = [args.skill for n in names if not _is_encryption_skill(n)]
        enc = [args.skill for n in names if _is_encryption_skill(n)]
        return lambda mult: _chance(base, sci, enc, mult)

    lines = [
        "ITEM: {} ({})".format(sde.types[product_id]["typeName"], product_id),
        "Group: {} > {}".format(
            sde.category_name(product_id), sde.group_name(product_id)
        ),
        "Market Group: {}".format(sde.market_path(product_id)),
        "Tech Level: {}".format(tech),
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append("Base: {} ({})".format(_type_name(sde, primary_bp), primary_bp))
    lines += [
        "Datacores: {}".format(", ".join(datacores)),
        "Required Per Run: {}".format(per_run),
        "Skills: {}".format(", ".join(skill_names)),
        "Time: {}".format(minutes),
        "Probabilities:",
    ]
    dec_order = [DECRYPTORS[0]] + sorted(DECRYPTORS[1:], key=lambda d: d[0].lower())

    def row_cells(dec, fn, base_runs):
        name, mult, druns, dme, dte = dec
        return [
            (" " + name).ljust(33),
            (" " + _fmt_pct(fn(mult))).ljust(13),
            (" " + str(base_runs + druns)).ljust(6),
            (" " + str(BASE_ME + dme)).ljust(4),
            (" " + str(BASE_TE + dte)).ljust(4),
        ]

    if is_t3:
        lines.append("| Invented From                | Decryptor                       "
                     "| Probability | Runs | ME | TE |")
        lines.append("|------------------------------|---------------------------------"
                     "|-------------|------|----|----|")
        for bp, act, qty in sources:
            rname = _type_name(sde, bp)
            q = _relic_quality(rname)
            base = q[1] if q else inv.prob.get((bp, act, target_bp), 0.0)
            base_runs = q[2] if q else qty
            fn = chance_for((bp, act), base)
            for dec in dec_order:
                cells = [(" " + rname).ljust(30)] + row_cells(dec, fn, base_runs)
                lines.append(_join_row(cells))
    else:
        lines.append("| Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|---------------------------------|-------------|------|----|----|")
        _, _, qty = sources[0]
        base = inv.prob.get((primary_bp, primary_act, target_bp), 0.0)
        fn = chance_for(key, base)
        for dec in dec_order:
            lines.append(_join_row(row_cells(dec, fn, qty)))
    print("\n".join(lines))
    return 0


def _join_row(cells):
    """Cells already include padding to the width of their dash ruler."""
    return "|" + "|".join(cells) + "|"


def main(argv=None):
    parser = argparse.ArgumentParser(description="EVE Online industry helper")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--material-efficiency", "-me", dest="material_efficiency",
                   type=int, default=0, help="Material efficiency 0-10")
    p.add_argument("--time-efficiency", "-te", dest="time_efficiency",
                   type=int, default=0, help="Time efficiency, even 0-20")
    p.add_argument("--display-waste", "-waste", dest="display_waste",
                   action="store_true", help="Show waste column")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", help="Exact product or blueprint name")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--skill", type=int, default=5, help="Skill level 1-5")
    args = parser.parse_args(argv)
    if args.command == "recipe":
        return cmd_recipe(args)
    if args.command == "invention":
        return cmd_invention(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
