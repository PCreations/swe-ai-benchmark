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
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (REVERSE_ENGINEERING, INVENTION)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {1: "Tech I", 2: "Tech II", 14: "Tech III"}
SHIP_CATEGORY = "Ship"


# ------------------------------------------------------------------ loading

def read_csv(sde, name):
    path = os.path.join(sde, name)
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


def to_int(value):
    if value in (None, "", "None"):
        return None
    try:
        return int(value)
    except ValueError:
        return int(float(value))


def load_simple_yaml(path):
    """Load a flat `key: value` YAML mapping (falls back to PyYAML if present)."""
    try:
        import yaml  # type: ignore

        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        return {str(k): v for k, v in data.items()}
    except ImportError:
        pass
    result = {}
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
                result[key] = value
    return result


class SDE:
    def __init__(self, path):
        self.path = path
        self.types = {}
        self.name_to_id = {}
        for row in read_csv(path, "invTypes.csv.bz2"):
            if row.get("published") != "1":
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
        self.meta_types = {
            int(r["typeID"]): to_int(r["metaGroupID"])
            for r in read_csv(path, "invMetaTypes.csv.bz2")
        }
        self.meta_groups = {
            int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(path, "invMetaGroups.csv.bz2")
        }

        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.times[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        # blueprint -> (activity, product, qty); product -> [(blueprint, activity)]
        self.bp_products = {}
        self.product_bps = {}
        # invented blueprint -> [(source type, activity, runs)]
        self.invention_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            if act in INVENTION_ACTIVITIES:
                self.invention_sources.setdefault(prod, []).append((bp, act, qty))
                continue
            if act not in ACTIVITY_NAMES:
                continue
            self.bp_products.setdefault(bp, (act, prod, qty))
            self.product_bps.setdefault(prod, []).append((bp, act))

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in ACTIVITY_NAMES and act not in INVENTION_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), int(r["quantity"]))
            )

        self.probabilities = {}
        for r in read_csv(path, "industryActivityProbabilities.csv.bz2"):
            key = (int(r["typeID"]), int(r["activityID"]), int(r["productTypeID"]))
            self.probabilities[key] = float(r["probability"])

        self.skills = {}
        for r in read_csv(path, "industryActivitySkills.csv.bz2"):
            key = (int(r["typeID"]), int(r["activityID"]))
            self.skills.setdefault(key, []).append((int(r["skillID"]), to_int(r["level"])))

        vol_path = os.path.join(path, "ship_volumes.yaml")
        self.ship_volumes = load_simple_yaml(vol_path) if os.path.exists(vol_path) else {}

    # -------------------------------------------------------------- queries

    def find_blueprint_for_product(self, product_id):
        candidates = self.product_bps.get(product_id, [])
        published = [c for c in candidates if c[0] in self.types]
        pool = published or candidates
        if not pool:
            return None
        return sorted(pool)[0]

    def resolve(self, name):
        """Return (blueprint_id, activity, product_id, qty) for a product/blueprint name."""
        tid = self.name_to_id.get(name)
        if tid is None:
            return None
        if tid in self.bp_products:
            act, prod, qty = self.bp_products[tid]
            return tid, act, prod, qty
        found = self.find_blueprint_for_product(tid)
        if found is None:
            return None
        bp, act = found
        _, prod, qty = self.bp_products[bp]
        return bp, act, prod, qty

    def is_buildable(self, type_id):
        return type_id in self.product_bps

    def type_name(self, type_id):
        row = self.types.get(type_id)
        if row is not None:
            return row["typeName"]
        return str(type_id)

    def group_and_category(self, type_id):
        group = self.groups.get(int(self.types[type_id]["groupID"]))
        if group is None:
            return "Unknown", "Unknown"
        cat = self.categories.get(int(group["categoryID"]))
        return (cat["categoryName"] if cat else "Unknown"), group["groupName"]

    def market_path(self, type_id):
        mg = to_int(self.types[type_id].get("marketGroupID"))
        if mg is None or mg not in self.market_groups:
            return None
        parts, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            parts.append(row["marketGroupName"])
            mg = to_int(row.get("parentGroupID"))
        return " > ".join(reversed(parts))

    def tech_level(self, type_id):
        meta = self.meta_types.get(type_id)
        if meta in TECH_LEVELS:
            return TECH_LEVELS[meta]
        name = self.meta_groups.get(meta)
        if name in TECH_LEVELS.values():
            return name
        return "Tech I"

    def volume(self, type_id):
        category, group = self.group_and_category(type_id)
        if category == SHIP_CATEGORY and group in self.ship_volumes:
            return format_volume(Decimal(str(self.ship_volumes[group])))
        raw = self.types[type_id].get("volume") or "0"
        try:
            return format_volume(Decimal(raw))
        except InvalidOperation:
            return raw


def format_volume(value):
    """Format with trailing zeros stripped but at least two decimal places."""
    text = format(value.normalize(), "f")
    if "." not in text:
        text += "."
    whole, frac = text.split(".")
    frac = frac.rstrip("0")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{whole}.{frac}"


# ------------------------------------------------------------------ report

def render_table(header, rows):
    widths = [len(h) for h in header]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    # centred columns, last column right-aligned
    aligns = [":{}:"] * (len(header) - 1) + ["{}:"]

    def line(cells):
        return "| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"

    sep = "|" + "|".join(
        aligns[i].format("-" * (widths[i] + 2 - aligns[i].count(":")))
        for i in range(len(header))
    ) + "|"
    return [line(header), sep] + [line(r) for r in rows]


MAX_ME = 10


def me_quantity(per_run, me, runs=1):
    """ceil(max(1, per_run * (1 - ME/100) * runs)) using exact arithmetic."""
    return math.ceil(max(1, Fraction(per_run) * (1 - Fraction(me, 100)) * runs))


def te_seconds(seconds, te):
    return Fraction(seconds) * (1 - Fraction(te, 100))


def recipe_report(sde, name, me=0, te=0, display_waste=False):
    resolved = sde.resolve(name)
    if resolved is None:
        return None
    bp, act, prod, qty = resolved
    if prod not in sde.types:
        return None
    category, group = sde.group_and_category(prod)
    market = sde.market_path(prod)
    seconds = te_seconds(sde.times.get((bp, act), 0), te)
    run_minutes = math.ceil(seconds / 60)

    rows = []
    for mat_id, mat_qty in sde.materials.get((bp, act), []):
        if act == MANUFACTURING:
            needed = me_quantity(mat_qty, me)
            waste = needed - me_quantity(mat_qty, MAX_ME)
        else:
            needed, waste = mat_qty, 0
        row = [sde.type_name(mat_id), str(needed)]
        if display_waste:
            row.append(str(waste))
        row.append("Yes" if sde.is_buildable(mat_id) else "No")
        rows.append(tuple(row))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        f"ITEM: {sde.type_name(prod)} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {market if market is not None else 'None'}",
        f"Tech Level: {sde.tech_level(prod)}",
        f"Volume: {sde.volume(prod)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {run_minutes}",
    ]
    header = ("Item", "Quantity") + (("Waste",) if display_waste else ()) + ("Buildable",)
    lines += render_table(header, rows)
    return "\n".join(lines)


def cmd_recipe(args):
    sde = SDE(args.sde)
    report = recipe_report(
        sde, args.name, me=args.me, te=args.te, display_waste=args.display_waste
    )
    if report is None:
        print(f"Error: no buildable product or blueprint named {args.name!r}", file=sys.stderr)
        return 1
    print(report)
    return 0


# --------------------------------------------------------------- invention

# name, probability multiplier (%), runs, ME, TE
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
# relic quality -> (base chance, base runs), in display order
RELIC_QUALITIES = [("Intact", 0.26, 20), ("Malfunctioning", 0.21, 10), ("Wrecked", 0.14, 3)]
BASE_ME, BASE_TE = 2, 4
ENCRYPTION_SUFFIX = "Encryption Methods"


def sorted_decryptors():
    """'None' first, then decryptors alphabetically (case-insensitive)."""
    rest = sorted((d for d in DECRYPTORS if d[0] != "None"), key=lambda d: (d[0].lower(), d[0]))
    return [d for d in DECRYPTORS if d[0] == "None"] + rest


def relic_quality(name):
    """Return (sort index, base chance, base runs) for a relic name, or None."""
    words = name.split()
    for idx, (quality, chance, runs) in enumerate(RELIC_QUALITIES):
        if quality in words:
            return idx, chance, runs
    return None


def skill_multiplier(skill_names, level):
    """1 + sum(science level / 30) + encryption level / 40.

    Science terms are accumulated one by one: the float results (and thus the
    2-decimal rounding of exact .xx5 ties) match the reference examples.
    """
    total = 1.0
    for name in skill_names:
        if not name.endswith(ENCRYPTION_SUFFIX):
            total += level / 30
    for name in skill_names:
        if name.endswith(ENCRYPTION_SUFFIX):
            total += level / 40
    return total


def success_chance(base, skill_mult, decryptor_mult):
    p = base * skill_mult * (1 + decryptor_mult / 100)
    return min(max(p, 0.0), 1.0)


def format_fixed_table(columns, rows):
    """Render a table with `columns` = [(header, min_width)]; cells are ' ' + text.ljust(w)."""
    widths = []
    for i, (header, min_width) in enumerate(columns):
        w = max([min_width, len(header)] + [len(r[i]) for r in rows])
        widths.append(w)

    def line(cells):
        return "|" + "|".join(" " + c.ljust(widths[i]) for i, c in enumerate(cells)) + "|"

    sep = "|" + "|".join("-" * (w + 1) for w in widths) + "|"
    return [line([c[0] for c in columns]), sep] + [line(r) for r in rows]


def resolve_invention_target(sde, name):
    """Return (product_id, manufacturing blueprint id) or None."""
    tid = sde.name_to_id.get(name)
    if tid is None:
        return None
    if tid in sde.bp_products:
        _, prod, _ = sde.bp_products[tid]
    else:
        prod = tid
    if prod not in sde.types:
        return None
    found = sde.find_blueprint_for_product(prod)
    if found is None:
        return None
    bp = found[0]
    if not sde.invention_sources.get(bp):
        return None
    return prod, bp


def activity_requirements(sde, source, act):
    mats = sde.materials.get((source, act), [])
    datacores = sorted((sde.type_name(m) for m, _ in mats), key=lambda n: (n.lower(), n))
    per_run = max((q for _, q in mats), default=0)
    skills = sorted(
        (sde.type_name(s) for s, _ in sde.skills.get((source, act), [])),
        key=lambda n: (n.lower(), n),
    )
    minutes = math.ceil(sde.times.get((source, act), 0) / 60)
    return datacores, per_run, skills, minutes


def invention_report(sde, name, level):
    target = resolve_invention_target(sde, name)
    if target is None:
        return None
    prod, bp = target
    sources = sde.invention_sources[bp]
    tech = sde.tech_level(prod)
    is_t3 = tech == "Tech III" or (
        tech != "Tech II" and all(a == REVERSE_ENGINEERING for _, a, _ in sources)
    )
    if not is_t3:
        tech = "Tech II"

    lines_rows = []
    if is_t3:
        relics = []
        for src, act, _ in sources:
            q = relic_quality(sde.type_name(src))
            if q is not None:
                relics.append((q[0], sde.type_name(src).lower(), src, act, q[1], q[2]))
        if not relics:
            return None
        relics.sort()
        _, _, first, first_act, _, _ = relics[0]
        datacores, per_run, skills, minutes = activity_requirements(sde, first, first_act)
        mult = skill_multiplier(skills, level)
        for _, _, src, act, chance, runs in relics:
            for dname, dprob, druns, dme, dte in sorted_decryptors():
                p = success_chance(chance, mult, dprob)
                lines_rows.append([
                    sde.type_name(src), dname, f"{p * 100:.2f}",
                    str(runs + druns), str(BASE_ME + dme), str(BASE_TE + dte),
                ])
        columns = [("Invented From", 29), ("Decryptor", 32), ("Probability", 12),
                   ("Runs", 5), ("ME", 3), ("TE", 3)]
        base_line = None
    else:
        published = [s for s in sources if s[0] in sde.types] or sources
        src, act, runs = sorted(published)[0]
        datacores, per_run, skills, minutes = activity_requirements(sde, src, act)
        mult = skill_multiplier(skills, level)
        chance = sde.probabilities.get((src, act, bp), 0.0)
        for dname, dprob, druns, dme, dte in sorted_decryptors():
            p = success_chance(chance, mult, dprob)
            lines_rows.append([
                dname, f"{p * 100:.2f}",
                str(runs + druns), str(BASE_ME + dme), str(BASE_TE + dte),
            ])
        columns = [("Decryptor", 32), ("Probability", 12), ("Runs", 5), ("ME", 3), ("TE", 3)]
        base_line = f"Base: {sde.type_name(src)} ({src})"

    category, group = sde.group_and_category(prod)
    market = sde.market_path(prod)
    lines = [
        f"ITEM: {sde.type_name(prod)} ({prod})",
        f"Group: {category} > {group}",
        f"Market Group: {market if market is not None else 'None'}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if base_line:
        lines.append(base_line)
    lines += [
        f"Datacores: {', '.join(datacores)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skills)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]
    lines += format_fixed_table(columns, lines_rows)
    return "\n".join(lines)


def cmd_invention(args):
    sde = SDE(args.sde)
    report = invention_report(sde, args.name, args.skill)
    if report is None:
        print(f"Error: no inventable product or blueprint named {args.name!r}", file=sys.stderr)
        return 1
    print(report)
    return 0


def skill_level(value):
    try:
        level = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid skill level: {value!r}")
    if not 1 <= level <= 5:
        raise argparse.ArgumentTypeError("skill level must be between 1 and 5")
    return level


def bounded_int(value, low, high, even=False):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: {value!r}")
    if not low <= number <= high:
        raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
    if even and number % 2:
        raise argparse.ArgumentTypeError("must be an even integer")
    return number


def material_efficiency(value):
    return bounded_int(value, 0, MAX_ME)


def time_efficiency(value):
    return bounded_int(value, 0, 20, even=True)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", help="Exact typeName of a product or its blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--material-efficiency", "-me", dest="me", type=material_efficiency,
                   default=0, help="Material efficiency 0-10 (default 0)")
    p.add_argument("--time-efficiency", "-te", dest="te", type=time_efficiency,
                   default=0, help="Time efficiency, even 0-20 (default 0)")
    p.add_argument("--display-waste", "-waste", dest="display_waste", action="store_true",
                   help="Show material waste relative to ME 10")
    p.set_defaults(func=cmd_recipe)
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", help="Exact typeName of a T2/T3 product or its blueprint")
    p.add_argument("--sde", required=True, help="Path to the SDE directory")
    p.add_argument("--skill", type=skill_level, default=5, help="Skill level 1-5 (default 5)")
    p.set_defaults(func=cmd_invention)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
