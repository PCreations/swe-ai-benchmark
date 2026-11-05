#!/usr/bin/env python3
"""EVE Online industry planning CLI built on the Static Data Export (SDE)."""
import argparse
import bz2
import csv
import io
import math
import os
import sys
from decimal import Decimal, InvalidOperation
from fractions import Fraction

MANUFACTURING = 1
REACTIONS = 11
BUILD_ACTIVITIES = (MANUFACTURING, REACTIONS)
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
SHIP_CATEGORY = "Ship"
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)

# (name, probability multiplier %, runs, ME, TE)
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
# relic quality prefix -> (base chance, base runs), in display order
RELIC_BASELINES = [
    ("Intact", Fraction("0.26"), 20),
    ("Malfunctioning", Fraction("0.21"), 10),
    ("Wrecked", Fraction("0.14"), 3),
]
BASE_ME, BASE_TE = 2, 4


class SDEError(Exception):
    pass


def _none(value):
    return None if value in (None, "", "None") else value


def _int(value):
    value = _none(value)
    return None if value is None else int(float(value))


def read_csv(sde_dir, name):
    path = os.path.join(sde_dir, name)
    if not os.path.exists(path):
        raise SDEError("missing SDE file: %s" % path)
    with bz2.open(path, "rt", encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


def load_ship_volumes(sde_dir):
    path = os.path.join(sde_dir, "ship_volumes.yaml")
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(text) or {}
        return {str(k): str(v) for k, v in data.items()}
    except ImportError:
        result = {}
        for line in io.StringIO(text):
            line = line.split("#", 1)[0].rstrip()
            if ":" not in line:
                continue
            key, _, val = line.rpartition(":")
            result[key.strip().strip("'\"")] = val.strip().strip("'\"")
        return result


class SDE:
    def __init__(self, sde_dir):
        self.dir = sde_dir
        self.types = {}
        self.names = {}
        for row in read_csv(sde_dir, "invTypes.csv.bz2"):
            if _int(row["published"]) != 1:
                continue
            tid = int(row["typeID"])
            self.types[tid] = row
            self.names.setdefault(row["typeName"], tid)

        self.groups = {int(r["groupID"]): r for r in read_csv(sde_dir, "invGroups.csv.bz2")}
        self.categories = {
            int(r["categoryID"]): r for r in read_csv(sde_dir, "invCategories.csv.bz2")
        }
        self.market_groups = {
            int(r["marketGroupID"]): r for r in read_csv(sde_dir, "invMarketGroups.csv.bz2")
        }
        meta_groups = {
            int(r["metaGroupID"]): r["metaGroupName"]
            for r in read_csv(sde_dir, "invMetaGroups.csv.bz2")
        }
        self.meta = {}
        for r in read_csv(sde_dir, "invMetaTypes.csv.bz2"):
            mg = _int(r["metaGroupID"])
            if mg is not None:
                self.meta[int(r["typeID"])] = meta_groups.get(mg)

        self.activity_time = {}
        for r in read_csv(sde_dir, "industryActivity.csv.bz2"):
            self.activity_time[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        # (blueprintID, activityID) -> (productID, qty); productID -> [(bp, act)]
        self.bp_products = {}
        self.product_sources = {}
        for r in read_csv(sde_dir, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            bp, prod = int(r["typeID"]), int(r["productTypeID"])
            if bp not in self.types or prod not in self.types:
                continue
            self.bp_products.setdefault((bp, act), (prod, int(r["quantity"])))
            self.product_sources.setdefault(prod, []).append((bp, act))

        self.materials = {}
        for r in read_csv(sde_dir, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in BUILD_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act)
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), int(r["quantity"]))
            )

        self.ship_volumes = load_ship_volumes(sde_dir)
        self._invention = None

    # ----- invention data (loaded lazily) ----------------------------------
    def invention_data(self):
        if self._invention is not None:
            return self._invention
        sources = {}  # invented blueprint -> [(source typeID, activity, runs)]
        for r in read_csv(self.dir, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            src, prod = int(r["typeID"]), int(r["productTypeID"])
            if src not in self.types or prod not in self.types:
                continue
            sources.setdefault(prod, []).append((src, act, int(r["quantity"])))
        probs = {}
        for r in read_csv(self.dir, "industryActivityProbabilities.csv.bz2"):
            act = int(r["activityID"])
            if act in INVENTION_ACTIVITIES:
                key = (int(r["typeID"]), act, int(r["productTypeID"]))
                probs[key] = Fraction(r["probability"])
        mats, skills = {}, {}
        for r in read_csv(self.dir, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act in INVENTION_ACTIVITIES:
                mats.setdefault((int(r["typeID"]), act), []).append(
                    (int(r["materialTypeID"]), int(r["quantity"]))
                )
        for r in read_csv(self.dir, "industryActivitySkills.csv.bz2"):
            act = int(r["activityID"])
            if act in INVENTION_ACTIVITIES:
                skills.setdefault((int(r["typeID"]), act), []).append(int(r["skillID"]))
        self._invention = (sources, probs, mats, skills)
        return self._invention

    def type_name(self, tid):
        return self.types[tid]["typeName"] if tid in self.types else str(tid)

    # ----- lookups -------------------------------------------------------
    def group_of(self, tid):
        return self.groups.get(int(self.types[tid]["groupID"]))

    def category_of(self, tid):
        g = self.group_of(tid)
        return self.categories.get(int(g["categoryID"])) if g else None

    def market_path(self, tid):
        mg = _int(self.types[tid]["marketGroupID"])
        path, seen = [], set()
        while mg is not None and mg in self.market_groups and mg not in seen:
            seen.add(mg)
            row = self.market_groups[mg]
            path.append(row["marketGroupName"])
            mg = _int(row["parentGroupID"])
        return " > ".join(reversed(path)) if path else "None"

    def tech_level(self, tid):
        name = self.meta.get(tid)
        if name in ("Tech I", "Tech II", "Tech III"):
            return name
        return "Tech I"

    def volume(self, tid):
        cat = self.category_of(tid)
        group = self.group_of(tid)
        if cat and cat["categoryName"] == SHIP_CATEGORY and group:
            vol = self.ship_volumes.get(group["groupName"])
            if vol is not None:
                return format_volume(vol, min_decimals=2)
        return format_volume(self.types[tid]["volume"])

    def is_buildable(self, tid):
        return tid in self.product_sources

    def resolve(self, name):
        """Return (productID, blueprintID, activityID) for a product or blueprint name."""
        tid = self.names.get(name)
        if tid is None:
            raise SDEError("unknown item: %r" % name)
        for act in BUILD_ACTIVITIES:
            if (tid, act) in self.bp_products:
                return self.bp_products[(tid, act)][0], tid, act
        sources = self.product_sources.get(tid)
        if not sources:
            raise SDEError("no manufacturing or reaction recipe for %r" % name)
        bp, act = sorted(sources, key=lambda s: (BUILD_ACTIVITIES.index(s[1]), s[0]))[0]
        return tid, bp, act


def format_volume(raw, min_decimals=0):
    try:
        d = Decimal(str(raw))
    except InvalidOperation:
        d = Decimal(0)
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    decimals = len(text.split(".")[1]) if "." in text else 0
    if decimals < min_decimals:
        text = format(d, ".%df" % min_decimals)
    return text


def render_table(rows, headers=("Item", "Quantity", "Buildable")):
    widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in enumerate(headers)]
    lines = ["| " + " | ".join(h.ljust(w) for h, w in zip(headers, widths)) + " |"]
    seps = [":" + "-" * w + ":" for w in widths[:-1]] + ["-" * (widths[-1] + 1) + ":"]
    lines.append("|" + "|".join(seps) + "|")
    for r in rows:
        lines.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    return lines


MAX_ME = 10


def material_amount(qty, me, runs=1):
    """Amount needed = ceil(max(1, qty * (1 - ME/100) * runs)), exact arithmetic."""
    return math.ceil(max(Fraction(1), qty * (1 - Fraction(me, 100)) * runs))


def run_time_minutes(seconds, te):
    return math.ceil(seconds * (1 - Fraction(te, 100)) / 60)


def recipe_block(sde, name, me=0, te=0, show_waste=False):
    product, bp, act = sde.resolve(name)
    prow = sde.types[product]
    group = sde.group_of(product)
    cat = sde.category_of(product)
    _, out_qty = sde.bp_products[(bp, act)]
    seconds = sde.activity_time.get((bp, act), 0)
    minutes = run_time_minutes(seconds, te)

    mats = {}
    for mid, qty in sde.materials.get((bp, act), []):
        mats[mid] = mats.get(mid, 0) + qty
    rows = []
    for mid, qty in mats.items():
        mname = sde.types[mid]["typeName"] if mid in sde.types else str(mid)
        buildable = "Yes" if sde.is_buildable(mid) else "No"
        if act == MANUFACTURING:
            amount = material_amount(qty, me)
            waste = amount - material_amount(qty, MAX_ME)
        else:
            amount, waste = qty, 0
        if show_waste:
            rows.append((mname, str(amount), str(waste), buildable))
        else:
            rows.append((mname, str(amount), buildable))
    rows.sort(key=lambda r: (r[0].lower(), r[0]))
    if show_waste:
        headers = ("Item", "Quantity", "Waste", "Buildable")
    else:
        headers = ("Item", "Quantity", "Buildable")

    lines = [
        "ITEM: %s (%d)" % (prow["typeName"], product),
        "Group: %s > %s"
        % (cat["categoryName"] if cat else "None", group["groupName"] if group else "None"),
        "Market Group: %s" % sde.market_path(product),
        "Tech Level: %s" % sde.tech_level(product),
        "Volume: %s" % sde.volume(product),
        "",
        "Recipe:",
        "Activity: %s" % ACTIVITY_NAMES[act],
        "Output Quantity: %d" % out_qty,
        "Run Time: %d" % minutes,
    ]
    lines.extend(render_table(rows, headers))
    return "\n".join(lines)


def relic_rank(name):
    for i, (prefix, _, _) in enumerate(RELIC_BASELINES):
        if name.startswith(prefix):
            return i
    return len(RELIC_BASELINES)


def format_percent(prob):
    """Format a 0-1 probability as a percentage with two decimals."""
    return "%.2f" % (prob * 100)


def success_chance(base, science_count, skill, multiplier):
    """Invention success chance (float arithmetic, skill terms summed per skill)."""
    skill_factor = 1.0
    for _ in range(science_count):
        skill_factor += skill / 30
    skill_factor += skill / 40
    p = float(base) * skill_factor * (1 + multiplier / 100)
    return min(max(p, 0.0), 1.0)


def decryptor_cells(dec, p, runs, me, te):
    return "| %s| %s| %s| %s| %s|" % (
        dec.ljust(32), p.ljust(12), str(runs).ljust(5), str(me).ljust(3), str(te).ljust(3)
    )


def _sorted_names(names):
    return sorted(names, key=lambda n: (n.lower(), n))


def invention_block(sde, name, skill):
    product, bp, _ = sde.resolve(name)
    sources_map, probs, mats_map, skills_map = sde.invention_data()
    sources = sources_map.get(bp)
    if not sources:
        raise SDEError("%r cannot be invented or reverse engineered" % name)
    tech = sde.tech_level(product)
    if tech not in ("Tech II", "Tech III"):
        relic_like = all(
            relic_rank(sde.type_name(s)) < len(RELIC_BASELINES) for s, _, _ in sources
        )
        tech = "Tech III" if relic_like else "Tech II"
    is_t3 = tech == "Tech III"

    if is_t3:
        sources = sorted(
            sources,
            key=lambda s: (relic_rank(sde.type_name(s[0])), sde.type_name(s[0]).lower(), s[0]),
        )
    else:
        sources = sorted(sources, key=lambda s: (s[1] != INVENTION, s[0]))
    primary_src, primary_act, primary_runs = sources[0]
    key = (primary_src, primary_act)

    mats = {}
    for mid, qty in mats_map.get(key, []):
        mats[mid] = mats.get(mid, 0) + qty
    datacores = {m: q for m, q in mats.items() if sde.type_name(m).startswith("Datacore")}
    if not datacores:
        datacores = mats
    dc_names = _sorted_names(sde.type_name(m) for m in datacores)
    per_run = min(datacores.values()) if datacores else 0

    skill_names = _sorted_names(sde.type_name(s) for s in set(skills_map.get(key, [])))
    encryption = [n for n in skill_names if "Encryption Methods" in n]
    science_count = len(skill_names) - len(encryption)
    minutes = math.ceil(sde.activity_time.get(key, 0) / 60)

    prow = sde.types[product]
    group = sde.group_of(product)
    cat = sde.category_of(product)
    lines = [
        "ITEM: %s (%d)" % (prow["typeName"], product),
        "Group: %s > %s"
        % (cat["categoryName"] if cat else "None", group["groupName"] if group else "None"),
        "Market Group: %s" % sde.market_path(product),
        "Tech Level: %s" % tech,
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append("Base: %s (%d)" % (sde.type_name(primary_src), primary_src))
    lines += [
        "Datacores: %s" % ", ".join(dc_names),
        "Required Per Run: %d" % per_run,
        "Skills: %s" % ", ".join(skill_names),
        "Time: %d" % minutes,
        "Probabilities:",
    ]
    decryptors = DECRYPTORS[:1] + sorted(DECRYPTORS[1:], key=lambda d: d[0].lower())

    def rows_for(base, base_runs):
        for dec, mult, druns, dme, dte in decryptors:
            p = success_chance(base, science_count, skill, mult)
            yield decryptor_cells(
                dec, format_percent(p), base_runs + druns, BASE_ME + dme, BASE_TE + dte
            )

    if is_t3:
        lines.append("| Invented From                | Decryptor                       "
                     "| Probability | Runs | ME | TE |")
        lines.append("|------------------------------|---------------------------------"
                     "|-------------|------|----|----|")
        for src, act, qty in sources:
            rname = sde.type_name(src)
            rank = relic_rank(rname)
            if rank < len(RELIC_BASELINES):
                _, base, base_runs = RELIC_BASELINES[rank]
            else:
                base, base_runs = probs.get((src, act, bp), Fraction(0)), qty
            lines.extend("| %s" % rname.ljust(29) + row for row in rows_for(base, base_runs))
    else:
        base = probs.get((primary_src, primary_act, bp), Fraction(0))
        lines.append("| Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|---------------------------------|-------------|------|----|----|")
        lines.extend(rows_for(base, primary_runs))
    return "\n".join(lines)


def skill_level(value):
    try:
        level = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("skill must be an integer in [1,5]")
    if not 1 <= level <= 5:
        raise argparse.ArgumentTypeError("skill must be an integer in [1,5]")
    return level


def material_efficiency(value):
    msg = "material efficiency must be an integer in [0,10]"
    try:
        me = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(msg)
    if not 0 <= me <= MAX_ME:
        raise argparse.ArgumentTypeError(msg)
    return me


def time_efficiency(value):
    msg = "time efficiency must be an even integer in [0,20]"
    try:
        te = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(msg)
    if not 0 <= te <= 20 or te % 2:
        raise argparse.ArgumentTypeError(msg)
    return te


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    rp = sub.add_parser("recipe", help="show the recipe for a product or blueprint")
    rp.add_argument("name", help="exact product or blueprint typeName")
    rp.add_argument("--sde", required=True, help="path to the SDE directory")
    rp.add_argument("--material-efficiency", "-me", dest="me", type=material_efficiency,
                    default=0, help="material efficiency, integer 0-10")
    rp.add_argument("--time-efficiency", "-te", dest="te", type=time_efficiency,
                    default=0, help="time efficiency, even integer 0-20")
    rp.add_argument("--display-waste", "-waste", dest="waste", action="store_true",
                    help="show material waste relative to ME 10")
    ip = sub.add_parser("invention", help="plan invention / reverse engineering")
    ip.add_argument("name", help="exact Tech II/III product or blueprint typeName")
    ip.add_argument("--sde", required=True, help="path to the SDE directory")
    ip.add_argument("--skill", type=skill_level, default=5, help="skill level 1-5")
    args = parser.parse_args(argv)

    try:
        sde = SDE(args.sde)
        if args.command == "recipe":
            print(recipe_block(sde, args.name, args.me, args.te, args.waste))
        elif args.command == "invention":
            print(invention_block(sde, args.name, args.skill))
    except SDEError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
