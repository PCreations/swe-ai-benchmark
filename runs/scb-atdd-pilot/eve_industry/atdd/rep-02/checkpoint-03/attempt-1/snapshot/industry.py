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
SHIP_CATEGORY = "Ship"
REVERSE_ENGINEERING = 7
INVENTION = 8
INVENTION_ACTIVITIES = (REVERSE_ENGINEERING, INVENTION)

# name: (probability multiplier %, runs, ME, TE)
DECRYPTORS = {
    "None": (0, 0, 0, 0),
    "Accelerant Decryptor": (20, 1, 2, 10),
    "Attainment Decryptor": (80, 4, -1, 4),
    "Augmentation Decryptor": (-40, 9, -2, 2),
    "Optimized Attainment Decryptor": (90, 2, 1, -2),
    "Optimized Augmentation Decryptor": (-10, 7, 2, 0),
    "Parity Decryptor": (50, 3, 1, -2),
    "Process Decryptor": (10, 0, 3, 6),
    "Symmetry Decryptor": (0, 2, 1, 8),
}
# relic quality prefix: (base chance, base runs), in display order
RELIC_BASELINES = [
    ("Intact", 0.26, 20),
    ("Malfunctioning", 0.21, 10),
    ("Wrecked", 0.14, 3),
]
BASE_ME, BASE_TE = 2, 4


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
        self._load_invention(path)

    def _load_invention(self, path):
        # source (T1 blueprint / relic) -> invented blueprints, and reverse
        self.inv_outputs = {}  # invented bp -> [(source, activity, runs)]
        for r in read_csv(path, "industryActivityProducts.csv.bz2"):
            act = int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            src, out = int(r["typeID"]), int(r["productTypeID"])
            if src not in self.types or out not in self.types:
                continue
            self.inv_outputs.setdefault(out, []).append((src, act, to_int(r["quantity"]) or 0))
        self.inv_prob = {}
        for r in read_csv(path, "industryActivityProbabilities.csv.bz2"):
            act = int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            key = (int(r["typeID"]), act, int(r["productTypeID"]))
            self.inv_prob[key] = float(r["probability"])
        self.inv_materials = {}
        for r in read_csv(path, "industryActivityMaterials.csv.bz2"):
            act = int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            self.inv_materials.setdefault((int(r["typeID"]), act), []).append(
                (int(r["materialTypeID"]), to_int(r["quantity"]) or 0)
            )
        self.inv_skills = {}
        for r in read_csv(path, "industryActivitySkills.csv.bz2"):
            act = int(r["activityID"])
            if act not in INVENTION_ACTIVITIES:
                continue
            self.inv_skills.setdefault((int(r["typeID"]), act), []).append(int(r["skillID"]))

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

    def resolve_product(self, name):
        """Resolve a product or blueprint name to the product typeID."""
        tid = self.name_to_id.get(name)
        if tid is None:
            raise LookupError(f"Unknown item: {name!r}")
        if tid in self.bp_products:
            prods = sorted(p for a, p, _ in self.bp_products[tid] if a == MANUFACTURING)
            if not prods:
                prods = sorted(p for _, p, _ in self.bp_products[tid])
            return prods[0]
        return tid

    def type_name(self, tid):
        row = self.types.get(tid)
        return row["typeName"] if row else str(tid)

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


def render_table(rows, waste=False):
    headers = ("Item", "Quantity", "Waste", "Buildable") if waste \
        else ("Item", "Quantity", "Buildable")
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h)
              for i, h in enumerate(headers)]
    def line(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"
    seps = [":" + "-" * w + ":" for w in widths[:-1]] + ["-" * (widths[-1] + 1) + ":"]
    sep = "|" + "|".join(seps) + "|"
    return [line(headers), sep] + [line(r) for r in rows]


MAX_ME = 10


def material_amount(qty, me, runs=1):
    """ceil(max(1, qty * (1 - ME/100) * runs)), computed exactly."""
    return math.ceil(max(Fraction(1), Fraction(qty) * (1 - Fraction(me, 100)) * runs))


def run_time_minutes(seconds, te):
    """Run time in whole minutes after TE reduction (rounded up)."""
    return math.ceil(Fraction(seconds) * (1 - Fraction(te, 100)) / 60)


def recipe_report(sde, name, me=0, te=0, waste=False):
    bp, act, prod, qty = sde.resolve(name)
    manufacturing = act == MANUFACTURING
    if not manufacturing:
        me = 0  # ME only applies to manufacturing jobs
    cat, group = sde.group_line(prod)
    seconds = sde.activity_time.get((bp, act), 0)
    mats = []
    for mid, mqty in sde.materials.get((bp, act), []):
        mtype = sde.types.get(mid)
        mname = mtype["typeName"] if mtype else str(mid)
        amount = material_amount(mqty, me)
        row = [mname, str(amount)]
        if waste:
            best = material_amount(mqty, MAX_ME) if manufacturing else amount
            row.append(str(amount - best))
        row.append("Yes" if sde.buildable(mid) else "No")
        mats.append(tuple(row))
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
        f"Run Time: {run_time_minutes(seconds, te)}",
    ]
    lines.extend(render_table(mats, waste))
    return "\n".join(lines)


def relic_rank(name):
    for i, (prefix, _, _) in enumerate(RELIC_BASELINES):
        if name.startswith(prefix):
            return i
    return len(RELIC_BASELINES)


def relic_baseline(name):
    for prefix, chance, runs in RELIC_BASELINES:
        if name.startswith(prefix):
            return chance, runs
    return None


def success_chance(base, n_science, skill, mult):
    """Invention chance (0-1), accumulating each skill's bonus in turn.

    Floating-point evaluation in this order reproduces the canonical
    reference outputs exactly (including ties such as 55.125 -> 55.12).
    """
    modifier = 1.0
    for _ in range(n_science):
        modifier += skill / 30
    modifier += skill / 40
    p = float(base) * modifier * (1 + mult / 100)
    return min(1.0, max(0.0, p))


def render_rows(widths, headers, rows):
    def line(cells):
        return "|" + "|".join((" " + c).ljust(w) for c, w in zip(cells, widths)) + "|"
    out = [line(headers), "|" + "|".join("-" * w for w in widths) + "|"]
    out.extend(line(r) for r in rows)
    return out


def invention_report(sde, name, skill):
    prod = sde.resolve_product(name)
    tech = sde.tech_level(prod)
    bps = sorted(bp for bp, act in sde.product_bps.get(prod, []) if act == MANUFACTURING)
    sources = []
    for bp in bps:
        sources = sde.inv_outputs.get(bp, [])
        if sources:
            break
    if not sources:
        raise LookupError(f"{sde.type_name(prod)!r} cannot be invented or reverse engineered")
    invented_bp = bp
    if tech not in ("Tech II", "Tech III"):
        tech = "Tech III" if any(relic_baseline(sde.type_name(s)) for s, _, _ in sources) \
            else "Tech II"
    sources = sorted(sources, key=lambda x: (relic_rank(sde.type_name(x[0])),
                                             sde.type_name(x[0]).lower(), x[0]))
    ref_src, ref_act, _ = sources[0]

    mats = sde.inv_materials.get((ref_src, ref_act), [])
    datacores = [(mid, q) for mid, q in mats if sde.type_name(mid).startswith("Datacore")]
    if not datacores:
        datacores = mats
    dc_names = sorted({sde.type_name(m) for m, _ in datacores}, key=lambda n: (n.lower(), n))
    per_run = max((q for _, q in datacores), default=0)
    skill_names = sorted({sde.type_name(s) for s in sde.inv_skills.get((ref_src, ref_act), [])},
                         key=lambda n: (n.lower(), n))
    n_science = sum(1 for n in skill_names if "Encryption Methods" not in n)
    seconds = sde.activity_time.get((ref_src, ref_act), 0)
    cat, group = sde.group_line(prod)

    lines = [
        f"ITEM: {sde.type_name(prod)} ({prod})",
        f"Group: {cat} > {group}",
        f"Market Group: {sde.market_path(prod)}",
        f"Tech Level: {tech}",
        "",
        "Invention:",
    ]
    if tech == "Tech II":
        lines.append(f"Base: {sde.type_name(ref_src)} ({ref_src})")
    lines += [
        f"Datacores: {', '.join(dc_names)}",
        f"Required Per Run: {per_run}",
        f"Skills: {', '.join(skill_names)}",
        f"Time: {math.ceil(seconds / 60)}",
        "Probabilities:",
    ]
    # "None" (no decryptor) leads, as in the canonical examples; rest by name.
    decryptors = ["None"] + sorted((n for n in DECRYPTORS if n != "None"),
                                   key=lambda n: (n.lower(), n))

    def dec_cells(base, runs, dname):
        mult, dr, dme, dte = DECRYPTORS[dname]
        p = success_chance(base, n_science, skill, mult) * 100
        return [dname, f"{p:.2f}", str(runs + dr), str(BASE_ME + dme), str(BASE_TE + dte)]

    rows = []
    if tech == "Tech III":
        for src, act, sde_runs in sources:
            sname = sde.type_name(src)
            baseline = relic_baseline(sname)
            if baseline is None:
                baseline = (sde.inv_prob.get((src, act, invented_bp), 0.0), sde_runs)
            for d in decryptors:
                rows.append([sname] + dec_cells(baseline[0], baseline[1], d))
        lines += render_rows([30, 33, 13, 6, 4, 4],
                             ["Invented From", "Decryptor", "Probability", "Runs", "ME", "TE"],
                             rows)
    else:
        src, act, sde_runs = sources[0]
        base = sde.inv_prob.get((src, act, invented_bp), 0.0)
        for d in decryptors:
            rows.append(dec_cells(base, sde_runs, d))
        lines += render_rows([33, 13, 6, 4, 4],
                             ["Decryptor", "Probability", "Runs", "ME", "TE"], rows)
    return "\n".join(lines)


def skill_level(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid skill level: {text!r}")
    if not 1 <= value <= 5:
        raise argparse.ArgumentTypeError("skill level must be between 1 and 5")
    return value


def bounded_int(lo, hi, even=False, label="value"):
    def parse(text):
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid {label}: {text!r}")
        if not lo <= value <= hi:
            raise argparse.ArgumentTypeError(f"{label} must be between {lo} and {hi}")
        if even and value % 2:
            raise argparse.ArgumentTypeError(f"{label} must be an even integer")
        return value
    return parse


def main(argv=None):
    parser = argparse.ArgumentParser(prog="industry.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    rp = sub.add_parser("recipe", help="Show the recipe for a product or blueprint")
    rp.add_argument("name", help="Exact typeName of a product or blueprint")
    rp.add_argument("--sde", required=True, help="Path to the SDE directory")
    rp.add_argument("-me", "--material-efficiency", dest="me", default=0,
                    type=bounded_int(0, 10, label="material efficiency"),
                    help="Material efficiency 0-10 (default 0)")
    rp.add_argument("-te", "--time-efficiency", dest="te", default=0,
                    type=bounded_int(0, 20, even=True, label="time efficiency"),
                    help="Time efficiency, even integer 0-20 (default 0)")
    rp.add_argument("-waste", "--display-waste", dest="waste", action="store_true",
                    help="Show material waste compared to ME 10")
    ip = sub.add_parser("invention", help="Plan invention / reverse engineering")
    ip.add_argument("name", help="Exact typeName of a T2/T3 product or its blueprint")
    ip.add_argument("--sde", required=True, help="Path to the SDE directory")
    ip.add_argument("--skill", type=skill_level, default=5, help="Skill level 1-5 (default 5)")
    args = parser.parse_args(argv)

    if args.command == "invention":
        try:
            sde = SDE(args.sde)
            print(invention_report(sde, args.name, args.skill))
        except (LookupError, FileNotFoundError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.command == "recipe":
        try:
            sde = SDE(args.sde)
            print(recipe_report(sde, args.name, args.me, args.te, args.waste))
        except (LookupError, FileNotFoundError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
