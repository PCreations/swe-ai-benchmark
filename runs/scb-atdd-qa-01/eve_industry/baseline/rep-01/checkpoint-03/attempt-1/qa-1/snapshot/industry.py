#!/usr/bin/env python3
"""EVE Online industry planner CLI built on the Static Data Export (SDE)."""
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
ACTIVITY_NAMES = {MANUFACTURING: "Manufacturing", REACTIONS: "Reactions"}
TECH_LEVELS = {"1": "Tech I", "2": "Tech II", "14": "Tech III"}
INVENTION = 8
REVERSE_ENGINEERING = 7
INVENTION_ACTIVITIES = (INVENTION, REVERSE_ENGINEERING)
DATACORE_GROUP = 333

# name -> (probability multiplier %, runs, ME, TE)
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
RELIC_QUALITIES = [
    ("Intact", Fraction(26, 100), 20),
    ("Malfunctioning", Fraction(21, 100), 10),
    ("Wrecked", Fraction(14, 100), 3),
]
BASE_ME = 2
BASE_TE = 4


def read_csv(sde, name):
    path = os.path.join(sde, name)
    opener = bz2.open if name.endswith(".bz2") else open
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def none(v):
    return v is None or v == "" or v == "None"


def load_ship_volumes(sde):
    path = os.path.join(sde, "ship_volumes.yaml")
    result = {}
    if not os.path.exists(path):
        return result
    try:
        import yaml  # type: ignore

        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        for k, v in data.items():
            result[str(k)] = Decimal(str(v))
        return result
    except ImportError:
        pass
    with open(path, encoding="utf-8") as fh:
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
        self.name_to_id = {}
        for r in read_csv(path, "invTypes.csv.bz2"):
            if r.get("published") != "1":
                continue
            tid = int(r["typeID"])
            self.types[tid] = r
            self.name_to_id.setdefault(r["typeName"], tid)
        self.groups = {int(r["groupID"]): r for r in read_csv(path, "invGroups.csv.bz2")}
        self.categories = {
            int(r["categoryID"]): r for r in read_csv(path, "invCategories.csv.bz2")
        }
        self.market_groups = {
            int(r["marketGroupID"]): r for r in read_csv(path, "invMarketGroups.csv.bz2")
        }
        self.meta_types = {
            int(r["typeID"]): r for r in read_csv(path, "invMetaTypes.csv.bz2")
        }

        # blueprint -> activity -> (product, qty)
        self.bp_products = {}
        # product -> list of (blueprint, activity)
        self.product_sources = {}
        # invented blueprint -> list of (source, activity, runs)
        self.invention_sources = {}
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            bp, prod, qty = int(r["typeID"]), int(r["productTypeID"]), int(r["quantity"])
            if bp not in self.types or prod not in self.types:
                continue
            if act in INVENTION_ACTIVITIES:
                self.invention_sources.setdefault(prod, []).append((bp, act, qty))
                continue
            if act not in ACTIVITY_NAMES:
                continue
            self.bp_products.setdefault(bp, {})[act] = (prod, qty)
            self.product_sources.setdefault(prod, []).append((bp, act))

        self.times = {}
        for r in read_csv(path, "industryActivity.csv.bz2"):
            self.times[(int(r["typeID"]), int(r["activityID"]))] = int(r["time"])

        self.materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            key = (int(r["typeID"]), int(r["activityID"]))
            self.materials.setdefault(key, []).append(
                (int(r["materialTypeID"]), int(r["quantity"]))
            )

        self.ship_volumes = load_ship_volumes(path)

        self.probabilities = {}
        for r in read_csv(path, "industryActivityProbabilities.csv.bz2"):
            try:
                key = (int(r["typeID"]), int(r["activityID"]), int(r["productTypeID"]))
                self.probabilities[key] = Fraction(r["probability"])
            except (ValueError, KeyError, TypeError):
                continue

        self.skills = {}
        for r in read_csv(path, "industryActivitySkills.csv.bz2"):
            key = (int(r["typeID"]), int(r["activityID"]))
            self.skills.setdefault(key, []).append((int(r["skillID"]), int(r["level"])))

    def name(self, tid):
        t = self.types.get(tid)
        return t["typeName"] if t is not None else str(tid)

    def group_and_category(self, tid):
        t = self.types[tid]
        g = self.groups.get(int(t["groupID"]))
        if g is None:
            return "Unknown", "Unknown"
        c = self.categories.get(int(g["categoryID"]))
        return (c["categoryName"] if c else "Unknown"), g["groupName"]

    def market_path(self, tid):
        mg = self.types[tid].get("marketGroupID")
        if none(mg):
            return "None"
        parts = []
        cur = int(mg)
        seen = set()
        while cur in self.market_groups and cur not in seen:
            seen.add(cur)
            row = self.market_groups[cur]
            parts.append(row["marketGroupName"])
            parent = row.get("parentGroupID")
            if none(parent):
                break
            cur = int(parent)
        if not parts:
            return "None"
        return " > ".join(reversed(parts))

    def tech_level(self, tid):
        mt = self.meta_types.get(tid)
        if mt is None:
            return "Tech I"
        return TECH_LEVELS.get(mt.get("metaGroupID"), "Tech I")

    def volume(self, tid):
        category, group = self.group_and_category(tid)
        if category == "Ship" and group in self.ship_volumes:
            return format_volume(self.ship_volumes[group])
        try:
            return format_volume(Decimal(self.types[tid]["volume"]))
        except (InvalidOperation, TypeError):
            return "0.00"

    def is_buildable(self, tid):
        return tid in self.product_sources

    def resolve(self, name):
        """Return (product_id, blueprint_id, activity_id) for a product/blueprint name."""
        tid = self.name_to_id.get(name)
        if tid is None:
            return None
        if tid in self.bp_products:
            acts = self.bp_products[tid]
            act = MANUFACTURING if MANUFACTURING in acts else REACTIONS
            return acts[act][0], tid, act
        sources = self.product_sources.get(tid)
        if not sources:
            return tid, None, None
        sources = sorted(sources, key=lambda s: (0 if s[1] == MANUFACTURING else 1, s[0]))
        bp, act = sources[0]
        return tid, bp, act


def format_pct(p):
    return f"{round(p * 100, 2):.2f}"


def relic_quality(name):
    for q, chance, runs in RELIC_QUALITIES:
        if name.startswith(q):
            return q, chance, runs
    return None


def cmd_invention(args):
    sde = SDE(args.sde)
    tid = sde.name_to_id.get(args.name)
    if tid is None:
        print(f"Error: unknown item '{args.name}'", file=sys.stderr)
        return 1
    # Resolve to product + its (invented) blueprint
    if tid in sde.bp_products and MANUFACTURING in sde.bp_products[tid]:
        bp = tid
        product = sde.bp_products[tid][MANUFACTURING][0]
    else:
        product = tid
        bps = sorted(b for b, a in sde.product_sources.get(tid, []) if a == MANUFACTURING)
        bps_inv = [b for b in bps if b in sde.invention_sources]
        if not bps_inv:
            print(f"Error: '{args.name}' cannot be invented", file=sys.stderr)
            return 1
        bp = bps_inv[0]
    sources = sorted(sde.invention_sources.get(bp, []), key=lambda s: s[0])
    if not sources:
        print(f"Error: '{args.name}' cannot be invented", file=sys.stderr)
        return 1

    tech = sde.tech_level(product)
    relic_sources = [s for s in sources if relic_quality(sde.name(s[0]))]
    is_t3 = tech == "Tech III" or (tech != "Tech II" and relic_sources and
                                   len(relic_sources) == len(sources))
    if is_t3:
        tech = "Tech III"
        order = {q: i for i, (q, _, _) in enumerate(RELIC_QUALITIES)}
        sources = sorted(relic_sources or sources, key=lambda s: (
            order.get((relic_quality(sde.name(s[0])) or ("",))[0], 99),
            sde.name(s[0]).lower(), s[0]))
    else:
        tech = "Tech II"
    first_src, first_act, _ = sources[0]

    category, group = sde.group_and_category(product)
    mats = {}
    for mid, mq in sde.materials.get((first_src, first_act), []):
        mats[mid] = mats.get(mid, 0) + mq
    datacores = [m for m in mats if m in sde.types and
                 int(sde.types[m]["groupID"]) == DATACORE_GROUP] or list(mats)
    datacore_names = sorted((sde.name(m) for m in datacores), key=lambda n: (n.lower(), n))
    per_run = mats[datacores[0]] if datacores else 0

    skill_ids = []
    for sid, _lvl in sde.skills.get((first_src, first_act), []):
        if sid not in skill_ids:
            skill_ids.append(sid)
    skill_names = sorted((sde.name(s) for s in skill_ids), key=lambda n: (n.lower(), n))
    n_enc = sum(1 for n in skill_names if "Encryption Methods" in n)
    n_sci = len(skill_names) - n_enc
    level = args.skill
    skill_factor = 1.0
    for _ in range(n_sci):
        skill_factor += level / 30
    for _ in range(n_enc):
        skill_factor += level / 40
    minutes = math.ceil(sde.times.get((first_src, first_act), 0) / 60)

    def calc(base, runs, dec):
        _, mult, druns, dme, dte = dec
        p = float(base) * skill_factor * (1 + mult / 100)
        p = max(0.0, min(1.0, p))
        return [format_pct(p), str(runs + druns), str(BASE_ME + dme), str(BASE_TE + dte)]

    decs = [DECRYPTORS[0]] + sorted(DECRYPTORS[1:], key=lambda d: (d[0].lower(), d[0]))
    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if not is_t3:
        lines.append(f"Base: {sde.name(first_src)} ({first_src})")
    lines += [
        f"Datacores: {', '.join(datacore_names)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {minutes}",
        "Probabilities:",
    ]
    if is_t3:
        lines.append("| Invented From                | Decryptor                       "
                     "| Probability | Runs | ME | TE |")
        lines.append("|------------------------------|---------------------------------"
                     "|-------------|------|----|----|")
        for src, act, _qty in sources:
            rname = sde.name(src)
            rq = relic_quality(rname)
            base = rq[1] if rq else sde.probabilities.get((src, act, bp), Fraction(0))
            runs = rq[2] if rq else _qty
            for dec in decs:
                pr, r, me, te = calc(base, runs, dec)
                lines.append(f"| {rname:<28} | {dec[0]:<32}| {pr:<11} | {r:<4} | {me:<2} | {te:<2} |")
    else:
        lines.append("| Decryptor                       | Probability | Runs | ME | TE |")
        lines.append("|---------------------------------|-------------|------|----|----|")
        base = sde.probabilities.get((first_src, first_act, bp), Fraction(0))
        runs = sources[0][2]
        for dec in decs:
            pr, r, me, te = calc(base, runs, dec)
            lines.append(f"| {dec[0]:<32}| {pr:<11} | {r:<4} | {me:<2} | {te:<2} |")
    print("\n".join(lines))
    return 0


def format_volume(d):
    d = Decimal(d)
    s = format(d.normalize(), "f") if d != 0 else "0"
    whole, _, frac = s.partition(".")
    frac = frac.rstrip("0").ljust(2, "0")
    return f"{whole}.{frac}"


def render_table(rows, waste=False):
    headers = ["Item", "Quantity", "Waste", "Buildable"] if waste else ["Item", "Quantity", "Buildable"]
    widths = [len(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))

    def line(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    sep = "|" + "|".join(":" + "-" * w + ":" for w in widths[:-1])
    sep += "|" + "-" * (widths[-1] + 1) + ":|"
    return [line(headers), sep] + [line(r) for r in rows]


def material_amount(per_run, me, runs=1):
    """ceil(max(1, per_run * (1 - ME/100) * runs)) using exact arithmetic."""
    return math.ceil(max(Fraction(1), Fraction(per_run) * (1 - Fraction(me, 100)) * runs))


def cmd_recipe(args):
    sde = SDE(args.sde)
    resolved = sde.resolve(args.name)
    if resolved is None:
        print(f"Error: unknown item '{args.name}'", file=sys.stderr)
        return 1
    product, bp, act = resolved
    if bp is None:
        print(f"Error: '{args.name}' has no manufacturing or reaction recipe", file=sys.stderr)
        return 1

    category, group = sde.group_and_category(product)
    qty = sde.bp_products[bp][act][1]
    me = args.material_efficiency if act == MANUFACTURING else 0
    te = args.time_efficiency  # TE applies to all activities (ME is manufacturing-only)
    seconds = Fraction(sde.times.get((bp, act), 0)) * (1 - Fraction(te, 100))
    minutes = math.ceil(seconds / 60)

    mats = {}
    for mid, mq in sde.materials.get((bp, act), []):
        mats[mid] = mats.get(mid, 0) + mq
    rows = []
    for mid, mq in mats.items():
        if act == MANUFACTURING:
            amount = material_amount(mq, me)
            waste = amount - material_amount(mq, 10)
        else:
            amount, waste = mq, 0
        row = [sde.name(mid), str(amount)]
        if args.display_waste:
            row.append(str(waste))
        row.append("Yes" if sde.is_buildable(mid) else "No")
        rows.append(row)
    rows.sort(key=lambda r: (r[0].lower(), r[0]))

    lines = [
        f"ITEM: {sde.name(product)} ({product})",
        f"Group: {category} > {group}",
        f"Market Group: {sde.market_path(product)}",
        f"Tech Level: {sde.tech_level(product)}",
        f"Volume: {sde.volume(product)}",
        "",
        "Recipe:",
        f"Activity: {ACTIVITY_NAMES[act]}",
        f"Output Quantity: {qty}",
        f"Run Time: {minutes}",
    ]
    lines.extend(render_table(rows, args.display_waste))
    print("\n".join(lines))
    return 0


def me_value(v):
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid ME '{v}': must be an integer in [0,10]")
    if not 0 <= n <= 10:
        raise argparse.ArgumentTypeError(f"invalid ME '{v}': must be an integer in [0,10]")
    return n


def te_value(v):
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid TE '{v}': must be an even integer in [0,20]")
    if not 0 <= n <= 20 or n % 2:
        raise argparse.ArgumentTypeError(f"invalid TE '{v}': must be an even integer in [0,20]")
    return n


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description="EVE industry planner")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    p.add_argument("name", nargs="+", help="Exact product or blueprint typeName")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--material-efficiency", "-me", type=me_value, default=0,
                   help="Material efficiency, integer in [0,10]")
    p.add_argument("--time-efficiency", "-te", type=te_value, default=0,
                   help="Time efficiency, even integer in [0,20]")
    p.add_argument("--display-waste", "-waste", action="store_true",
                   help="Display waste due to ME not being max")
    p = sub.add_parser("invention", help="Plan invention / reverse engineering")
    p.add_argument("name", nargs="+", help="Exact product or blueprint typeName")
    p.add_argument("--sde", required=True, help="Path to SDE directory")
    p.add_argument("--skill", type=int, default=5, choices=range(1, 6),
                   help="Level for all relevant skills (1-5)")
    args = parser.parse_args(argv)
    if args.command not in ("recipe", "invention"):
        parser.print_help()
        return 2
    args.name = " ".join(args.name)
    if args.command == "invention":
        return cmd_invention(args)
    return cmd_recipe(args)


if __name__ == "__main__":
    sys.exit(main())
